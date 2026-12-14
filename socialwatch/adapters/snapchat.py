"""Snapchat public Spotlight hashtag pages: https://www.snapchat.com/tag/<hashtag>

The page embeds its data as __NEXT_DATA__ (Next.js). Each spotlight includes the
creation timestamp, creator, description, hashtags, engagement counters and the
video/thumbnail URLs. Only hashtag pages are public; free-text search is not
(snapchat.com/search returns 404). The page lists the current top ~24 spotlights
for a hashtag; there is no public pagination, so historical depth is limited to
what Snapchat shows at each visit (repeated visits accumulate history over time).
"""
import json
import logging

from ..errors import LayoutChanged, TransientError
from ..models import Author, Media, Post, parse_count
from .base import Adapter, from_ms

log = logging.getLogger(__name__)


def _int(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v


class SnapchatAdapter(Adapter):
    platform = "snapchat"

    def collect(self, job, ctx):
        tag = job["query"].lstrip("#")
        url = f"https://www.snapchat.com/tag/{tag}"
        page = self.browser.open(url, wait_for="#__NEXT_DATA__", settle_s=1.5)
        try:
            raw = self.browser.evaluate(
                page, "() => { const e = document.getElementById('__NEXT_DATA__'); return e ? e.textContent : null }")
        finally:
            page.close()
        if not raw:
            raise LayoutChanged("__NEXT_DATA__ missing on Snapchat tag page")
        data = json.loads(raw)
        page_route = data.get("page") or ""
        props = data.get("props", {}).get("pageProps", {})
        if page_route == "/404":
            # Snapchat has no public Spotlight page for this hashtag right now: empty result.
            yield {"checkpoint": dict(ctx.checkpoint, last_count=0, last_404=True)}
            return
        if page_route in ("/_error", "/500") or (page_route == "/tag/[tagID]" and not props):
            # Seen intermittently: an error/empty render that is fine on the next attempt.
            raise TransientError(f"Snapchat served an error/empty page ({page_route or 'no route'})")
        if page_route != "/tag/[tagID]" or ("locale" not in props and "spotlights" not in props):
            raise LayoutChanged(f"unexpected page data (route {page_route!r}, keys {sorted(props)[:8]})")
        if "spotlights" not in props:
            # A hashtag with no Spotlight videos: Snapchat omits the key. Empty result, not an error.
            yield {"checkpoint": dict(ctx.checkpoint, last_count=0)}
            return
        related = props.get("relatedTopics")
        for s in props["spotlights"]:
            post = self._parse(s, url, job, related)
            if post:
                yield post
        yield {"checkpoint": dict(ctx.checkpoint, last_count=len(props["spotlights"]))}

    def _parse(self, s, url, job, related):
        card = (s.get("card") or {}).get("singleSnapStoryCard")
        if not card or not card.get("snaps"):
            return None
        snap = card["snaps"][0]
        mi = snap.get("mediaInfo") or {}
        ci = snap.get("creatorInfo") or {}
        es = card.get("engagementStats") or {}
        meta = card.get("singleSnapStoryMetadata") or {}
        sid = snap.get("externalId") or snap.get("rawSnapId") or s.get("storyId")
        user = ci.get("userName")
        post_url = (f"https://www.snapchat.com/@{user}/spotlight/{sid}" if user
                    else f"https://www.snapchat.com/spotlight/{sid}")
        hctx = ((snap.get("pivotInfo") or {}).get("contextHint") or {}).get("contextClientInfo") or {}
        tags = [h.get("title", "").lstrip("#") for h in hctx.get("hashtags", []) if h.get("title")]
        langs = [l.get("languageCode") for sig in meta.get("cuSignals", [])
                 for l in ((sig.get("signal") or {}).get("detectedLanguage") or {}).get("languageScores", [])]
        dims = mi.get("boltWatermarkedVideoDimensions") or {}
        media = []
        # The watermarked "sharing" version is a plain MP4 served for public sharing: downloaded.
        if mi.get("boltWatermarkedVideoUrl"):
            media.append(Media(kind="video", source_url=mi["boltWatermarkedVideoUrl"], duration_s=mi.get("duration"),
                               width=dims.get("width"), height=dims.get("height"), file_format="mp4",
                               extra={"variant": "watermarked_share"}))
        # The original mediaUrl is encrypted (keys are in the page). Decrypting it would defeat a
        # content protection, so it is recorded as a URL only and never downloaded.
        if mi.get("mediaUrl"):
            media.append(Media(kind="video", source_url=mi["mediaUrl"], duration_s=mi.get("duration"),
                               extra={"variant": "original_encrypted", "no_download": True}))
        thumb = (card.get("storyThumbnail") or {}).get("thumbnailUrl")
        if thumb:
            media.append(Media(kind="thumbnail", source_url=thumb))
        followers = _int(ci.get("followerCount"))
        return Post(
            platform="snapchat", post_id=sid, post_url=post_url, post_type="spotlight",
            title=meta.get("llmTitle"), text=(snap.get("snapDescription") or {}).get("text"),
            language=langs[0] if langs else None, hashtags=tags,
            published_at=from_ms(snap.get("creationTimestampMs")), published_at_precision="exact",
            author=Author(platform="snapchat", username=user, display_name=ci.get("displayName"),
                          account_id=ci.get("userId"),
                          profile_url=f"https://www.snapchat.com/@{user}" if user else None,
                          follower_count=followers if followers else None),  # 0 = hidden on this page
            views=_int(es.get("viewCount")), shares=_int(es.get("shareCount")),
            comments=_int(es.get("liveCommentCount")),
            media=media, source=self.source(url, job),
            extracted={
                "story_id": s.get("storyId"), "duration_s": mi.get("duration"),
                "watermarked_video_url": mi.get("boltWatermarkedVideoUrl"),
                "watermarked_video_dimensions": dims or None,
                "source_creation_at": (from_ms(snap.get("sourceCreationTimestamp")) or None),
                "boost_count": _int(es.get("boostCount")), "recommend_count": _int(es.get("recommendCount")),
                "subscribe_count": _int(es.get("subCount")),
                "platform_description": meta.get("llmDescription"),
                "platform_keywords": meta.get("textMetadataKeywords"),
                "related_topics": related,
                "note": "platform_description/title are generated by Snapchat, not the creator",
            },
            raw=s,
        )
