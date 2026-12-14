"""YouTube via the public website (Playwright).

Search:  /results?search_query=Q&sp=CAI%253D  (sorted by upload date). Results come
from the page's embedded ytInitialData; scrolling (as a person would) loads more,
read back from the rendered elements.
Details: for every NEW video the watch page is opened once; its embedded
ytInitialPlayerResponse gives the exact publish timestamp, likes, views, category,
keywords, duration, available formats (resolution/fps) and caption tracks.

Video files are NOT downloaded: YouTube stream URLs are signature-protected and
downloading them would mean circumventing that. Thumbnails are downloaded.
Dislike counts are not public on YouTube, so dislikes stays null."""
import datetime as dt
import json
import logging
import urllib.parse

import time

from ..errors import AccessBlocked, LayoutChanged, TransientError
from ..models import Author, Media, Post, parse_count
from .base import Adapter, relative_to_datetime

log = logging.getLogger(__name__)
BASE = "https://www.youtube.com"
MAX_DEPTH = 30          # scrolls; ~20 results each

JS_RENDERED = """() => [...document.querySelectorAll('ytd-video-renderer')].map(e => {
  const d = e.data || (e.__data && e.__data.data) || (e.polymerController && e.polymerController.data);
  return d ? JSON.stringify(d) : null; }).filter(Boolean)"""
# Every video/short linked from the results (shorts shelves and new lockups carry no renderer data).
JS_LINKS = """() => [...document.querySelectorAll('ytd-item-section-renderer a[href*="watch?v="], ytd-item-section-renderer a[href^="/shorts/"]')]
  .map(a => { const h = a.getAttribute('href'); const short = h.startsWith('/shorts/');
    const m = short ? h.match(/shorts\\/([\\w-]{11})/) : h.match(/[?&]v=([\\w-]{11})/);
    return m ? {videoId: m[1], short, title: a.getAttribute('title') || a.getAttribute('aria-label') || null} : null; })
  .filter(Boolean)"""
# Bring the 'load more' sentinel into view, as scrolling to the end of the list does for a reader.
JS_MORE = """() => { const c = document.querySelector('ytd-continuation-item-renderer'); if (c) c.scrollIntoView(); }"""


def _text(o):
    if not o:
        return None
    if isinstance(o, str):
        return o
    if "simpleText" in o:
        return o["simpleText"]
    if "runs" in o:
        return "".join(r.get("text", "") for r in o["runs"])
    if "content" in o:
        return o["content"]
    return None


def _find(o, key, acc=None):
    acc = [] if acc is None else acc
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                acc.append(v)
            _find(v, key, acc)
    elif isinstance(o, list):
        for v in o:
            _find(v, key, acc)
    return acc


class YouTubeAdapter(Adapter):
    platform = "youtube"

    def __init__(self, cfg, browser):
        super().__init__(cfg, browser)
        self.max_details = int(cfg.get("collection", "max_detail_pages_per_run", default=15))
        # Across all jobs: with many topics, a per-run cap alone could still reach the level
        # (~200 video pages/hour) at which YouTube showed its bot check.
        self.max_details_hour = int(cfg.platform("youtube").get("max_detail_pages_per_hour", 60))
        self._detail_times = []
        # When YouTube's bot check appears on video pages, detail fetching pauses; persisted so a
        # worker restart does not probe again immediately.
        self._block_file = cfg.path("state_dir") / "youtube_detail_block.json"
        try:
            self.detail_blocked_until = float(json.loads(self._block_file.read_text())["until"])
        except (OSError, ValueError, KeyError):
            self.detail_blocked_until = 0.0

    def collect(self, job, ctx):
        q = job["query"]
        url = f"{BASE}/results?search_query={urllib.parse.quote_plus(q)}&sp=CAI%253D"
        page = self.browser.open(url, wait_for="ytd-video-renderer")
        try:
            data = self.browser.evaluate(page, "() => window.ytInitialData")
            if not data or "contents" not in data:
                raise LayoutChanged("ytInitialData missing on search page")
            renderers = _find(data, "videoRenderer")
            shorts = self._shorts(data)
            if not renderers and not shorts:
                if "No results found" in (page.inner_text("body") or ""):
                    yield {"checkpoint": dict(ctx.checkpoint, last_empty=True)}
                    return
                raise LayoutChanged("no videoRenderer in search results")

            cp = dict(ctx.checkpoint)
            depth = min(MAX_DEPTH, int(cp.get("backfill_depth", 0)) + ctx.backfill_pages)
            seen = {r["videoId"]: r for r in renderers if "videoId" in r}   # full renderer data
            links = {s["videoId"]: s for s in shorts}                       # id-only entries
            page.mouse.move(600, 400)
            stale = 0
            for _ in range(depth + 1):
                before = len(seen) + len(links)
                for raw in self.browser.evaluate(page, JS_RENDERED) or []:
                    try:
                        r = json.loads(raw)
                    except ValueError:
                        continue
                    if r.get("videoId"):
                        seen.setdefault(r["videoId"], r)
                for ln in self.browser.evaluate(page, JS_LINKS) or []:
                    if ln["videoId"] not in seen:
                        links.setdefault(ln["videoId"], ln)
                stale = stale + 1 if len(seen) + len(links) == before else 0
                if stale >= 2:
                    break   # end of results
                self.browser.evaluate(page, JS_MORE)
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(2500)
            cp["backfill_depth"] = depth
        finally:
            page.close()

        ids = list(seen) + [v for v in links if v not in seen]
        known = ctx.is_known(ids)
        enrich = self.cfg.get("collection", "enrich_details", default=True)
        # stored earlier but the detail page failed (e.g. network outage): enrich again now
        retry_detail = ctx.lacking(known, "detail_page") if enrich and hasattr(ctx, "lacking") else set()
        known -= retry_detail
        details_done = 0
        if enrich and time.time() < self.detail_blocked_until:
            left_h = (self.detail_blocked_until - time.time()) / 3600
            yield {"health": ("degraded", f"video detail pages paused (YouTube bot check), "
                                          f"re-check in {left_h:.1f}h; search results still collected")}
        for vid in ids:
            r = seen.get(vid)
            post = self._from_renderer(r, job, url) if r else self._from_short(links[vid], job, url)
            if vid in known:
                # Already stored: only refresh engagement numbers; keep stored full text.
                post.text = None
                post.title = None
                post.raw = None
                yield post
                continue
            # Detail pages are capped per run (the rest are picked up by later runs) and paused
            # entirely while YouTube shows its bot check.
            now = time.time()
            self._detail_times = [t for t in self._detail_times if now - t < 3600]
            if (enrich and details_done < self.max_details and now >= self.detail_blocked_until
                    and len(self._detail_times) < self.max_details_hour):
                details_done += 1
                self._detail_times.append(now)
                try:
                    self._enrich(post)
                except AccessBlocked as e:
                    pause = int(self.cfg.get("collection", "blocked_recheck_s", default=21600))
                    self.detail_blocked_until = time.time() + pause
                    self._block_file.write_text(json.dumps({"until": self.detail_blocked_until, "reason": str(e)}))
                    log.warning("youtube detail pages blocked (%s); pausing them for %ds, search continues", e, pause)
                    yield {"health": ("degraded", f"video detail pages paused {pause // 3600}h: {e}")}
                except TransientError as e:
                    log.warning("youtube detail page failed for %s: %s (keeping search data)", vid, e)
                    post.extracted["detail_error"] = str(e)[:300]
            yield post
        yield {"checkpoint": cp}

    # ------------------------------------------------------------ search parsing
    def _shorts(self, data):
        out = []
        for lv in _find(data, "shortsLockupViewModel"):
            vid = (lv.get("onTap", {}).get("innertubeCommand", {}).get("reelWatchEndpoint", {}).get("videoId"))
            if vid:
                out.append({"videoId": vid, "raw": lv,
                            "title": (lv.get("overlayMetadata", {}).get("primaryText", {}) or {}).get("content"),
                            "views": (lv.get("overlayMetadata", {}).get("secondaryText", {}) or {}).get("content")})
        for rr in _find(data, "reelItemRenderer"):
            if rr.get("videoId"):
                out.append({"videoId": rr["videoId"], "raw": rr, "title": _text(rr.get("headline")),
                            "views": _text(rr.get("viewCountText"))})
        return out

    def _from_short(self, s, job, src):
        """An id found in a shorts shelf or as a plain link: little data until the detail page is read."""
        vid = s["videoId"]
        is_short = s.get("short", "raw" in s)
        return Post(platform="youtube", post_id=vid,
                    post_url=f"{BASE}/shorts/{vid}" if is_short else f"{BASE}/watch?v={vid}",
                    post_type="short" if is_short else "video",
                    title=s.get("title"), views=parse_count(s.get("views")),
                    raw={"search_result": s.get("raw")} if s.get("raw") else None,
                    source=self.source(src, job))

    def _from_renderer(self, r, job, src):
        vid = r["videoId"]
        owner_runs = (r.get("ownerText") or r.get("longBylineText") or {}).get("runs") or [{}]
        nav = owner_runs[0].get("navigationEndpoint", {})
        handle_path = nav.get("commandMetadata", {}).get("webCommandMetadata", {}).get("url")
        badges = [b.get("metadataBadgeRenderer", {}).get("style", "") for b in r.get("ownerBadges", [])]
        published_txt = _text(r.get("publishedTimeText"))
        thumbs = (r.get("thumbnail") or {}).get("thumbnails") or []
        is_live = any("LIVE" in (b.get("metadataBadgeRenderer", {}).get("style", "")) for b in r.get("badges", []))
        snippet = " ".join(_text(s.get("snippetText")) or "" for s in r.get("detailedMetadataSnippets", []))
        post = Post(
            platform="youtube", post_id=vid, post_url=f"{BASE}/watch?v={vid}",
            post_type="live" if is_live else "video",
            title=_text(r.get("title")), text=(_text(r.get("descriptionSnippet")) or snippet or None),
            published_at=relative_to_datetime(published_txt),
            published_at_precision="relative_estimate" if published_txt else None,
            views=parse_count(_text(r.get("viewCountText"))),
            author=Author(platform="youtube", display_name=owner_runs[0].get("text"),
                          account_id=nav.get("browseEndpoint", {}).get("browseId"),
                          username=handle_path.lstrip("/") if handle_path else None,
                          profile_url=f"{BASE}{handle_path}" if handle_path else None,
                          verified=any("VERIFIED" in b for b in badges) if badges is not None else None),
            source=self.source(src, job),
            extracted={"published_text": published_txt, "length_text": _text(r.get("lengthText"))},
            raw={"search_result": r},
        )
        if thumbs:
            t = thumbs[-1]
            post.media.append(Media(kind="thumbnail", source_url=t["url"].split("?")[0] if "i.ytimg.com" in t["url"] else t["url"],
                                    width=t.get("width"), height=t.get("height")))
        return post

    # ------------------------------------------------------------ watch page
    def _enrich(self, post):
        page = self.browser.open(post.post_url if post.post_type != "short" else f"{BASE}/watch?v={post.post_id}",
                                 settle_s=2.5)
        try:
            pr = self.browser.evaluate(page, "() => window.ytInitialPlayerResponse") or {}
            idata = self.browser.evaluate(page, "() => window.ytInitialData") or {}
        finally:
            page.close()
        vd = pr.get("videoDetails") or {}
        mf = (pr.get("microformat") or {}).get("playerMicroformatRenderer") or {}
        if not vd:
            ps = pr.get("playabilityStatus") or {}
            reason = ps.get("reason") or ""
            if ps.get("status") == "LOGIN_REQUIRED" and "age" in reason.lower():
                # Age-restricted: needs sign-in by design. Recorded once, not retried.
                post.extracted.update(detail_page=False, age_restricted=True, detail_reason=reason)
                return
            if ps.get("status") == "LOGIN_REQUIRED":
                # YouTube's bot check ("Sign in to confirm you're not a bot"): an access block.
                raise AccessBlocked(f"YouTube video pages require sign-in now: {reason or 'LOGIN_REQUIRED'}")
            raise TransientError(f"no videoDetails for {post.post_id} (playability: {ps.get('status')} {reason})")
        post.title = vd.get("title") or post.title
        post.text = vd.get("shortDescription") or post.text
        pub = mf.get("publishDate") or mf.get("uploadDate")
        if pub:
            try:
                post.published_at = dt.datetime.fromisoformat(pub).astimezone(dt.timezone.utc)
                post.published_at_precision = "exact"
            except ValueError:
                pass
        post.views = parse_count(vd.get("viewCount")) if vd.get("viewCount") else post.views
        post.likes = parse_count(mf.get("likeCount")) if mf.get("likeCount") else None
        if vd.get("isLiveContent"):
            post.post_type = "live"
        # comments count from the comments panel header
        for p in _find(idata, "engagementPanelSectionListRenderer"):
            if p.get("panelIdentifier") == "engagement-panel-comments-section":
                hdr = (p.get("header") or {}).get("engagementPanelTitleHeaderRenderer") or {}
                post.comments = parse_count(_text(hdr.get("contextualInfo")))
        subs = _find(idata, "subscriberCountText")
        if post.author is None:
            post.author = Author(platform="youtube")
        post.author.account_id = vd.get("channelId") or post.author.account_id
        post.author.display_name = vd.get("author") or post.author.display_name
        if mf.get("ownerProfileUrl"):
            post.author.profile_url = mf["ownerProfileUrl"].replace("http://", "https://")
            post.author.username = post.author.profile_url.rsplit("/", 1)[-1]
        if subs:
            post.author.follower_count = parse_count(_text(subs[0]))
            post.author.raw = {"subscriber_text": _text(subs[0])}

        fmts = (pr.get("streamingData") or {}).get("adaptiveFormats", []) + \
               (pr.get("streamingData") or {}).get("formats", [])
        formats = [{k: f.get(k) for k in ("itag", "mimeType", "width", "height", "fps", "bitrate",
                                          "contentLength", "qualityLabel", "audioQuality")} for f in fmts]
        best = max((f for f in fmts if f.get("width")), key=lambda f: (f["width"] * f.get("height", 0), f.get("fps", 0)),
                   default=None)
        dur = float(vd["lengthSeconds"]) if vd.get("lengthSeconds") else None
        post.media = [m for m in post.media if m.kind != "video"]
        post.media.append(Media(
            kind="video", source_url=f"{BASE}/watch?v={post.post_id}",
            width=best.get("width") if best else None, height=best.get("height") if best else None,
            fps=best.get("fps") if best else None, duration_s=dur,
            file_format=(best.get("mimeType") or "").split(";")[0] if best else None,
            declared_size=int(best["contentLength"]) if best and best.get("contentLength") else None,
            extra={"formats": formats}))
        mthumb = ((mf.get("thumbnail") or {}).get("thumbnails") or [{}])[-1]
        if mthumb.get("url"):
            post.media = [m for m in post.media if m.kind != "thumbnail"]
            post.media.append(Media(kind="thumbnail", source_url=mthumb["url"], width=mthumb.get("width"),
                                    height=mthumb.get("height")))
        captions = [{"language": c.get("languageCode"), "kind": c.get("kind") or "manual",
                     "name": _text(c.get("name"))}
                    for c in ((pr.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks", [])]
        post.hashtags = [h.lstrip("#") for h in (vd.get("keywords") or []) if h.startswith("#")] or post.hashtags
        post.extracted.update({
            "keywords": vd.get("keywords"), "category": mf.get("category"), "duration_s": dur,
            "is_family_safe": mf.get("isFamilySafe"), "is_unlisted": mf.get("isUnlisted"),
            "is_live_content": vd.get("isLiveContent"), "captions_available": captions,
            "available_countries_count": len(mf.get("availableCountries") or []) or None,
            "detail_page": True,
        })
        post.raw = dict(post.raw or {}, video_details=vd, microformat=mf)
