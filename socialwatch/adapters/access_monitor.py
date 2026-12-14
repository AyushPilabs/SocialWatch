"""Access monitor for platforms where anonymous browser access was blocked when
tested (see docs/PLATFORM_FEASIBILITY.md). It does NOT collect posts.

Every few hours it opens one public page per platform, like a logged-out visitor,
and records in platform_health whether it is blocked, needs login, is unreachable,
or is visible. It never logs in, solves CAPTCHAs, rotates IPs or spoofs anything.
If a platform becomes visible, its status says so; a real collector for it then
has to be written and tested (none is faked here).
"""
import logging

from ..errors import AccessBlocked, TransientError
from .base import Adapter

log = logging.getLogger(__name__)

# name -> (url, css selector that would indicate visible posts)
TARGETS = {
    "x": ("https://x.com/search?q=%22Indian%20Army%22&f=live", "article[data-testid='tweet']"),
    "reddit": ("https://www.reddit.com/search/?q=Indian+Army&sort=new", "shreddit-post, a[href*='/comments/']"),
    "instagram": ("https://www.instagram.com/explore/tags/indianarmy/", "a[href*='/p/'], a[href*='/reel/']"),
    "facebook": ("https://www.facebook.com/search/posts/?q=Indian%20Army", "div[role='article']"),
    "tiktok": ("https://www.tiktok.com/search?q=Indian%20Army", "a[href*='/video/']"),
    "bluesky": ("https://bsky.app/search?q=Indian%20Army", "[data-testid^='feedItem']"),
}
LOGIN_TEXT = ("search is currently unavailable when logged out", "log in to", "sign in to",
              "log into instagram", "you must log in")


class AccessMonitorAdapter(Adapter):
    platform = "access_monitor"

    def collect(self, job, ctx):
        name = job["query"]
        url, selector = TARGETS[name]
        result = {"target": name, "url": url}
        try:
            page = self.browser.open(url, settle_s=4)
        except AccessBlocked as e:
            result.update(status="blocked", note=str(e))
        except TransientError as e:
            # Connection timeouts here are typically network-level unavailability
            # (e.g. TikTok is not reachable from India). Recorded, not worked around.
            result.update(status="unreachable", note=str(e)[:300])
        else:
            try:
                n = len(page.query_selector_all(selector))
                body = (page.inner_text("body") or "")[:3000].lower()
                login = next((t for t in LOGIN_TEXT if t in body), None)
                if n > 0 and not login:
                    result.update(status="visible", note=f"{n} post elements visible anonymously; "
                                                         f"no collector implemented/tested yet")
                elif login:
                    result.update(status="login_required", note=f"page says: '{login}'")
                else:
                    result.update(status="no_content", note=f"page loaded ({page.url[:100]}) but no posts visible")
            finally:
                page.close()
        yield {"access_result": result}
        yield {"checkpoint": dict(ctx.checkpoint, last=result)}
