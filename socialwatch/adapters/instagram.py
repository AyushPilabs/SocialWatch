"""Instagram, through the website in a real browser (no Instagram API, no third-party service).

Job types
  hashtag  instagram.com/explore/tags/<tag>/  (Instagram shows it as keyword search for "#tag")
  keyword  instagram.com/explore/search/keyword/?q=<words>
  account  instagram.com/<username>/          (the profile grid: latest 12 posts)

Search needs a logged-in session (`socialwatch import-cookies instagram <file>` or
`socialwatch login instagram`). Without one, Instagram redirects search to its login page:
the job is recorded as blocked and paused, never worked around. Public profiles work
logged out.

Each post is read from its own page (instagram.com/p/<code>/), from the media object
the page embeds for its own rendering: exact time, caption, like and comment counts,
author (username, full name, verified), every carousel item, image and video files,
dimensions; video duration from the embedded DASH manifest. View/play counts are not
in that object (stored null). New posts per run are capped, and pages are opened with
the configured politeness delay.

Optional (config.toml platforms.instagram.discover_accounts, off by default): for each
"keyword" job, also type the keyword into Instagram's own search box and queue every
account its live autocomplete dropdown shows as a normal 'account' job -- see
_discover_accounts/_register_discovered_account below.
"""
import json
import logging
import re
import urllib.parse

from ..errors import AccessBlocked, LayoutChanged, TransientError
from ..models import Author, Media, Post, parse_count
from .base import Adapter, from_ms

log = logging.getLogger(__name__)
BASE = "https://www.instagram.com"
JS_LINKS = r"""() => [...new Set([...document.querySelectorAll('a[href*="/p/"], a[href*="/reel/"]')]
  .map(a => a.getAttribute('href').split('?')[0]))]"""
JS_JSON = "() => [...document.querySelectorAll('script[type=\"application/json\"]')].map(s => s.textContent)"
CODE_RE = re.compile(r"/(p|reel|tv)/([A-Za-z0-9_-]{5,})/")
DUR_RE = re.compile(r'mediaPresentationDuration="PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?"')
NOT_FOUND = ("sorry, this page isn't available", "the link you followed may be broken")
PRODUCT = {"clips": "reel", "carousel_container": "carousel", "igtv": "igtv", "feed": None}

# Account discovery (discover_accounts config flag, off by default -- see config.toml comment).
# Live-tested 2026-12-11 against the real, logged-in session (see docs/conclusion.md Section
# 1.10): instagram.com/explore/ has a visible search <input>, but it is covered by a
# div[role="button"] placeholder that must be clicked first to activate real typing -- clicking
# the <input> directly times out ("intercepts pointer events"). That confirmed flow is what
# _discover_accounts below does. This is a different UI from the /explore/search/keyword/
# results page the "keyword" job type already scrapes above (that one lists posts, not accounts).
SEARCH_BOX_SEL = ('input[aria-label="Search Input"], input[aria-label="Search input"], '
                  'input[placeholder="Search"]')
JS_ALL_HREFS = r"""() => [...new Set([...document.querySelectorAll('a[href^="/"]')]
  .map(a => a.getAttribute('href')))]"""
PROFILE_HREF_RE = re.compile(r"^/([A-Za-z0-9._]{1,30})/$")
RESERVED_PATHS = {"explore", "accounts", "direct", "reels", "stories", "p", "tv", "legal", "about",
                  "api", "developer", "privacy", "terms", "ads", "challenge", "emails", "web", "reel",
                  "popular", "lite", "inbox"}


def _find_media(obj, code):
    """The embedded media object of this shortcode (logged-in and logged-out pages differ in path)."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if o.get("code") == code and "taken_at" in o:
                return o
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


def _duration(item):
    m = DUR_RE.search(item.get("video_dash_manifest") or "")
    if not m:
        return item.get("video_duration")
    h, mi, s = m.groups()
    return round(int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0), 3)


def _best_image(item):
    cands = (item.get("image_versions2") or {}).get("candidates") or []
    if not cands:
        return None
    # candidates are largest first; width/height are sometimes omitted
    return max(cands, key=lambda c: (c.get("width") or 0) * (c.get("height") or 0)) if any(
        c.get("width") for c in cands) else cands[0]


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


class InstagramAdapter(Adapter):
    platform = "instagram"

    def __init__(self, cfg, browser):
        super().__init__(cfg, browser)
        pc = cfg.platform("instagram")
        self.max_new = int(pc.get("max_new_posts_per_run", 6))
        self.max_refresh = int(pc.get("max_refresh_per_run", 2))

    # ------------------------------------------------------------------ listing
    def collect(self, job, ctx):
        qtype, q = job["query_type"], job["query"].strip()
        if qtype == "hashtag":
            url = f"{BASE}/explore/tags/{urllib.parse.quote(q.lstrip('#'))}/"
        elif qtype == "keyword":
            url = f"{BASE}/explore/search/keyword/?q={urllib.parse.quote(q)}"
        elif qtype == "account":
            url = f"{BASE}/{q.lstrip('@')}/"
        else:
            raise LayoutChanged(f"unsupported instagram job type {qtype}")
        page = self.browser.open(url, wait_for="a[href*='/p/'], a[href*='/reel/']", settle_s=3)
        try:
            hrefs = self.browser.evaluate(page, JS_LINKS) or []
            body = (page.inner_text("body") or "")[:3000].lower()
            profile = self._profile(page) if qtype == "account" else None
        finally:
            page.close()

        if qtype == "keyword" and self.cfg.platform("instagram").get("discover_accounts"):
            try:
                for uname in self._discover_accounts(q):
                    self._register_discovered_account(ctx, job, uname, q)
            except Exception as e:   # best-effort side feature: never break normal post scraping
                log.warning("[instagram] account discovery for %r failed: %s", q, e)

        codes = []
        for h in hrefs:
            m = CODE_RE.search(h)
            if m and m.group(2) not in codes:
                codes.append(m.group(2))
        if not codes:
            if any(t in body for t in NOT_FOUND):
                yield {"health": ("degraded", f"instagram {qtype} '{q}' not found")}
                yield {"checkpoint": dict(ctx.checkpoint, last_count=0, not_found=True)}
                return
            if "log in" in body and "sign up" in body and qtype != "account":
                raise AccessBlocked("instagram search needs a logged-in session")
            no_results = "no results" in body or "couldn't find anything" in body
            yield {"checkpoint": dict(ctx.checkpoint, last_count=0, no_results=no_results)}
            return

        known = ctx.is_known(codes)
        new = [c for c in codes if c not in known][: self.max_new]
        # A few already-stored posts get fresh like/comment counts each run (newest first).
        refresh = [c for c in codes if c in known][: self.max_refresh]
        done = 0
        for code in new + refresh:
            try:
                post = self._post(code, job, url, profile)
            except TransientError as e:
                log.warning("instagram post %s failed: %s", code, e)
                continue
            if post is None:
                continue
            if code in known:
                post.media = []          # media already recorded; only counts are refreshed
            done += 1
            yield post
        yield {"checkpoint": dict(ctx.checkpoint, last_count=len(codes), last_new=len(new),
                                  newest_codes=codes[:12])}

    def _profile(self, page):
        """Public profile facts shown on the profile page (counts are Instagram's rounded text).
        bio comes from meta[name="description"] (e.g. '12K Followers, 3 Following, 40 Posts -
        Name (@user) on Instagram: "bio text here"') -- live-verified 2026-12-12 against the
        real session (narendramodi's page) rather than the embedded JSON script tags, which also
        embed *other* suggested accounts' data on the same page and so risk reading the wrong
        user's biography if matched carelessly."""
        meta = self.browser.evaluate(page, """() => ({
            d: document.querySelector('meta[property="og:description"]')?.content || null,
            desc: document.querySelector('meta[name="description"]')?.content || null,
            t: document.querySelector('meta[property="og:title"]')?.content || null })""") or {}
        out = {}
        m = re.match(r"\s*([\d.,]+[KMB]?) Followers", meta.get("d") or "", re.I)
        if m:
            out["followers"] = parse_count(m.group(1))
            out["followers_text"] = m.group(1)
        bm = re.search(r'on Instagram:\s*"(.*)"\s*$', meta.get("desc") or "")
        if bm:
            out["bio"] = bm.group(1)
        return out

    # --------------------------------------------------------- account discovery (optional)
    def _discover_accounts(self, q):
        """Type q into Instagram's own search box (on /explore/) and read the account
        usernames shown in its live autocomplete dropdown -- NOT the /explore/search/
        keyword/ results page (that only lists posts; see collect() above). Best-effort
        and self-contained: any selector mismatch or timeout returns [] rather than
        raising, so a future layout change here can never break the keyword job's normal
        post collection (collect() also wraps its call to this in its own try/except)."""
        max_accounts = int(self.cfg.platform("instagram").get("max_accounts_per_keyword", 5))
        if max_accounts <= 0:
            return []
        page = self.browser.open(f"{BASE}/explore/", wait_for=SEARCH_BOX_SEL, settle_s=2)
        try:
            overlay = page.locator('div[role="button"]').filter(has=page.locator("text=Search")).first
            if overlay.count() == 0:
                overlay = page.get_by_text("Search", exact=True).first
            overlay.click(timeout=5000)
            box = page.locator(SEARCH_BOX_SEL).first
            box.click(timeout=5000)
            box.type(q, delay=70)
            page.wait_for_timeout(1500)
            hrefs = self.browser.evaluate(page, JS_ALL_HREFS) or []
        finally:
            page.close()
        seen, out = set(), []
        for h in hrefs:
            m = PROFILE_HREF_RE.match(h)
            if not m:
                continue
            uname = m.group(1).lower()
            if uname in RESERVED_PATHS or uname in seen:
                continue
            seen.add(uname)
            out.append(uname)
            if len(out) >= max_accounts:
                break
        return out

    def _register_discovered_account(self, ctx, job, username, keyword):
        """Queue username as a normal 'account' job (reuses the existing account-scraping
        path above -- full profile + latest posts, no second implementation), tied to the
        topic that discovered it. The jobs table's (platform, query_type, query) uniqueness
        dedups for free across every keyword that ever discovers the same username; either
        way the discovery is logged, so which keyword found it is never lost."""
        topic_id = job["topic_id"]
        r = ctx.db.one(
            """INSERT INTO jobs (platform, query_type, query, topic_id, interval_s)
               VALUES ('instagram','account',%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (username, topic_id, self.cfg.platform("instagram").get("interval_s", 21600)))
        if r:
            if topic_id is not None:
                ctx.db.q(
                    """UPDATE topics SET instagram_accounts = array_append(instagram_accounts, %s)
                       WHERE id=%s AND NOT (%s = ANY(instagram_accounts))""",
                    (username, topic_id, username))
            ctx.db.log_event("instagram", job["id"], "info", "account_discovered",
                             f"@{username} discovered via keyword '{keyword}'")
        else:
            ctx.db.log_event("instagram", job["id"], "info", "account_already_known",
                             f"@{username} already tracked (seen again via keyword '{keyword}')")

    # ------------------------------------------------------------------ one post
    def _post(self, code, job, list_url, profile):
        url = f"{BASE}/p/{code}/"
        page = self.browser.open(url, settle_s=3)
        try:
            scripts = self.browser.evaluate(page, JS_JSON) or []
            body = (page.inner_text("body") or "")[:2000].lower()
        finally:
            page.close()
        item = None
        for s in scripts:
            if code in s and "taken_at" in s:
                try:
                    item = _find_media(json.loads(s), code)
                except ValueError:
                    continue
                if item:
                    break
        if item is None:
            if any(t in body for t in NOT_FOUND):
                return None                      # deleted or private since it was listed
            raise LayoutChanged(f"instagram post {code}: embedded media object not found")
        return self._parse(item, code, job, list_url, profile)

    def _parse(self, it, code, job, list_url, profile):
        user = it.get("user") or {}
        username = user.get("username")
        hidden = bool(it.get("like_and_view_counts_disabled"))
        ptype = PRODUCT.get(it.get("product_type"), it.get("product_type"))
        if ptype is None:
            ptype = {1: "photo", 2: "video", 8: "carousel"}.get(it.get("media_type"))
        media = []
        nodes = it.get("carousel_media") or [it]
        for i, n in enumerate(nodes):
            img = _best_image(n)
            vids = n.get("video_versions") or []
            if vids:
                v = vids[0]
                media.append(Media(kind="video", source_url=v["url"], width=v.get("width") or n.get("original_width"),
                                   height=v.get("height") or n.get("original_height"), duration_s=_duration(n),
                                   file_format="mp4", extra={"position": i}))
                if img:
                    media.append(Media(kind="thumbnail", source_url=img["url"], width=img.get("width"),
                                       height=img.get("height"), extra={"position": i}))
            elif img:
                media.append(Media(kind="image", source_url=img["url"],
                                   width=img.get("width") or n.get("original_width"),
                                   height=img.get("height") or n.get("original_height"),
                                   extra={"position": i, "alt": n.get("accessibility_caption")}))
        caption = (it.get("caption") or {}).get("text")
        # follower/bio only come from the profile page, so only an 'account' job's own posts
        # carry them -- a keyword/hashtag job never opens the author's profile page.
        is_account_job = job["query_type"] == "account"
        follower = (profile or {}).get("followers") if is_account_job else None
        bio = (profile or {}).get("bio") if is_account_job else None
        loc = it.get("location") or {}
        raw = {k: v for k, v in it.items() if k != "video_dash_manifest"}   # manifest is large XML
        return Post(
            platform="instagram", post_id=code,
            post_url=f"{BASE}/{'reel' if ptype == 'reel' else 'p'}/{code}/",
            post_type=ptype, text=caption,
            published_at=from_ms((it.get("taken_at") or 0) * 1000), published_at_precision="exact",
            author=Author(platform="instagram", username=username, display_name=user.get("full_name"),
                          account_id=str(user.get("pk") or user.get("id") or "") or None,
                          profile_url=f"{BASE}/{username}/" if username else None,
                          verified=user.get("is_verified"), follower_count=follower, description=bio),
            likes=None if hidden else _int(it.get("like_count")),
            comments=_int(it.get("comment_count")),
            views=None if hidden else _int(it.get("play_count") or it.get("view_count") or it.get("ig_play_count")),
            media=media, source=self.source(list_url, job, post_page=f"{BASE}/p/{code}/"),
            extracted={
                "shortcode": code, "media_pk": str(it.get("pk") or "") or None, "media_type": it.get("media_type"),
                "product_type": it.get("product_type"), "carousel_count": len(it.get("carousel_media") or []) or None,
                "width": it.get("original_width"), "height": it.get("original_height"),
                "video_duration_s": _duration(it) if it.get("video_versions") else None,
                "has_audio": it.get("has_audio"), "caption_is_edited": it.get("caption_is_edited"),
                "like_and_view_counts_disabled": hidden,
                "location": loc.get("name"), "location_id": str(loc.get("pk") or "") or None,
                "accessibility_caption": it.get("accessibility_caption"),
                "coauthors": [c.get("username") for c in it.get("coauthor_producers") or [] if c.get("username")] or None,
                "tagged_users": [((u.get("user") or {}).get("username")) for u in
                                 ((it.get("usertags") or {}).get("in") or [])] or None,
                "author_followers_text": (profile or {}).get("followers_text"),
            },
            raw=raw,
        )
