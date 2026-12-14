"""Facebook public pages, through the website in a real browser (no Graph API, no
third-party service).

Job type
  page   facebook.com/<page>/        newest timeline post(s) embedded in the page
         facebook.com/<page>/reels/  links to the page's recent reels; each new reel's
                                     own page is opened and read

What a logged-out visitor gets (tested 2026-12-04): the page embeds its newest post as
structured data (text, exact time, reactions, comments, shares, video views, photos and
video files), and the Reels tab lists ~10 recent reels. Scrolling further shows a login
wall, and post search (facebook.com/search/posts) requires login. Both are recorded,
never worked around. Repeated runs accumulate each page's new posts over time.

Reel pages also embed reels Facebook recommends from other pages; only the page's own
reel (`data.video.creation_story`) is used. A reel's reaction/comment/share counts are
read from the labels on its own buttons ("Like, 242 reactions").
"""
import json
import logging
import re

from ..errors import AccessBlocked, LayoutChanged, TransientError
from ..models import Author, Media, Post, parse_count
from .base import Adapter, from_ms

log = logging.getLogger(__name__)
BASE = "https://www.facebook.com"
JS_JSON = "() => [...document.querySelectorAll('script[type=\"application/json\"]')].map(s => s.textContent)"
JS_REEL_LINKS = r"""() => [...new Set([...document.querySelectorAll('a[href*="/reel/"]')]
  .map(a => (a.href.match(/\/reel\/(\d+)/) || [])[1]).filter(Boolean))]"""
JS_ARIA = r"""() => [...document.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label'))
  .filter(t => /^(Like|Comment|Share),\s/.test(t))"""
UNAVAILABLE = ("this content isn't available", "this page isn't available", "content isn't available right now")


def _walk(o, pred, skip=("attached_story", "lasso_blue_feed", "comet_ufi_comments", "interesting_top_level_comments")):
    stack = [o]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if pred(x):
                yield x
            stack.extend(v for k, v in x.items() if k not in skip)
        elif isinstance(x, list):
            stack.extend(reversed(x))


def _first(o, key, pred=lambda v: v is not None):
    for d in _walk(o, lambda d: key in d and pred(d[key])):
        return d[key]
    return None


def _count(v):
    if isinstance(v, dict):
        v = v.get("count")
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _scripts(page, browser):
    out = []
    for s in browser.evaluate(page, JS_JSON) or []:
        if "creation_time" in s or "creation_story" in s:
            try:
                out.append(json.loads(s))
            except ValueError:
                pass
    return out


def _media_items(node):
    """Photos/videos of a story's attachments (albums included). Returns [Media]."""
    out, seen = [], set()
    medias = []
    for att in node.get("attachments") or []:
        sa = ((att.get("styles") or {}).get("attachment") or {})
        subs = (sa.get("all_subattachments") or {}).get("nodes") or []
        medias += [s.get("media") for s in subs if s.get("media")] or [sa.get("media") or att.get("media")]
    for m in medias:
        if not isinstance(m, dict) or m.get("id") in seen:
            continue
        seen.add(m.get("id"))
        t = m.get("__typename")
        if t == "Video":
            leg = m.get("videoDeliveryLegacyFields") or {}
            url = leg.get("browser_native_hd_url") or leg.get("browser_native_sd_url")
            dur = _num(m.get("playable_duration_in_ms"))
            if url:
                drm = bool(m.get("drm_info"))
                out.append(Media(kind="video", source_url=url, width=_num(m.get("original_width") or m.get("width")),
                                 height=_num(m.get("original_height") or m.get("height")),
                                 duration_s=dur / 1000 if dur else None, file_format="mp4",
                                 extra={"video_id": m.get("id"), "quality": "hd" if leg.get("browser_native_hd_url") else "sd",
                                        **({"no_download": True, "reason": "DRM protected"} if drm else {})}))
            thumb = ((m.get("preferred_thumbnail") or {}).get("image") or m.get("thumbnailImage") or m.get("image") or {})
            if thumb.get("uri"):
                out.append(Media(kind="thumbnail", source_url=thumb["uri"], extra={"video_id": m.get("id")}))
        elif t == "Photo":
            img = m.get("photo_image") or m.get("image") or {}
            if img.get("uri"):
                vi = m.get("viewer_image") or {}
                out.append(Media(kind="image", source_url=img["uri"], width=_num(img.get("width") or vi.get("width")),
                                 height=_num(img.get("height") or vi.get("height")),
                                 extra={"photo_id": m.get("id"), "alt": m.get("accessibility_caption"),
                                        "full_size": {"width": _num(vi.get("width")), "height": _num(vi.get("height"))}}))
    return out


class FacebookAdapter(Adapter):
    platform = "facebook"

    def __init__(self, cfg, browser):
        super().__init__(cfg, browser)
        self.max_reels = int(cfg.platform("facebook").get("max_new_reels_per_run", 6))

    def collect(self, job, ctx):
        if job["query_type"] != "page":
            raise LayoutChanged(f"unsupported facebook job type {job['query_type']}")
        handle = job["query"].strip().strip("/")
        url = f"{BASE}/{handle}/"
        page = self.browser.open(url, settle_s=4)
        try:
            docs = _scripts(page, self.browser)
            body = (page.inner_text("body") or "")[:3000].lower()
            meta = self.browser.evaluate(page, """() => ({
                d: document.querySelector('meta[property="og:description"]')?.content || null,
                t: document.querySelector('meta[property="og:title"]')?.content || null })""") or {}
        finally:
            page.close()
        if not docs and any(t in body for t in UNAVAILABLE):
            yield {"health": ("degraded", f"facebook page '{handle}' not available")}
            yield {"checkpoint": dict(ctx.checkpoint, unavailable=True)}
            return
        followers = None
        m = re.search(r"([\d.,]+[KMB]?) followers", meta.get("d") or "", re.I)
        if m:
            followers = parse_count(m.group(1))
        page_info = {"handle": handle, "name": meta.get("t"), "followers": followers,
                     "followers_text": m.group(1) if m else None}
        stories = []
        for d in docs:
            for st in _walk(d, lambda o: o.get("__typename") == "Story" and o.get("post_id") and o.get("creation_time")):
                if st["post_id"] not in {s["post_id"] for s in stories}:
                    stories.append(st)
        for st in stories:
            yield self._from_story(st, job, url, page_info)

        # ---- reels tab
        cp = dict(ctx.checkpoint)
        seen = dict(cp.get("reels") or {})            # reel video id -> post_id already stored
        rpage = self.browser.open(f"{url}reels/", settle_s=4)
        try:
            reel_ids = self.browser.evaluate(rpage, JS_REEL_LINKS) or []
        finally:
            rpage.close()
        new = [r for r in reel_ids if r not in seen][: self.max_reels]
        for rid in new:
            try:
                post = self._reel(rid, job, url, page_info)
            except (TransientError, LayoutChanged) as e:
                log.warning("facebook reel %s failed: %s", rid, e)
                continue
            if post is None:
                seen[rid] = None
                continue
            seen[rid] = post.post_id
            yield post
            cp["reels"] = dict(list(seen.items())[-500:])
            yield {"checkpoint": cp}
        cp.update(reels=dict(list(seen.items())[-500:]), last_stories=len(stories), last_reel_links=len(reel_ids))
        yield {"checkpoint": cp}

    # ------------------------------------------------------------------ timeline story
    def _from_story(self, st, job, list_url, page_info):
        fb = _first(st, "comet_ufi_summary_and_actions_renderer") or {}
        fb = fb.get("feedback") or fb
        msg = _first(st, "message", lambda v: isinstance(v, dict) and isinstance(v.get("text"), str))
        actor = (st.get("actors") or [{}])[0]
        title = _first(st, "title", lambda v: isinstance(v, dict) and v.get("ranges"))
        verified = None
        if title:
            ent = [(r.get("entity") or {}) for r in title.get("ranges") or []]
            verified = next((e.get("is_verified") for e in ent if e.get("id") == actor.get("id")
                             and e.get("is_verified") is not None), None)
        comments = _num(_first(fb, "comments", lambda v: isinstance(v, dict) and "total_count" in v) and
                        _first(fb, "comments", lambda v: isinstance(v, dict) and "total_count" in v)["total_count"])
        media = _media_items(st)
        ptype = ("video" if any(x.kind == "video" for x in media) else
                 "photo" if any(x.kind == "image" for x in media) else "status")
        permalink = st.get("permalink_url") or _first(st, "permalink_url")
        if permalink and "/reel/" in permalink:
            ptype = "reel"
        return Post(
            platform="facebook", post_id=str(st["post_id"]), post_url=permalink, post_type=ptype,
            text=(msg or {}).get("text"),
            published_at=from_ms(int(st["creation_time"]) * 1000), published_at_precision="exact",
            author=self._author(actor.get("name"), actor.get("id"), actor.get("url"), verified, page_info),
            likes=_count(fb.get("reaction_count")),        # all reactions (like, love, ...)
            comments=comments, shares=_count(fb.get("share_count")), views=_num(fb.get("video_view_count")),
            media=media, source=self.source(list_url, job),
            extracted={
                "story_id": st.get("id"), "reactions_total": _count(fb.get("reaction_count")),
                "top_reactions": {(e.get("node") or {}).get("localized_name") or (e.get("node") or {}).get("id"):
                                  e.get("reaction_count") for e in (fb.get("top_reactions") or {}).get("edges") or []} or None,
                "page_handle": page_info["handle"], "page_followers_text": page_info.get("followers_text"),
                "source_section": "timeline",
            },
            raw={k: v for k, v in st.items() if k not in ("encrypted_tracking", "encrypted_click_tracking")},
        )

    def _author(self, name, aid, url, verified, page_info):
        handle = page_info["handle"]
        same = url and url.rstrip("/").lower().endswith("/" + handle.lower())
        return Author(platform="facebook", username=handle if same else None, display_name=name,
                      account_id=str(aid) if aid else None, profile_url=url, verified=verified,
                      follower_count=page_info.get("followers") if same else None)

    # ------------------------------------------------------------------ reels
    def _reel(self, reel_id, job, list_url, page_info):
        url = f"{BASE}/reel/{reel_id}/"
        page = self.browser.open(url, settle_s=4)
        try:
            docs = _scripts(page, self.browser)
            aria = self.browser.evaluate(page, JS_ARIA) or []
            body = (page.inner_text("body") or "")[:1500].lower()
        finally:
            page.close()
        story, holder = None, None
        for d in docs:
            for v in _walk(d, lambda o: isinstance(o.get("creation_story"), dict)
                           and o["creation_story"].get("creation_time") and str(o.get("id")) == reel_id):
                story, holder = v["creation_story"], v
                break
            if story:
                break
        if story is None:
            if any(t in body for t in UNAVAILABLE):
                return None
            raise LayoutChanged(f"facebook reel {reel_id}: creation_story not found")
        sf = story.get("short_form_video_context") or {}
        owner = sf.get("video_owner") or {}
        pv = sf.get("playback_video") or {}
        leg = pv.get("videoDeliveryLegacyFields") or {}
        vid = sf.get("video") or {}
        dur = _num(vid.get("playable_duration_in_ms"))
        counts = {}
        for label in aria:                       # "Like, 242 reactions" / "Comment, 9 comments" / "Share, 16 shares"
            k, _, rest = label.partition(",")
            n = re.match(r"\s*([\d.,]+[KMB]?)", rest)
            if n and k not in counts:
                counts[k] = parse_count(n.group(1))
        media = []
        vurl = leg.get("browser_native_hd_url") or leg.get("browser_native_sd_url")
        if vurl:
            media.append(Media(kind="video", source_url=vurl, width=_num(pv.get("width")), height=_num(pv.get("height")),
                               duration_s=dur / 1000 if dur else None, file_format="mp4",
                               extra={"video_id": reel_id, "quality": "hd" if leg.get("browser_native_hd_url") else "sd"}))
        thumb = ((pv.get("preferred_thumbnail") or {}).get("image") or {}).get("uri") or vid.get("first_frame_thumbnail")
        if thumb:
            media.append(Media(kind="thumbnail", source_url=thumb, extra={"video_id": reel_id}))
        return Post(
            platform="facebook", post_id=str(story.get("post_id") or reel_id), post_url=url, post_type="reel",
            text=(story.get("message") or {}).get("text"),
            published_at=from_ms(int(story["creation_time"]) * 1000), published_at_precision="exact",
            author=self._author(owner.get("name"), owner.get("id") or (vid.get("owner") or {}).get("id"),
                                owner.get("url"), owner.get("is_verified"), page_info),
            likes=counts.get("Like"), comments=counts.get("Comment"), shares=counts.get("Share"), views=None,
            media=media, source=self.source(list_url, job, post_page=url),
            extracted={"reel_video_id": reel_id, "story_id": story.get("id"), "duration_s": dur / 1000 if dur else None,
                       "reactions_total": counts.get("Like"), "page_handle": page_info["handle"],
                       "page_followers_text": page_info.get("followers_text"), "source_section": "reels",
                       "counts_source": "button labels on the reel page"},
            raw={"creation_story": {k: v for k, v in story.items() if k not in ("encrypted_tracking", "tracking")},
                 "button_labels": aria},
        )
