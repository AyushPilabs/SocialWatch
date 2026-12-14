# socialwatch — complete build & data reference

This document explains, in detail, exactly how `socialwatch` (the project living at
`D:\REPO SCRAPPINGS`) is built, how every piece of data flows and is stored, which
techniques and patterns it uses, and what to watch out for when changing it. It is a
companion to the top-level [README.md](../README.md) (quick usage) and
[docs/PLATFORM_FEASIBILITY.md](PLATFORM_FEASIBILITY.md) (per-platform test results) and
[docs/REPO_AUDIT.md](REPO_AUDIT.md) (audit of the inherited `snscrape/` repo).

socialwatch is a **continuous, API-free, browser-based social media collector**: give it
topics (keywords/hashtags/channels), and it keeps checking the supported platforms through
their ordinary public websites, saves every post into PostgreSQL the moment it is collected,
mirrors it into a human-browsable folder tree, downloads permitted media, classifies and
analyses it, and produces scheduled exports — forever, recovering from crashes on its own.

---

## 1. Architecture

### 1.1 Process model

socialwatch is **not one program** — it is a small fleet of independent OS processes,
supervised from a single parent, each doing one job:

```
scripts\run_forever.ps1                    (outer restart loop, Ctrl+C to stop)
  └─ scripts\start_db.ps1                  starts PostgreSQL, idempotent
  └─ python -m socialwatch run             the SUPERVISOR (socialwatch/supervisor.py)
       ├─ worker youtube          (one OS process)
       ├─ worker telegram         (one OS process, no browser — HTTP only)
       ├─ worker snapchat         (one OS process)
       ├─ worker mastodon         (one OS process)
       ├─ worker instagram        (one OS process)
       ├─ worker facebook         (one OS process)
       ├─ worker access_monitor   (one OS process — probes blocked platforms only)
       ├─ media-worker            (one OS process — downloads files for ALL platforms)
       └─ export thread           (in-process daemon thread inside the supervisor)
```

Why processes, not threads or asyncio: **isolation**. Each platform's worker owns its own
Playwright browser (a full Chromium process) and its own DB connection. If YouTube's adapter
hits an unhandled bug, or Chromium crashes, that process dies — the supervisor restarts it —
and Telegram, Snapchat, Instagram etc. are completely unaffected. One misbehaving platform
can never stall or corrupt another.

The supervisor (`socialwatch/supervisor.py`) is a thin process manager:
* Spawns one `python -m socialwatch worker <platform>` child per `enabled = true` platform in
  `config.toml`, plus one `media-worker`.
* Polls each child every 5s (`Child.check()`); on exit it restarts it after a backoff that
  doubles from 5s up to 5 minutes, and resets to 5s once a process has stayed up 10 minutes.
* Runs the export/backup scheduler as a daemon **thread** inside itself (not a process — it's
  cheap, stateless work done every 10 minutes: `export_loop`).
* Takes an exclusive `filelock.FileLock` on `state/supervisor.lock` so a second `run` refuses
  to start (prevents two supervisors double-processing the same jobs).
* `scripts/run_forever.ps1` is the outermost layer: if the *supervisor itself* dies (e.g. the
  machine's Python crashes), this PowerShell loop restarts `python -m socialwatch run` with
  the same growing-backoff pattern. Three nested restart layers in total: media/platform
  worker ↔ supervisor ↔ run_forever.ps1.

### 1.2 Per-worker loop (the heart of collection)

Each platform worker (`socialwatch/worker.py: Worker.run_forever`) runs an infinite loop:

1. `due_jobs(platform)` — pull every enabled `jobs` row for this platform whose
   `next_run_at <= now()`, oldest-due first, up to 50 at a time.
2. For each due job, `run_job(job)`:
   - Mark it `running` in the DB (so a crash mid-run is visible/recoverable — see 4.3).
   - Call the platform's **adapter** (`adapter.collect(job, ctx)`), a Python generator.
   - Each item the generator yields is either:
     - a `models.Post` → saved immediately, in its own DB transaction (`Worker.save`);
     - `{"checkpoint": {...}}` → persisted immediately to `jobs.checkpoint` (JSONB), so a
       crash resumes exactly where the adapter left off, never from page 1 again;
     - `{"access_result": {...}}` → used only by the `access_monitor` adapter to report
       platform reachability without collecting posts;
     - `{"health": (status, note)}` → a *partial* restriction an adapter wants surfaced on the
       dashboard immediately (e.g. YouTube's detail-page bot-check) without failing the job.
   - On success: job → `status='ok'`, `next_run_at = now() + interval_s`.
   - On failure: classified by exception type (see 1.4) into a different backoff/cooldown.
3. Compute how long until the *next* job is due (`next_due_in`) and sleep up to 30s (or 1s if
   jobs just ran, so a burst of due jobs drains quickly) before looping again.
4. If the DB connection drops (`psycopg.OperationalError`), sleep 15s and retry — the worker
   never exits just because Postgres hiccuped.

This is a **pull-based polling scheduler stored entirely in the database**, not a cron/queue
library: `jobs.next_run_at` *is* the schedule. Restarting any process just re-reads it.

### 1.3 The adapter pattern

Every platform plugs in through one shared interface (`socialwatch/adapters/base.py`):

```python
class Adapter:
    platform = None
    collection_method = "browser"          # or "http" (Telegram)
    def collect(self, job, ctx) -> Iterator[Post | dict]: ...
    def source(self, url, job, **extra) -> dict            # provenance envelope
```

`get_adapter(platform, cfg, browser)` (`adapters/__init__.py`) is a simple factory/registry —
a dict-like `if/elif` dispatch, deliberately not a plugin-discovery system, because the
platform set is small and fixed and explicitness matters here (easy to see every supported
platform in one file).

Each adapter (`youtube.py`, `telegram.py`, `snapchat.py`, `mastodon.py`, `instagram.py`,
`facebook.py`, `access_monitor.py`) is responsible only for:
* Building the right URL for a job's query (keyword/hashtag/channel/account/page/probe).
* Opening it through the shared `Browser` (or, for Telegram, plain `requests`/HTML via the
  **inherited `snscrape` library** — see 1.6).
* Picking the site's own embedded JSON out of the rendered page (every platform here ships a
  JSON blob inside the HTML — `ytInitialData`, `__NEXT_DATA__`, etc. — so adapters parse that
  instead of scraping visible text, which is far more stable and complete).
- Normalizing the result into `models.Post` / `models.Author` / `models.Media` dataclasses —
  the **one normalized shape every downstream piece of code understands**, regardless of
  platform.
* Yielding checkpoints so pagination/backfill state survives restarts.
* Raising `TransientError` / `AccessBlocked` / `LayoutChanged` instead of swallowing errors —
  the worker, not the adapter, decides what happens next (retry/backoff/pause).

This is a textbook **Strategy pattern**: `Worker` and `JobCtx` are the fixed context; each
`Adapter` subclass is an interchangeable strategy, selected once per process by platform name.

### 1.4 Error taxonomy (drives all retry/backoff behavior)

`socialwatch/errors.py` defines exactly four outcomes, and every adapter raises one of them
instead of generic exceptions:

| Exception | Meaning | Worker's response |
|---|---|---|
| `TransientError` | timeout, 5xx, browser crash, flaky network | retry in-run with exponential backoff + jitter (`backoff_base_s * 2^attempt`), up to `max_retries`; if still failing, the **job** backs off (doubling, capped at its own `interval_s`) |
| `AccessBlocked` | 401/403/429/451, redirected to a login wall, or a block-page phrase (CAPTCHA/"unusual traffic"/etc.) detected in the page body | job paused for `blocked_recheck_s` (default 6h); **never retried quickly, never worked around** |
| `LayoutChanged` | page loaded fine (200 OK) but the expected JSON/selector is gone — the site's markup changed | job re-checked after `layout_changed_recheck_s` (default 1h); recorded distinctly from a block so a human knows the adapter needs code changes, not patience |
| any other `Exception` | unexpected bug | full traceback logged to `collection_log`, job backed off up to 30 min, **worker process itself stays alive** (so one bad job never takes the whole platform down) |

Detection of `AccessBlocked` lives centrally in `Browser.check_access()`
(`socialwatch/browser.py`): HTTP status codes, URL pattern matching for login/challenge pages,
and a regex over the first 5000 characters of the rendered page body for phrases like "verify
you are human" or "too many requests". Adapters can also raise it themselves (e.g. YouTube's
`LOGIN_REQUIRED` playability status = the "sign in to confirm you're not a bot" check).

### 1.5 Browser automation layer

`socialwatch/browser.py: Browser` wraps Playwright's **sync API**, one instance per platform
process, with:
* A **persistent Chromium profile** per platform at `state/browser/<platform>/` (so cookies,
  local storage, and any completed login survive restarts — this is how Instagram's imported
  session, or a completed `socialwatch login` session, keeps working run after run).
* `channel` override (`channel="chrome"` in config) for Instagram/Facebook, so the *installed*
  Google Chrome is driven instead of Playwright's bundled Chromium — chosen because those two
  platforms' logged-in flows behave more reliably under a real Chrome build, and so a profile
  written by `socialwatch login`'s plain Chrome window (see 1.7) can be reopened by the
  collector.
* A **politeness delay** (`min_delay_s`, per platform) enforced before every `page.goto` —
  explicitly documented as "politeness, not evasion": it exists to avoid hammering a site, not
  to look human to anti-bot systems.
* Automatic restart of the whole browser context if Playwright reports the context/target is
  dead (crashed renderer, etc.) — `restart()` closes and relaunches, and the *caller* (worker)
  retries the job afterward via the normal `TransientError` path.
* `check_access()` (above) runs on *every* page open, so block detection is never something an
  individual adapter has to remember to do.

Explicitly **not present, by design**, per the user's hard rule (see 5 "Known limits / rules"):
no stealth plugins, no fingerprint spoofing, no proxy/IP rotation, no CAPTCHA solving. The
browser identifies as a normal headless/headed Chromium or Chrome. A platform that blocks that
is paused, not circumvented.

### 1.6 Reused code: the `snscrape` dependency

`snscrape/` is a separate, pre-existing open-source repo (Telegram/Twitter/etc. scrapers,
vendored as a git submodule-like folder with its own `pyproject.toml`) that socialwatch
installs in editable mode (`-e ./snscrape` in `requirements.txt`). socialwatch's Telegram
adapter reuses **only** its working Telegram HTML parser (`snscrape.modules.telegram`) as a
foundation — plain `requests` + HTML parsing of `t.me/s/<channel>` pages, no browser needed,
which is why Telegram's worker (`Worker.__init__`) is the one platform with `self.browser =
None`. The audit of what in `snscrape` actually still works is in
[docs/REPO_AUDIT.md](REPO_AUDIT.md).

### 1.7 Login / session handling

Three platforms (Instagram, X, Facebook) show little or nothing to a logged-out browser.
socialwatch never logs in silently or invisibly; `socialwatch/login.py` offers two explicit,
human-supervised paths, both one-time (the session then lives in the Playwright persistent
profile and is reused automatically by the collector):

1. **`socialwatch login <platform> [--manual]`** — opens a *visible* browser window.
   - Default: automation fills `state/credentials.toml`'s username/password into the site's
     own form fields and clicks the site's own submit button (`auto_login`). Any CAPTCHA,
     code, or "was this you?" step that appears is explicitly left for the human sitting at
     the keyboard — the function just polls and waits, it never attempts to solve or bypass.
   - `--manual`: launches a completely unautomated, plain Chrome process (no Playwright/CDP
     attached at all) on the same profile directory, for cases where even an automated *window*
     (no key-filling) trips a site's bot detection; the person does everything by hand.
2. **`socialwatch import-cookies <platform> <cookies.txt>`** — reads a browser-exported
   Netscape-format cookie file (e.g. from the account owner's real, logged-in browser) and
   copies in **only that platform's own cookies** (`COOKIE_DOMAINS`), ignoring every other
   site's entries even though the export file contains all of them. This is how Instagram's
   working session was actually established in this project (see memory: Instagram/Facebook's
   automated login tripped a CAPTCHA, but a cookie import worked for Instagram).

Hard rule enforced in code and comments throughout `login.py`: **passwords are never logged or
written into any data/export/metadata file.** `LIMITED`/`WRONG_PASSWORD`/`CHALLENGE_*` string
tables let the module recognize "temporarily limited", "wrong password", or "verification
needed" responses and report them in plain language instead of retrying blindly.

### 1.8 Classification & analysis pipeline

Two separate, independently-versioned stages run on every saved post (`Worker.save`):

1. **`Classifier` (`socialwatch/classify.py`)** — assigns a post to *every* topic whose
   keyword or hashtag it contains (many-to-many; one post can land in several categories).
   - Unicode-normalized (`NFKC` + casefold) case-insensitive matching.
   - Latin-script keywords get a word-boundary regex (`(?<!\w)term(?!\w)`) so "AI" doesn't
     match inside "said"; non-Latin scripts (Devanagari etc., which have no simple word
     boundaries/spacing rules in `\w`) fall back to plain substring search.
   - Also records *how* a topic matched: `"search"` (the job's own query found it) vs
     `"text_match"` (keyword/hashtag found inside the post incidentally) — both are kept, and
     merged if both apply.
2. **Baseline `analysis` (`socialwatch/analysis.py`, analyzer id `"baseline-v1"`)** — everything
   computable *without* a language model: `langdetect` language ID, a small hand-written
   gazetteer (dictionary) of ~90 people/organizations/countries/Indian states+UTs for naive
   named-entity spotting, top keyword extraction (stopword-filtered word frequency), hashtag/
   mention/link-domain lists, and exact-duplicate detection via a normalized SHA-1 content hash
   (`Post.content_hash`, only computed when the cleaned text is ≥20 chars, to avoid false
   duplicate-matching on near-empty posts).
   - Explicitly, and by design, does **not** fake deep analysis: summary, sentiment, main
     message/claims, news-vs-opinion classification, OCR, image description, and speech
     transcription are listed in a `not_computed` array with a stated reason
     (`"requires the deep analyzer (stage 2)"`) rather than being silently omitted or guessed.
   - Stored as its own row in the `analysis` table, keyed by `(post_id, analyzer)` — adding a
     real deep analyzer later is just inserting rows under a new `analyzer` string (e.g.
     `"deep-v1"`) alongside `baseline-v1`, without touching or losing the baseline result.

Both results are intentionally kept **separate from the raw/original data** (see 3.1): you can
always tell what the site actually said versus what socialwatch concluded about it, and you can
re-run analysis later (`socialwatch rebuild-files`, see `rebuild.py`) without re-collecting.

### 1.9 Storage/export layer (full detail in Section 3)

* `socialwatch/storage.py` — turns one merged DB record into the on-disk JSON mirror, with
  atomic (crash-safe) writes.
* `socialwatch/platform_json.py` — the "shape" of each platform's own JSON structure (a pure
  function of a DB row; no I/O).
* `socialwatch/exports.py` — all ad-hoc and scheduled bulk exports (CSV/JSON/JSONL/XLSX/ZIP) and
  `pg_dump` backups, plus the catch-up scheduler.
* `socialwatch/media.py` — the separate, platform-agnostic media (image/video) download worker.
* `socialwatch/rebuild.py` — a maintenance command that regenerates every derived artifact
  (files, exports, re-run analysis where it was lost) **from PostgreSQL**, since PostgreSQL —
  never the files — is the single source of truth.

### 1.10 Bulk CSV keyword import (`socialwatch/csv_topics.py`, added 2026-12-11)

A separate, standalone "run forever, read two CSVs" script was deliberately **not** built for
this. It would have needed its own Playwright browser profile, and Playwright will not let two
processes open the same persistent profile at once — it would have fought the already-running
Instagram worker for `state/browser/instagram`. Instead, each CSV row becomes an ordinary
`topics` row (same table `add-topic`/config.toml use), so the existing worker, its retry/backoff,
and `collection_log` all apply unchanged. Two problems specific to bulk CSV import are solved on
top of the existing topic/job model:

* **Scale.** ~8,000 combined rows at 1:1 would create thousands of Instagram jobs — tens of times
  the account's tuned request volume (Section 5.3) — in one shot. Every CSV-imported topic is
  inserted *queued* (`topics.jobs_released_at IS NULL`): it exists for classification immediately,
  but `sync_jobs` skips queued topics when creating jobs. A drip-feed (`[csv_import].batch_per_day`,
  default 20) releases a small batch per day; `release_queued_topics()` + `sync_jobs()` only then
  turn a released topic into real jobs. At 20/day, working through ~8,000 rows takes months —
  intentional; see Section 5.3 for why even a modest release rate adds up fast.
* **Platform spillover.** Every non-telegram/facebook platform (YouTube, Snapchat, Mastodon,
  Instagram) builds its jobs from the same generic `keywords`/`hashtags` fields, so an ordinary
  topic feeds all of them at once. CSV-imported topics set `platforms_allowed = ['instagram']`;
  `sync_jobs` skips a topic for any platform not in its list. `NULL` (every pre-existing topic)
  still means "all platforms," so nothing already in the database changed behavior.

The supervisor's existing `export_loop` (Section 1.1, runs every 10 minutes) re-scans the
configured CSV files every tick — cheap and idempotent, so newly-appended rows are picked up
automatically without restarting anything — and checks once a day whether a new batch is due.
`python -m socialwatch csv-import` runs the same two steps once by hand (with `--force-release`
to bypass the once-a-day cap, for manual testing only). Column mapping, and **release priority
between files** (`[[csv_import.files]]` list order — the first-listed file's rows are released,
in original row order, before any row of the next file), live entirely in `config.toml`'s
`[csv_import]` section, not in code, so adding a third CSV or reordering priority needs no code
change. `topics.csv_source`/`csv_row` record each queued topic's origin for that ordering;
`release_queued_topics(batch_size, priority_sources)` sorts by `array_position` on that list.

Deliberately not reused here: a flat `error_log.csv` as literally requested. `collection_log`
(Section 4.7) plus per-job `last_error`/`consecutive_failures` already give this strictly more —
queryable, dashboard-visible, survives restarts — without a second, disconnected error trail.

**Search-dropdown account discovery** (`platforms.instagram.discover_accounts`, off by default,
turned on 2026-12-11): for each `keyword` job, `InstagramAdapter._discover_accounts` opens
`instagram.com/explore/` (not the home page — the home page's search icon turned out to be a
plain link to `/explore/`, not an inline flyout), clicks the `div[role="button"]` overlay sitting
in front of the real search `<input>` (clicking the input directly timed out — "intercepts
pointer events" — this overlay-click was the fix), types the keyword, and reads the resulting
`<a href>`s for single-segment profile-shaped paths (`^/[A-Za-z0-9._]+/$`, minus a blocklist of
known non-account routes — `popular` was found live and added to it). Each discovered username
becomes a normal `account` job tied to the discovering topic (`_register_discovered_account`),
reusing the existing account-scraping code path — no second implementation. The `jobs` table's
own `(platform, query_type, query)` uniqueness dedups a username across every keyword that ever
finds it, for free; either outcome is logged (`account_discovered` / `account_already_known`),
so which keyword found an account is never lost even when the job insert is a no-op.
This was explicitly *not* built blind: an initial implementation was live-tested against the real
session first (per Section 5.1's "never claim a platform works without a live test") and failed
twice before the `/explore/` + overlay-click flow above was found to work — both failures and the
fix are preserved here since the next layout change will likely need the same kind of live
iteration. `max_accounts_per_keyword` (default 5) caps it per keyword job run.

### 1.11 Dashboard

`socialwatch/dashboard.py` + `dashboard.html` is a **dependency-free local web app**:
Python's own `http.server.ThreadingHTTPServer` (no Flask/FastAPI/etc.), binding only to
`127.0.0.1:8765` (never exposed off the machine). Four endpoints:
* `GET /` — static `dashboard.html` (vanilla JS/CSS; no build step, no framework).
* `GET /api/stats` — one big dict of aggregate SQL queries (totals, by-platform, by-category,
  by-day/month, top hashtags, media status+bytes, worker health, failed jobs, disk usage via
  `Path.rglob`) driven by the *same* `build_where()` filter-building function the CLI `export`
  command uses, so dashboard filters and CLI exports always mean exactly the same thing.
* `GET /api/posts` — one page (48 rows) of individual posts with their categories and media
  list, for the "Posts & media" browsing tab; strips the (often kilobytes-long, signed CDN)
  source URL from already-downloaded media so the JSON payload stays small.
* `GET /media/<id>` — streams a downloaded, **verified** media file straight from disk, with
  HTTP Range support (so a `<video>` tag can seek) and a path-containment check
  (`root not in path.parents` guard) so it can never be tricked into serving a file outside
  `data_dir`.
* `GET /export` — the same formats as the CLI `export` command, streamed as a download.

---

## 2. Technologies

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12+ (tested on 3.14.6) | one language across CLI, workers, dashboard, exports |
| Browser automation | **Playwright** (sync API), Chromium bundled + installed Chrome via `channel="chrome"` | modern sites are JS-rendered; Playwright gives reliable persistent profiles and a sync API that fits the simple per-process loop model |
| Database | **PostgreSQL 18**, portable (no installer) EnterpriseDB Windows binaries, local-only on `127.0.0.1:5433` | JSONB for flexible/raw fields + real relational integrity (FKs, arrays, GIN indexes) for querying; no admin rights or Windows service needed |
| DB driver | `psycopg[binary]>=3.2` (psycopg3) | modern async-capable driver; used here synchronously, `dict_row` factory, `autocommit=True` with explicit `conn.transaction()` blocks where atomicity matters |
| Config | Python 3.11+ built-in `tomllib` | zero extra dependency, human-editable `config.toml` |
| Process orchestration | Python `subprocess.Popen` + a hand-rolled supervisor loop | no external process manager (pm2/supervisord) needed on a single Windows box |
| Locking | `filelock` | cross-platform single-instance lock (`state/supervisor.lock`) |
| HTTP (Telegram + media) | `requests` | simple synchronous HTTP; Range-request resume for media downloads |
| Excel export | `openpyxl` | `.xlsx` with per-platform sheets, frozen header row, column widths |
| Language detection | `langdetect` | fast, dependency-light, seeded deterministic (`DetectorFactory.seed = 0`) |
| Image inspection | `Pillow` | just to read downloaded image width/height, not editing |
| Dashboard | Python standard library `http.server` only | zero frontend build tooling; plain HTML/CSS/JS served as a static file |
| Scheduling (OS) | Windows Task Scheduler (`New-ScheduledTask*`, optional) | resume collection after reboot/logon without a background service |
| Logging | Python `logging` + `RotatingFileHandler` (20 MB × 10 files per process name) | per-process log files under `logs/`, plus console |

No web framework, no ORM, no task queue/broker, no container runtime, no JS build pipeline, no
cloud dependency anywhere — deliberately minimal, single-machine, inspectable stack.

---

## 3. Patterns and techniques

A rundown of the recurring techniques used across the codebase, independent of any one module:

1. **Database-as-scheduler.** There is no separate scheduler process/library; `jobs.next_run_at`
   + a `WHERE next_run_at <= now()` poll *is* the whole scheduling system, and it is naturally
   crash-safe because it's just a row in a durable table.

2. **Checkpointing via an opaque JSONB blob per job** (`jobs.checkpoint`). Adapters decide their
   own checkpoint shape (YouTube: `backfill_depth`; Telegram: last message id; etc.) — the
   worker and schema never need to know what's inside it, only that it round-trips.

3. **Classified exceptions drive control flow**, not generic try/except + string matching
   (Section 1.4). This is what lets one `Worker.run_job` handle every platform identically
   while still doing the *right* different thing for a timeout vs. a block vs. a layout change.

4. **Write-through from the database, not from the scrape.** `storage.write_post_files` and
   `platform_json.shape()` always take a *merged database row* (joined with authors, topics,
   media, analysis) as input — never the just-scraped `Post` object directly. This single
   decision is why an engagement-only refresh (new view/like count, no new text) can **never**
   blank out a title, a stored category, or previously-downloaded media: the file is always
   regenerated from everything currently known, not from whatever one pass happened to fetch.

5. **`COALESCE`-based "never overwrite with less information" upserts.** Nearly every `UPDATE
   ... ON CONFLICT DO UPDATE` in `db.py` uses `COALESCE(EXCLUDED.x, table.x)` (keep the new
   value only if it's non-null) or precision-aware logic (e.g. `published_at`: an `"exact"`
   timestamp is never replaced by a later `"relative_estimate"` one). Arrays use
   `CASE WHEN cardinality(...)>0 THEN new ELSE old END` for the same reason. This single
   convention is what makes "save partial data now, fill in details later" safe network-wide.

6. **Atomic file writes everywhere data touches disk** (`storage.atomic_write_bytes`): write to
   a temp file in the same directory, `fsync`, then `os.replace` (atomic rename on both NTFS
   and POSIX). A crash mid-write can never leave a half-written JSON or media file; readers
   only ever see the old complete file or the new complete file, never a mix.

7. **Content-addressed verification before trusting downloaded bytes** (`media.py`): magic-byte
   sniffing (not trusting `Content-Type` or the URL's extension), `Content-Length` vs.
   actual-bytes-written comparison, SHA-256 of the full file, and only *then* is `status`
   flipped to `'downloaded'` and the `.part` file renamed to its final name. A truncated or
   wrong-type download is never mistaken for a good one.

8. **Separation of raw / extracted / analyzed data**, enforced at the schema level
   (`posts.raw` vs `posts.extracted` vs the `analysis` table) and carried through to the file
   mirror (`posts/<id>.json` = normalized `platform_json.shape()`, `metadata/<id>.json` = raw
   page data + source + analysis). You can always audit *why* socialwatch believes something
   by walking back from analysis → extracted → raw → the literal page.

9. **One canonical WHERE-builder shared by every reader.** `exports.build_where()` is the one
   place that turns (`start, end, platform, category, subcategory, keyword, hashtag`) into SQL;
   the dashboard, the CLI `export` command, and the scheduled daily/weekly/monthly exports all
   call it, so "what counts as a match" can never silently drift between surfaces.

10. **Idempotent, additive schema migrations.** `schema.sql` is entirely `CREATE TABLE IF NOT
    EXISTS` / `CREATE INDEX IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, run on
    every `init` and every `socialwatch run` start (`db.ensure()` then `migrate()` is also
    callable any time). There is no separate migrations framework/directory — the whole schema
    history is readable top-to-bottom in one file, with dated comments for later additions
    (e.g. the 2026-12-04 `instagram_accounts`/`facebook_pages` columns).

11. **Catch-up, not cron.** `Exporter.run_due()` doesn't run "at midnight" — it walks every
    day/week/month from the earliest post to today and asks `_needs()` whether that period's
    export is either missing or **stale** (new posts arrived for that period after the export
    was last written — i.e. history backfill). This means exports are correct even if the
    machine was off for days, and never need a cron daemon at all.

12. **Per-post-type JSON "shapers" behind one dispatch table** (`platform_json.SHAPERS`): each
    platform's shaper is a pure function `(row, extracted) -> dict` in that platform's own
    vocabulary (a YouTube `video`+`channel`, a Telegram `message`+`channel`, ...), but every
    shaper is wrapped by the same `envelope()` (ids, dates, categories, collection provenance)
    so cross-platform tooling (exports, dashboard, analysis) only needs the envelope, while a
    human reading one platform's file sees that platform's own terms, not a generic template.

13. **Health/liveness is a side channel, not a return value.** `platform_health` is updated via
    small, independent `db.health()` calls scattered through the worker/adapters (heartbeat on
    every loop iteration, on every job result, and specially on partial degradation) — so the
    dashboard always reflects current reality even mid-job, not just after a job fully finishes.

14. **Explicit, auditable non-evasion.** Multiple modules (`browser.py`, `errors.py`,
    `access_monitor.py`, `login.py`) carry a doc-comment restating the same rule: no proxy/IP
    rotation, no fingerprint spoofing, no CAPTCHA solving, no faking a collector that doesn't
    actually work. `access_monitor.py` exists specifically so blocked platforms are *measured*,
    not guessed at or silently retried forever.

15. **Generators as the adapter/worker contract.** `Adapter.collect()` is always a Python
    generator (`yield`), which lets an adapter interleave "save this post" and "persist this
    checkpoint" items in any order it needs, lazily, with the worker driving consumption and
    deciding when a checkpoint commit actually happens — no adapter has to manage its own
    buffering or flushing logic.

---

## 4. Storage: folder structure and database schema

### 4.1 Top-level layout

```
D:\REPO SCRAPPINGS\
├── .venv\                  Python virtual environment (created by scripts\install.ps1)
├── pgsql\                  portable PostgreSQL 18 binaries (unzipped, no installer)
├── pgdata\                 PostgreSQL's actual data directory (initdb output) — never touch directly
├── config.toml             topics, platforms, intervals, media rules — the one file you edit
├── requirements.txt        Python dependencies (includes "-e ./snscrape")
├── cookies.txt             (sensitive, user-supplied) browser cookie export — delete after import-cookies
├── snscrape\               vendored upstream repo; only its Telegram parser is reused
├── socialwatch\            the actual application package (see 4.4 / code map)
├── scripts\                PowerShell: install.ps1, start_db.ps1, run_forever.ps1, install_autostart.ps1
├── tools\                  probe_platforms.py, test_adapter.py — manual testing helpers
├── docs\                   this file, PLATFORM_FEASIBILITY.md, REPO_AUDIT.md
├── state\                  runtime/session state (see 4.5) — back this up if you value logins
├── logs\                   rotating log files, one per process name, + postgres.log
├── data\                   the human-browsable, permanent file mirror of every post (see 4.2)
└── exports\                scheduled + ad-hoc bulk exports and pg_dump backups (see 4.3)
```

### 4.2 `data/` — the per-post file mirror

**PostgreSQL is the source of truth; `data/` is a generated, read-oriented mirror of it**,
organized for a human to browse without touching SQL. Path template:

```
data/<YEAR>/<MM-Month>/<Platform>/<Category>/<Subcategory>/
    posts/<post_id>.json         ← platform_json.shape(): that platform's own JSON structure
    metadata/<post_id>.json      ← {post_id, platform, source, raw_page_data, analysis}
    media/<post_id>_<kind>_<media_row_id>.<ext>   ← downloaded images/videos/thumbnails
```

Rules (`socialwatch/storage.py`), worth internalizing before touching this code:

* **Which date picks the folder:** the post's own publication date if the site exposed one
  (`published_at`), otherwise the date it was first collected. Recorded explicitly in the JSON
  as `"date_basis": "published" | "collected"` so you can tell which applies, per post.
* **Month folders are zero-padded + named** (`12-December`) specifically so they sort correctly
  as plain strings in Explorer/`ls`, not just numerically.
* **Multi-category posts** (one post can match several topics) get their `posts/` and
  `metadata/` JSON written into **every** matching category folder — full duplication of the
  small JSON files, intentionally, so each category folder is self-contained and browsable on
  its own. **Media is downloaded once** (the first/primary category, decided by
  `storage.primary_dir`, which uses `topics[0]`) and is referenced by relative path from
  wherever it's needed; it is never duplicated across category folders.
* Posts matching no configured topic land in `_Uncategorized/_General/` (the
  `storage.UNCATEGORIZED` constant) rather than being dropped.
* **Nothing under `data/` is ever deleted automatically.** Not by a refresh, not by a failed
  download, not by `rebuild-files`. The only thing that happens to an existing file is being
  atomically *replaced* with an updated version of the same content.
* `safe()` sanitizes every path component (category, subcategory, filename) by replacing
  filesystem-illegal characters (`<>:"/\|?*` and control chars) with `_` and capping length —
  this matters because post ids from some platforms can contain `/` or `:`.
* File writes are always atomic (temp file + `fsync` + `os.replace`; see Section 3 #6).

A real example (from this install, `data/2026/12-December/Facebook/Defence_and_National_Security/
Indian_Navy/posts/1975531770607712.json`) — note the shared envelope fields alongside Facebook's
own vocabulary (`post`, `page_or_profile`, `statistics`), the verified media block with SHA-256,
and the baseline `analysis` block explicitly listing `not_computed` fields:

```json
{
 "schema": "socialwatch/facebook/v1",
 "platform": "facebook", "db_id": 85270, "post_id": "1975531770607712",
 "published_at": "2026-12-04T10:29:32+05:30", "published_at_precision": "exact",
 "categories": ["Defence_and_National_Security/Indian_Navy", "Government_and_Politics/Narendra_Modi"],
 "collection": {"method": "browser", "browser": "chrome (playwright, headless)", ...},
 "post": {"message": "...", "post_type": "reel", "reel_video_id": "29475071825458720", ...},
 "page_or_profile": {"name": "Narendra Modi", "verified": true, "followers": 64868090, ...},
 "statistics": {"reactions": 15100, "comments": 1000, "shares": 1300, "views": null},
 "media": [{"kind": "video", "status": "downloaded", "local_path": "...", "sha256": "...", ...}],
 "analysis": {"analyzer": "baseline-v1", "main_topic": "Government_and_Politics", "not_computed": [...], ...},
 "date_basis": "published"
}
```

### 4.3 `exports/` — bulk, point-in-time snapshots

```
exports/
├── daily/<YEAR>/<MM>/<YYYY-MM-DD>.jsonl              every platform, one JSON line per post
├── daily/<YEAR>/<MM>/<YYYY-MM-DD>/<platform>.json    same day, split per platform (own structure)
├── weekly/<YYYY>-W<ww>.md                            human-readable Markdown report
├── monthly/<YYYY-MM>/posts.json | posts.csv | posts.xlsx | report.md
├── monthly/<YYYY-MM>/platforms/<platform>.json        per-platform split, same month
├── backups/socialwatch-<YYYYMMDD>.dump                daily pg_dump, custom (-Fc) format
└── adhoc/export-<timestamp>.<ext>                      one-off CLI `export` command output (if no -o given)
```

* Produced by `socialwatch/exports.py: Exporter`, run automatically every 10 minutes from the
  supervisor's export thread (`run_due()`), and on demand via `socialwatch export-due` /
  `socialwatch backup` / the dashboard's `/export` endpoint / the CLI `export` subcommand.
* **Idempotent + catch-up**: every export is recorded in the `export_runs` table
  (`UNIQUE(kind, period)`); `run_due()` walks every day/week/month since the first post and
  only (re)writes a period if it's missing *or* stale (late-arriving historical posts for that
  period — see Section 3 #11). Running it twice in a row the second time does nothing.
* Backups are full `pg_dump -Fc` (PostgreSQL's custom compressed format); restore with
  `pgsql\bin\pg_restore -d <dsn> <file>`. One per calendar day, kept forever (nothing is pruned
  automatically — watch disk usage, see Section 5).
* CSV is written with a UTF-8 BOM (`utf-8-sig`) specifically so Excel renders Hindi/Devanagari
  text correctly when double-clicked — a deliberate choice given the bilingual (English/Hindi)
  keyword set in `config.toml`.
* XLSX exports can be split into one sheet per platform (`sheets_by="platform"`, used for
  monthly exports), with frozen header row and wide `title`/`text` columns.
* `platform_json` format (CLI/dashboard only, not scheduled) is a ZIP with one `<platform>.json`
  per platform matching the current filter — the same per-platform shape as the file mirror.

### 4.4 `socialwatch/` — the application package (code map)

```
socialwatch/
  __main__.py        argparse CLI: init, add-topic, topics, jobs, status, run, worker, media-worker,
                      run-once, export, export-due, backup, rebuild-files, dashboard, login, import-cookies
  config.py           loads config.toml (tomllib); Config.path() creates+returns dirs; DSN override via
                      SOCIALWATCH_DSN env var
  models.py           Post / Author / Media dataclasses — the normalized shape every adapter emits;
                      finalize() back-fills hashtags/mentions/links from text; parse_count() ("841K" -> 841000)
  errors.py           TransientError / AccessBlocked / LayoutChanged taxonomy (Section 1.4)
  browser.py          Playwright persistent-context wrapper: launch, restart, politeness delay,
                      access-block / layout detection (Section 1.5)
  db.py               ALL PostgreSQL access: migrate, upsert_topic, sync_jobs, due_jobs, save_post
                      (the core upsert — Section 3 #5), health, log_event, etc.
  schema.sql           the entire DB schema (idempotent, run on every init/start)
  classify.py          Classifier: keyword/hashtag -> topic matching (Section 1.8 #1)
  analysis.py           baseline-v1 analyzer: language, gazetteer entities, keywords, duplicates (1.8 #2)
  storage.py            date-wise folder layout + atomic file writes (Section 4.2)
  platform_json.py      per-platform JSON "shape" functions + shared envelope (Section 3 #12)
  media.py               standalone media download worker: resume, verify, hash (Section 1.9)
  exports.py              CSV/JSON/JSONL/XLSX/ZIP exports, pg_dump backups, catch-up scheduler (4.3)
  rebuild.py              regenerate files/exports/analysis from the DB (maintenance command)
  worker.py               per-platform collection loop; ties adapter + classify + analysis + storage + db together
  supervisor.py            process manager: spawns/restarts workers, runs the export thread (Section 1.1)
  login.py                 socialwatch login / import-cookies (Section 1.7)
  csv_topics.py            bulk CSV keyword import: queue, drip-release, platform scoping (Section 1.10)
  dashboard.py / .html     local web dashboard (Section 1.11)
  adapters/
    base.py                Adapter base class, source() provenance builder, relative-date parsing
    __init__.py             get_adapter() factory (platform name -> Adapter subclass)
    youtube.py               search page (ytInitialData) + watch page (ytInitialPlayerResponse) via browser
    telegram.py               t.me/s/<channel> via snscrape's HTML parser + requests (no browser)
    snapchat.py                hashtag Spotlight pages (__NEXT_DATA__) via browser
    mastodon.py                hashtag timeline (mastodon.social by default) via browser
    instagram.py               hashtag/keyword search (needs session) + followed public accounts, via browser
    facebook.py                followed pages: newest post + recent reels, via browser
    access_monitor.py          probes platforms with no working collector (X, Reddit, TikTok, Bluesky); never collects
tools/
  probe_platforms.py          manual re-test of platform access logged out, outside the running system
  test_adapter.py              run one adapter against a live query without touching the database
```

### 4.5 `state/` — runtime & session state (back this up; treat as sensitive)

```
state/
├── browser\<platform>\          Playwright/Chrome persistent profile per platform (cookies, local storage —
│                                  this is literally the logged-in session; losing it means logging in again)
├── credentials.toml              (sensitive) [instagram]/[x]/[facebook] username/password for `login`
├── supervisor.lock                filelock sentinel; only ever held while a supervisor runs
├── youtube_detail_block.json      {"until": <epoch>, "reason": ...} — when YouTube's video-page bot
│                                    check is active, so a restart doesn't immediately re-probe it
└── jobs.checkpoint (in DB, not here) — per-job pagination/backfill state lives in PostgreSQL, not state\
```

### 4.6 `logs/`

One rotating file per process name (`RotatingFileHandler`, 20 MB × 10 backups): `worker-youtube.log`,
`worker-telegram.log`, ..., `media.log`, `supervisor.log`, `cli.log`, plus each child's raw
stdout/stderr capture (`<name>.out.log`, written by `supervisor.py`'s `Child.start`), plus
`postgres.log` from PostgreSQL itself.

### 4.7 PostgreSQL schema (`socialwatch/schema.sql`) — summary

| Table | Purpose |
|---|---|
| `topics` | one row per (category, subcategory): keywords, hashtags, telegram_channels, instagram_accounts, facebook_pages; `jobs_released_at` (NULL = queued, not yet given jobs — bulk CSV import, Section 1.10) and `platforms_allowed` (NULL = all platforms; a list restricts which platforms `sync_jobs` creates jobs for) |
| `jobs` | one row per (platform, query_type, query): the unit of scheduled work, its status, interval, and **checkpoint** (JSONB) |
| `authors` | one row per (platform, author_key): public profile info, upserted with COALESCE-preserve-existing logic |
| `posts` | one row per (platform, post_id): text/dates/engagement + three separated data tiers — `source` (provenance), `extracted` (normalized extra fields), `raw` (original page data); plus `content_hash` and `storage_dir` |
| `post_sources` | every (post, job) pairing: which query found this post, and when first seen |
| `post_topics` | many-to-many post↔topic, with `matched_by` (search/text_match) and `matched_terms` |
| `engagement_history` | one row per observed change in like/view/share/comment counts over time (not every poll — only on change) |
| `media` | one row per image/video/thumbnail: URL, download status/attempts, verified local_path/size/sha256/dimensions |
| `analysis` | one row per (post, analyzer version) — baseline-v1 today, room for a future deep analyzer |
| `collection_log` | append-only event log: every run_ok/transient/blocked/layout_changed/partial_block/error, with JSONB details |
| `platform_health` | one row per platform: current status, worker pid, heartbeat, consecutive failures, last error/access note — what the dashboard reads |
| `export_runs` | which exports have been produced for which period, for the catch-up scheduler |

Indexes worth knowing about: GIN index on `posts.hashtags` (array containment search), btree on
`published_at`/`first_collected_at`/`(platform, published_at)`, and a **hash-of-URL unique index**
on `media (post_id, md5(source_url))` rather than a plain unique constraint on the URL column —
added specifically because signed CDN URLs (Facebook/Instagram) can exceed Postgres's ~2.7 KB
btree index row-size limit.

---

## 5. Things to take care of (operational rules, gotchas, and limits)

### 5.1 Hard rules — never change these without the user's explicit sign-off
* **No official or third-party APIs**, ever — collection is public-website-only.
* **No CAPTCHA/challenge solving, no proxy or IP rotation, no browser fingerprint spoofing.**
  `min_delay_s` is politeness, not evasion — do not repurpose it or any browser setting to
  *look* more human to anti-bot systems.
* **A platform that blocks anonymous access is paused and recorded** (`AccessBlocked` → 6h
  cooldown, surfaced on the dashboard) — it is never "worked around." If you're tempted to add
  a bypass, stop and flag it instead.
* **Never claim a platform works without having actually, live-tested it** — see
  [PLATFORM_FEASIBILITY.md](PLATFORM_FEASIBILITY.md), which is meant to be re-run
  (`tools/probe_platforms.py`), not just trusted as a static document.
* **Passwords are never logged or written to disk** outside `state/credentials.toml` (which the
  user themself creates/edits) — check this invariant if you touch `login.py`.
* **`cookies.txt`** (top-level, user-supplied) contains logins for *every* site in the export,
  not just the ones socialwatch imports from it. The README explicitly says to delete it after
  running `import-cookies`. Never read or print any cookie value beyond what's needed to import
  it, and never commit it anywhere.

### 5.2 Windows-specific runtime quirks (from direct experience running this project)
* Starting `pg_ctl` from inside a tool/automation shell via a pipe (`pg_ctl start | Out-Host`)
  **hangs** — postgres inherits the pipe handle. `scripts/start_db.ps1` works around this with
  `Start-Process -PassThru` + `$p.WaitForExit()`. Do **not** simplify this to
  `Start-Process -Wait`: on PowerShell 5.1, `-Wait` also waits for postgres itself (a
  grandchild process), which never returns while the server is up.
* A postmaster started inside a session that later gets killed can leave backend processes
  crashing with exit code `0xC0000142`. Fix: `pg_ctl stop` then start again cleanly — don't try
  to patch around a half-dead postmaster.
* Each venv `python.exe` process shows up **twice** in the process list (a launcher stub +
  the real interpreter) — if you ever need to find/kill socialwatch processes by hand, match on
  `"socialwatch"` in the `Win32_Process` command line, not just the process name.
* Launching `run_forever.ps1` *detached* (`Start-Process powershell -File ...`) needs the path
  wrapped in escaped quotes, because `"REPO SCRAPPINGS"` contains a space — an unquoted path
  makes the window exit silently with no visible error.
* Playwright's bundled Chromium and an installed Google Chrome write **incompatible profile
  formats** — a profile created under plain `chromium.launch_persistent_context()` cannot
  later be opened with `channel="chrome"` (or vice versa). If you ever switch a platform's
  `channel` setting in `config.toml`, delete that platform's `state/browser/<platform>/`
  profile first, or the browser will fail to start.

### 5.3 Capacity / disk planning
* **Sustainable active-job ceiling for a platform is roughly
  `interval_s / min_delay_s`.** Instagram's `interval_s=21600` (6h) and `min_delay_s=30` can keep
  true 6-hour freshness for at most ~720 enabled jobs (`21600/30`); beyond that, jobs queue up and
  the worker runs continuously (the `min_delay_s` floor is enforced per page load in
  `browser.py`, not per job — an oversubscribed queue means no idle gaps, not faster individual
  requests) until it catches up. As of 2026-12-03..08 the database organically accumulated 4,012
  topics outside the 20 curated config.toml categories (identifiable by
  `platforms_allowed IS NULL AND category NOT IN (<20 curated categories>)`), producing 8,024
  Instagram jobs — ~11x past the ~720 ceiling, and unrelated to the CSV import in Section 1.10.
  **On 2026-12-11 these 8,024 jobs' `jobs.enabled` was set to `false`** (reversible — not
  deleted) so the CSV import's drip-fed topics (Section 1.10) and the 87 curated topics (184
  Instagram jobs) could run without sitting behind a multi-day backlog first. Re-enabling them
  (`UPDATE jobs SET enabled=true WHERE ...`) would reproduce the same oversubscription; do the
  ceiling math above again before doing so.
* **Nothing is ever deleted automatically** — not stale posts, not failed-download leftovers,
  not old daily exports, not old `pg_dump` backups (one new `.dump` file is added *every single
  day*, forever). Disk usage only grows. Plan your own retention/archival policy for
  `exports/backups/` and `data/` if disk space matters; socialwatch will not warn you as it
  fills up beyond normal low-disk OS behavior.
* `media.max_file_mb` (default 300) caps individual file size, not total storage — a busy
  install with video platforms enabled can accumulate many GB quickly. Check
  `media_bytes_on_disk` on the dashboard periodically.
* `pgdata\` is the live PostgreSQL cluster directory — never edit, move, or delete files inside
  it directly; use `pg_ctl`/`pg_dump`/`pg_restore` only.

### 5.4 Data-model gotchas to remember before writing new code against this schema
* An "engagement-only refresh" post (adapter re-visits a known post just to update view/like
  counts) arrives with `title=None, text=None, raw=None` by convention (see YouTube adapter's
  `_from_renderer` known-id branch) — `Worker.save`'s `refresh_only` check depends on exactly
  this convention to decide whether to re-run analysis/re-write files. If you write a new
  adapter, follow the same convention (don't send empty-string placeholders; send `None`).
* `published_at_precision` has a strict one-way ratchet: `"exact"` is never downgraded to
  `"relative_estimate"` by a later write, enforced in the SQL itself (`db.py: save_post`), not
  in Python — don't try to "fix" a date by re-saving with a vaguer source.
* A post's primary category/folder (`storage.primary_dir`) is decided by `topics[0]` — i.e.
  whichever topic match happens to be first in the list the classifier returned, not by any
  explicit "primary" flag. If classification order ever becomes non-deterministic, media
  attachment location becomes non-deterministic too.
* `media (post_id, md5(source_url))` is the uniqueness key, not the raw URL — if you need to
  look up a media row by URL in new code, hash it the same way (`md5(source_url)`), a plain
  `WHERE source_url = ...` will still work but won't hit the unique index.
* The dashboard, CLI export, and scheduled exports all filter through `exports.build_where()`.
  If you add a new filter dimension, add it there once — adding it only to the dashboard or
  only to the CLI will make the two silently disagree on what matches.

### 5.5 Known, accepted limitations (not bugs — documented tradeoffs)
* YouTube video streams are never downloaded (signature-protected; downloading would require
  circumventing that protection) — only thumbnails + full metadata. Same spirit for Snapchat's
  *original* video (encrypted; only the watermarked share version is fetched) and Facebook's
  DRM-protected reel videos (URL-only).
* YouTube enforces its own soft rate limit: after roughly 200 video detail-page opens within an
  hour it starts showing "sign in to confirm you're not a bot." The adapter self-limits to
  `max_detail_pages_per_hour` (default 60) and `max_detail_pages_per_run` (default 15)
  specifically to stay well under that threshold — do not raise these without re-testing, or
  you risk YouTube pausing *all* detail enrichment for 6h project-wide.
* "History" means different things per platform and is honestly labeled as such: YouTube
  history = older *search* results (not a full archive), Snapchat keeps only what's currently
  listed for a hashtag (repeat visits accumulate it, nothing is retroactive), Telegram is the
  only platform with genuinely complete per-channel history.
* Analysis is **baseline only** right now (language, categories, dictionary entities, keywords,
  exact duplicates). Every "deep" field (summary, sentiment, claims, OCR, transcription, ...) is
  present in every post's JSON as an explicit `not_computed` list with a reason — this is
  intentional honesty, not an oversight; don't "fill in" those fields with naive heuristics
  without it being a real, separately-versioned analyzer.
* When a site changes its markup, the relevant adapter will start raising `LayoutChanged`
  (dashboard shows it) — this requires a **code update** to that one `adapters/*.py` file; it is
  not something that resolves itself by waiting, unlike a block or a transient error.
* Compliance is the user's responsibility: the project collects only what a logged-out (or,
  for Instagram/Facebook, the account owner's own logged-in) visit to a public page would show,
  but storing and using that data is still subject to each platform's terms and applicable
  data-protection law — this tooling does not adjudicate that for you.
