# socialwatch: continuous, API-free public social media collection

Enter a topic once. socialwatch keeps checking the supported platforms through their public
websites (a real Chromium browser via Playwright, or public HTML), saves every post the moment
it is collected into PostgreSQL, mirrors it into date-wise folders, downloads permitted media,
analyses it, and produces daily/weekly/monthly exports. It runs until you stop it and recovers
from crashes, network outages and browser failures on its own.

* No official or third-party APIs. No login, CAPTCHA solving, proxy rotation or fingerprint spoofing.
  Platforms that block anonymous access are paused and recorded, never worked around.
* Built on the existing `snscrape/` repository (its working Telegram parser is reused).
  Audit: [docs/REPO_AUDIT.md](docs/REPO_AUDIT.md). Per-platform test results:
  [docs/PLATFORM_FEASIBILITY.md](docs/PLATFORM_FEASIBILITY.md).

## What works today

| Platform | How | Status |
|---|---|---|
| YouTube | keyword search (newest first) + each video's page | collecting |
| Telegram | public channels via `t.me/s/…`, full history | collecting |
| Snapchat | public hashtag Spotlight pages | collecting |
| Mastodon | public hashtag timelines (mastodon.social by default) | collecting |
| Instagram | hashtag + keyword search (owner's session from `import-cookies`), followed public accounts (no login needed) | collecting |
| Facebook | followed public pages: newest timeline post + recent reels (logged out; search needs login) | collecting |
| X | every page returns HTTP 403 logged out; login for the given account is "temporarily limited" by X | not collected (paused, monitored) |
| Reddit, TikTok, Bluesky | blocked/unreachable/login-only when tested | access monitored every 6h, not collected |

## Install (Windows, once)

```powershell
cd <path-to-this-repo>
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

This creates `.venv`, installs the Python packages and Playwright Chromium, unpacks portable
PostgreSQL 18 into `pgsql\` (no installer, no Windows service, no admin rights), starts it on
`127.0.0.1:5433`, and creates the schema and jobs from `config.toml`.

## Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_forever.ps1     # collect continuously (Ctrl+C to stop)
.\.venv\Scripts\python -m socialwatch dashboard                         # http://127.0.0.1:8765
```

The dashboard has two tabs: **Overview** (statistics, health, failed jobs) and **Posts & media**,
which lists the posts from PostgreSQL with their categories and shows the downloaded images and
videos (served from the data folder, with seeking). Both use the same filters.

Optional: `scripts\install_autostart.ps1` registers a Windows scheduled task, so collection resumes
after a reboot or logon.

### `dashboard_ui/` — standalone analytics dashboard

A second, separate dashboard (`dashboard_ui/app.py`, FastAPI + a single static HTML/JS page) at
`http://127.0.0.1:8080`, run with:

```powershell
.\.venv\Scripts\python dashboard_ui\app.py
```

It opens its own read-only Postgres connections (`default_transaction_read_only=on`, enforced per
connection — a mistaken write is rejected by Postgres itself, not just by convention) and never
imports or touches anything the scraper writes to. It gives a KPI/by-platform overview, a language
breakdown and job-health chart, and a full post explorer: search, hashtag/category/keyword/media/
date-range filters, per-platform checkboxes, a selectable grid with CSV/JSON export (selected rows
or every row matching the current filters), and a post detail modal. This is independent of the
older `socialwatch dashboard` CLI command above (port 8765) — the two can run at the same time.

## Everyday commands

```powershell
$sw = ".\.venv\Scripts\python -X utf8 -m socialwatch"
# Add a topic once; jobs are created on every platform that supports it:
iex "$sw add-topic Politics Amit_Shah --keywords 'Amit Shah,अमित शाह' --hashtags AmitShah"
#   Telegram has no public search: give channels with --telegram 'channel1,channel2'
iex "$sw topics"        # topics and their keywords/hashtags/channels
iex "$sw jobs"          # every job: status, next run, failures, last error
iex "$sw status"        # worker health, platform access, totals

# Download data any time (any filter combination; --to is exclusive):
iex "$sw export --format xlsx --from 2026-12-01 --to 2027-01-01 --platform youtube"
iex "$sw export --format csv --category Politics --subcategory BJP"
iex "$sw export --format jsonl --hashtag IndianArmy"
iex "$sw backup"        # full pg_dump now
```

Topics can also be listed in `config.toml` (`[[topics]]`); run `socialwatch init` after editing.
`config.toml` ships with 20 categories (Government and politics, Defence and national security,
Cybersecurity, Economy, Technology and AI, Misinformation, Terrorism, Public safety, Protests,
Environment, Public health, Human rights, Religion and culture, Education, Drugs, Organised crime,
Weapons, Trade and infrastructure, Energy, Food and agriculture), 87 subcategories in all. Only the
first keyword/hashtag of each topic is searched (`max_queries_per_topic`); all of them are used to
assign categories.

### Input CSVs (bulk topic import)

Large keyword/hashtag lists are queued from CSV instead of one `add-topic` call per row. Declared
under `[csv_import]` in `config.toml`, in release-priority order:

```toml
[csv_import]
enabled = true
batch_per_day = 20   # new topics released into active collection per day, across all listed files

[[csv_import.files]]
path = "words.csv"                       # category_column + keyword_column + hashtag_columns(1..n)
category_column = "Original_Category"
keyword_column = "AI_Before_Topic_Keyword"
hashtag_columns = ["AI_Hashtag"]

[[csv_import.files]]
path = "KEYWORD.csv"
category_column = "Original_Category"
keyword_column = "Instagram_Search_Keyword"
hashtag_columns = ["Reels_Hashtag_1", "Reels_Hashtag_2", "Reels_Hashtag_3"]
```

`socialwatch/csv_topics.py` reads each file (`scan_and_queue`), upserts one topic per row (keyed on
category + keyword, so re-running never creates duplicates), and releases rows into active jobs a
capped number per day (`release_due_batch`) so a large list doesn't flood the collector at once.
A topic's `jobs_released_at` stays `NULL` until it has been released; `socialwatch topics` shows the
backlog. Pausing a batch never deletes anything — it only flips `jobs.enabled` to `false`, which is
always reversible.

### Logged-in platforms (Instagram, X, Facebook)

Use the account owner's own browser session (only that site's cookies are read from the file;
delete the export afterwards, it holds every site's logins):
```powershell
.\.venv\Scripts\python -m socialwatch import-cookies instagram D:\path\cookies.txt
```
Followed accounts/pages per topic: `instagram_accounts` / `facebook_pages` in `config.toml`, or
`add-topic ... --instagram "acct1,acct2" --facebook "Page1"`.

```powershell
.\.venv\Scripts\python -m socialwatch login instagram     # types the login from state\credentials.toml
.\.venv\Scripts\python -m socialwatch login x --manual    # normal Chrome window; you type the login
```
The session is kept in `state/browser/<platform>`. CAPTCHAs, codes and "was this you?" checks
are always left to you in the window; socialwatch never solves them. When tested (2026-12-04),
Instagram and Facebook answered the automatic login with a CAPTCHA, and X with "We've temporarily
limited your login". No collector for these platforms is enabled until a login succeeds and the
collector is tested.
Intervals, politeness delay, history depth and media rules are set in `config.toml`.

## Where data goes

**PostgreSQL** (source of truth). Raw page data, extracted fields and analysis are kept apart:

| Table | Contents |
|---|---|
| `posts` | one row per (platform, post_id), so no duplicates: text, dates, engagement, hashtags, `raw` (original page data), `extracted` (extra fields), `source` (URL, method, browser, query) |
| `authors` | public profile data per platform account |
| `post_topics` | categories (a post can have several), with the matching terms |
| `post_sources` | every query that found the post |
| `engagement_history` | each change in likes/views/shares/comments over time |
| `media` | each image/video/thumbnail: source URL, download status, local path, size, SHA-256, dimensions, duration, fps |
| `analysis` | analysis results per analyzer version |
| `jobs` | each (platform, query) with schedule, status and **checkpoint** |
| `collection_log`, `platform_health` | every run, error and block; worker heartbeats |
| `export_runs` | which exports exist |

**Files** (written atomically, never deleted automatically):

```
data/2026/12-December/YouTube/Defence_and_National_Security/Indian_Army/posts/<id>.json   post in YouTube's own JSON structure
                                              /metadata/<id>.json   raw page data + source + analysis
                                              /media/<id>_thumbnail_<n>.jpg
data/.../_Uncategorized/_General/...          posts that match no topic
exports/daily/2026/12/2026-12-02.jsonl                 all platforms, one line per post
exports/daily/2026/12/2026-12-02/youtube.json           one file per platform, in its own structure
exports/weekly/2026-W49.md
exports/monthly/2026-11/posts.json | posts.csv | posts.xlsx | report.md
exports/monthly/2026-11/platforms/youtube.json | telegram.json | snapchat.json | mastodon.json
exports/backups/socialwatch-20261203.dump      (restore: pgsql\bin\pg_restore -d <dsn> <file>)
```

**Each platform has its own JSON structure** (`socialwatch/platform_json.py`), in that platform's
terms: YouTube `video` + `channel`, Telegram `message` + `channel`, Snapchat `spotlight` + `creator`
(Snapchat's generated title/description kept apart), Mastodon `status` + `account`, each with
its own `statistics`. All share an envelope (`schema`, ids, dates, categories, search queries,
`collection`, `media`, `analysis`); values a platform does not show are `null`. Post files are
written from the database record, so a later refresh never blanks stored fields.
`socialwatch rebuild-files` rewrites all of them; the dashboard's "JSON by platform" button and
`export --format platform_json` give a ZIP with one file per platform for any filter.

The folder date is the publication date when the site gives one, otherwise the collection date.
Months are named `12-December` so they sort. A post in several categories gets its JSON in each
category folder; media is stored once (in the first category) and referenced by path.

## Reliability

* **One process per platform**, supervised: if one crashes it is restarted (5s, growing to 5 min
  if it keeps crashing); the others keep running. `run_forever.ps1` restarts the supervisor itself.
* **Immediate saves:** each post is committed in its own transaction; checkpoints are saved
  after every page, so a restart resumes where it stopped.
* **Errors are classified.** Timeouts, 5xx, browser crashes and network outages: retried with
  exponential backoff and jitter, and the browser is restarted when it dies. Login walls, 403/429
  and block pages: the job is paused 6h and re-checked, never hammered. Page-structure changes:
  recorded as `layout_changed` and re-checked hourly.
* **Media:** `.part` files resumed with HTTP Range; status becomes `downloaded` only after size,
  file-type (magic bytes) and SHA-256 checks pass. Expired links are marked `expired`. Network
  outages do not use up retry attempts.
* **Exports** catch up on any periods missed while the system was off, and are rewritten when
  history backfill adds posts to a past period.

## Known limits (honest list)

* Collection is limited to what each site shows a logged-out visitor (see the feasibility doc).
* YouTube videos are not downloaded (signature-protected streams); thumbnails and full metadata are.
  Snapchat's original video is encrypted, so only the watermarked share version is downloaded.
* YouTube shows a "Sign in to confirm you're not a bot" check on video pages after heavy use
  (seen here after ~200 video pages in an hour). socialwatch then pauses detail pages for 6h
  (dashboard: YouTube "degraded"), keeps collecting search results (title, views, relative date),
  and fills in exact dates/likes/formats later. Detail pages are capped at 15 per run, with 12s
  between YouTube pages, to stay well under that level.
* YouTube "history" means older search results, not a complete archive; Snapchat keeps only what
  is currently listed for a hashtag (repeat visits accumulate it); Telegram is complete per channel.
* Analysis is currently **baseline** (language, categories, dictionary-based people/organisations/
  countries/locations, keywords, exact duplicates). Summaries, sentiment, claims,
  news/opinion classification, OCR and transcription are explicitly marked `not_computed`
  until the deep-analysis stage is built.
* Sites change their pages. When that happens the dashboard shows `layout_changed` for the
  platform and the adapter in `socialwatch/adapters/` needs an update.
* You are responsible for complying with each platform's terms and with applicable law
  (including data-protection law) for how you store and use the collected data.

## Code map

```
socialwatch/
  __main__.py      CLI            supervisor.py  process manager + export scheduler
  worker.py        per-platform loop, retries, checkpoints, saving
  browser.py       Playwright persistent profiles, restart, block detection, politeness delay
  adapters/        youtube.py telegram.py snapchat.py mastodon.py access_monitor.py
  db.py schema.sql PostgreSQL     storage.py   folders + atomic writes
  classify.py      topic matching analysis.py  baseline analyzer
  media.py         verified downloads           exports.py   exports + backups
  dashboard.py/.html  local dashboard
tools/probe_platforms.py   re-test platform access     tools/test_adapter.py  test one adapter without the DB
```

## What's in this repository (and what isn't)

This repo holds the pipeline's **code, config and output format** — not its multi-gigabyte runtime
state, which is excluded in `.gitignore` and regenerated locally instead of committed:

| Excluded | Why | How to get it back |
|---|---|---|
| `data/` | 65GB+ of downloaded media (images/video/thumbnails) | repopulates as the collector runs; layout is documented above |
| `state/`, `cookies.txt` | real login credentials and live browser session/cookie data | `socialwatch import-cookies` / `socialwatch login` (see "Logged-in platforms") |
| `pgdata/` | live Postgres data directory (binary, machine-specific) | recreated by `scripts\install.ps1` |
| `pgsql/` | portable Postgres 18 binaries (redistributable, not ours) | recreated by `scripts\install.ps1` |
| `.venv/` | Python virtual environment | `pip install -r requirements.txt` (or re-run `install.ps1`) |
| `exports/` | 1.3GB+ of generated JSON/JSONL/CSV/XLSX/Markdown, including raw `pg_dump` backups 200MB+ each (over GitHub's 100MB per-file limit) | `socialwatch export` / `socialwatch backup` regenerate it; layout documented above |
| `logs/` | runtime logs, regenerated every run | — |

**Included:** all pipeline code (`socialwatch/`, `backend/`, `dashboard_ui/`, `frontend/` source,
`tools/`, `scripts/`, the vendored `snscrape/`), `config.toml`, and the input CSVs (`words.csv`,
`KEYWORD.csv`) — the actual output format is documented above ("Where data goes") rather than
committed, since even the JSON/JSONL exports alone run well over 1GB.
