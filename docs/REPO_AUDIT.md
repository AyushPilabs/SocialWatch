# Audit of the existing repository: snscrape

Repository: https://github.com/JustAnotherArchivist/snscrape (cloned to `snscrape/`).
Last upstream commit: 2023-06-22 (`614d4c2`). The project is unmaintained.
Audited and tested live on 2026-12-02/03 from this machine (Windows 11, Python 3.14.6, India).

## How it works

snscrape is a library + CLI. Every module subclasses `snscrape.base.Scraper`, which wraps a
`requests.Session` with retries (exponential backoff 1s, 2s, 4s…). There is **no browser
automation** anywhere; every module fetches HTML or JSON over plain HTTP.

| File | Purpose |
|---|---|
| `snscrape/base.py` | `Item`/`Scraper` base classes, JSON serialisation, retrying `_request`, `IntWithGranularity` for rounded counts ("1.2K") |
| `snscrape/_cli.py` | `snscrape` command: selects a module, prints/JSONL-dumps items, `--max-results`, `--since`, `--progress` |
| `snscrape/utils.py` | small helpers (arg validation, deprecation shims) |
| `snscrape/modules/__init__.py` | auto-imports every module |
| `modules/twitter.py` (2047 lines) | Twitter/X: private GraphQL endpoints (`/i/api/graphql/...`) with a hard-coded bearer token and guest tokens |
| `modules/instagram.py` | Instagram: `window._sharedData` from profile/hashtag pages + `graphql/query` with `query_hash` |
| `modules/facebook.py` | Facebook: parses server-rendered HTML of public pages/groups |
| `modules/reddit.py` | Reddit: entirely via the Pushshift API (`api.pushshift.io`) |
| `modules/telegram.py` | Telegram: HTML of the public web preview `t.me/s/<channel>` |
| `modules/mastodon.py` | Mastodon: server-rendered profile/toot HTML |
| `modules/vkontakte.py` | VK: wall HTML + `al_wall.php` |
| `modules/weibo.py` | Weibo: `m.weibo.cn/api/container/getIndex` (mobile API) |

## Live test results

| Module | Result | Cause |
|---|---|---|
| (all) | **Broken on Python ≥ 3.12** before any network call: `AttributeError: 'FileFinder' object has no attribute 'find_module'` | `modules/__init__.py` used `importer.find_module().load_module()`, removed in 3.12 |
| telegram-channel | **Works** | public web preview still server-rendered |
| reddit-search/user/subreddit | Broken | Pushshift API closed to the public in 2023 (also an API, which this project excludes) |
| twitter-* | Broken | guest-token GraphQL access was shut off by X in 2023 (also API-based) |
| instagram-* | Broken (`IndexError`) | `window._sharedData` no longer present; `query_hash` GraphQL is an API anyway |
| facebook-user | Returns 0 items | HTTP 200 but posts are no longer in the server HTML for logged-out visitors |
| vkontakte-user | Returns 0 items | redirected to `vk.com/badbrowser.php` |
| mastodon-profile | Broken (`'NoneType' object has no attribute 'find_all'`) | Mastodon's web UI is now a JS app; profile HTML no longer contains posts |
| weibo-user | Broken | mobile API request fails (and it is an API) |

**Working: 1 of 9 modules (Telegram).**

## Changes made to the existing repository

Only one file was changed, with a comment explaining why:

- `snscrape/snscrape/modules/__init__.py`: replaced the removed `find_module().load_module()` with
  `importlib.import_module()`. Behaviour is identical on older Pythons; it makes the package
  importable on Python 3.12+.

Everything new lives in the separate `socialwatch/` package. The Telegram adapter reuses
snscrape's `TelegramChannelScraper` (HTTP session/retries, post parsing, channel info).
