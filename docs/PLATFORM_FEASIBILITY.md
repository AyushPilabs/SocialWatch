# Platform feasibility (tested, not assumed)

Tested 2026-12-02/03 with headless Chromium (Playwright), **logged out**, from this machine in
India. Re-run any time with `python tools/probe_platforms.py "<keyword>"`; the running system also
re-checks blocked platforms every 6 hours (`access_monitor`, shown on the dashboard).

Rules applied: no login, no CAPTCHA solving, no proxy/IP rotation, no fingerprint spoofing,
no decrypting protected media. A blocked platform is recorded and paused, not worked around.

## Summary

| Platform | Browser access (logged out) | Search | History | Status in socialwatch |
|---|---|---|---|---|
| YouTube | ✅ search + video pages | ✅ keyword, sorted by upload date | partial: deeper results each run (~20 per scroll, up to 30 scrolls) | **Collecting** |
| Telegram | ✅ public channels (`t.me/s/…`) | ❌ no global search; per channel only | ✅ full channel history (`?before=`) | **Collecting** (channels per topic, then text-matched) |
| Snapchat | ✅ hashtag Spotlight pages (`/tag/<tag>`) | hashtag only (`/search` is 404) | ❌ only current top ~24 per tag; repeated visits build history | **Collecting** |
| Mastodon | ✅ hashtag timelines | hashtag only | ✅ scrolls further back each run (up to 25 pages) | **Collecting** |
| X / Twitter | ❌ HTTP 403 on search and profiles (re-tested 2026-12-06) | needs login; login for the supplied account answered "temporarily limited" | – | Not collected (paused, monitored) |
| Reddit | ❌ "blocked by network security" (+ JS challenge) on www and old.reddit | – | – | Monitored only (blocked) |
| Instagram | logged out: public profile = 12 latest posts; with the owner's session: hashtag + keyword search (24 top results each) | ✅ with session | ❌ (top results / latest 12 only) | **Collecting** (search + followed accounts) |
| Facebook | logged out: a page embeds its newest post; Reels tab lists ~10 reels; search needs login | ❌ (no session in the supplied cookies) | ❌ (accumulates per visit) | **Collecting** (followed pages) |
| TikTok | ❌ connection times out (not reachable from India) | – | – | Monitored only (unreachable) |
| Bluesky | search says "unavailable when logged out" | needs login | – | Monitored only |

## Metadata available per working platform

**YouTube** (search page `ytInitialData` + watch page `ytInitialPlayerResponse`):
video id, URL, title, full description, exact publish timestamp, views, likes (null when the
creator hides them), comment count, category, keywords/tags, duration, live/short flag, family-safe,
unlisted, caption tracks (language, auto/manual), every available format (resolution, fps,
codec, bitrate, size), channel id/name/handle/URL, verified badge, subscriber count.
Not public: dislikes (null). Video files: **not downloaded** (stream URLs are signature-protected);
the max-resolution thumbnail is downloaded.
Observed limit: after ~200 video pages within an hour, video pages returned `LOGIN_REQUIRED`
("Sign in to confirm you're not a bot") while search pages kept working. This is handled as an
access block: detail pages pause for 6h, never retried quickly.

**Telegram** (`t.me/s/<channel>` HTML): message id, URL, exact timestamp, text, outlinks,
link preview, views, photos, videos (inline ones), video thumbnails, video duration,
forwarded-from, author signature, edited marker; channel title, verified, description,
subscribers, media counts. Not public: reactions/comments counts in the preview.

**Snapchat** (`__NEXT_DATA__`): spotlight id, URL, exact creation timestamp, description,
hashtags, language, creator username/display name/user id, views, shares, comments, boosts,
recommends, duration, thumbnail, watermarked share video (downloaded), Snapchat's own generated
title/description (stored and labelled as platform-generated). The original video URL is
encrypted and is recorded as a URL only.

**Mastodon** (rendered timeline): status id, URL, exact timestamp, text, language, hashtags,
mentions, links, content warning, image/video attachments (+ alt text), author handle/display
name/profile URL. Not shown logged out on tag timelines: boosts/favourites/replies counts (null).

**Instagram** (embedded media object on each post page, logged in or out): shortcode, permalink,
exact timestamp, caption, hashtags/mentions, media type (photo/video/reel/carousel), every carousel
item, image (largest) and video files (plain MP4, downloaded), dimensions, video duration (from
the page's DASH manifest), location, tagged users, co-authors, likes, comments; author username,
full name, id, verified, followers (profile jobs, Instagram's rounded figure). Not in the page:
view/play counts (null). Instagram returns "No results" for some keyword searches (e.g.
"cyber attack"); that is recorded as an empty result.

**Facebook** (logged out, tested 2026-12-06): newest timeline post (text, exact time, reactions
with breakdown, comments, shares, video views, photos and videos with dimensions/duration) and up
to ~10 recent reels from the Reels tab (text, exact time, video file, duration, dimensions; reaction,
comment and share counts read from the reel's own button labels). Page name, id, URL, verified,
followers. Not available logged out: older posts, post search, reel view counts (null).
DRM-protected videos are recorded as URL only.

**X**: no data. Logged out every page is HTTP 403; the supplied account's login is refused by X
("We've temporarily limited your login"), and the supplied cookie file contains no X session.
