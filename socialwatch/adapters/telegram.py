"""Telegram public channels via the t.me/s/<channel> web preview.

Reuses the existing (working) snscrape module for: the HTTP session with retries,
post URL/date/text/outlink parsing and channel info. Adds what snscrape does not
parse: views, photos, videos, forwarded-from, edit marker, author signature.

This is server-rendered public HTML, so plain HTTP is used (no browser needed).
Telegram has no global public search on the web: jobs are per channel, and posts
are assigned to topics by matching their text. History: '?before=<id>' pages are
followed backwards on every run until the channel's first post is reached.
"""
import logging
import re
import urllib.parse

import bs4
import snscrape.base
import snscrape.modules.telegram as sntg

from ..errors import AccessBlocked, LayoutChanged, TransientError
from ..models import Author, Media, Post, parse_count
from .base import Adapter

log = logging.getLogger(__name__)
_BG_URL = re.compile(r"background-image:url\('([^']+)'\)")


class _Scraper(sntg.TelegramChannelScraper):
    """snscrape's channel scraper, exposing page-by-page access."""

    def fetch(self, url):
        try:
            r = self._get(url, headers=self._headers)
        except snscrape.base.ScraperException as e:
            raise TransientError(str(e)) from e
        if r.status_code in (403, 429):
            raise AccessBlocked(f"HTTP {r.status_code}")
        if r.status_code >= 500:
            raise TransientError(f"HTTP {r.status_code}")
        if r.status_code != 200:
            raise TransientError(f"HTTP {r.status_code}")
        return r, bs4.BeautifulSoup(r.text, "lxml")


def _duration(text):
    """'1:02:03' / '0:26' -> seconds."""
    try:
        secs = 0
        for part in text.strip().split(":"):
            secs = secs * 60 + int(part)
        return float(secs)
    except (ValueError, AttributeError):
        return None


def _msg_id(post_div):
    return int(post_div["data-post"].rsplit("/", 1)[1])


class TelegramAdapter(Adapter):
    platform = "telegram"
    collection_method = "http_html (t.me/s web preview, snscrape session)"

    def collect(self, job, ctx):
        channel = job["query"].lstrip("@")
        sc = _Scraper(channel, retries=int(self.cfg.get("collection", "max_retries", default=3)))
        cp = dict(ctx.checkpoint)

        author = self._channel_author(sc, channel)

        # 1) New posts: from the newest page backwards until we reach what we already have.
        newest_seen = int(cp.get("newest_id", 0))
        url = f"https://t.me/s/{channel}"
        top_id = None
        while url:
            r, soup = sc.fetch(url)
            if "/s/" not in r.url:
                raise AccessBlocked(f"channel {channel} has no public web preview")
            divs = soup.find_all("div", attrs={"class": "tgme_widget_message", "data-post": True})
            if not divs:
                if soup.find("div", class_="tgme_channel_info"):
                    break   # channel exists, no posts
                raise LayoutChanged("no tgme_widget_message elements on channel page")
            posts = list(self._parse(sc, soup, r.url, divs, author, job))
            top_id = max(top_id or 0, max(_msg_id(d) for d in divs))
            yield from posts
            oldest = min(_msg_id(d) for d in divs)
            if "backfill_before" not in cp:
                cp["backfill_before"] = oldest
            if oldest <= newest_seen:
                break
            more = soup.find("a", attrs={"class": "tme_messages_more", "data-before": True})
            url = urllib.parse.urljoin(r.url, more["href"]) if more else None
            if newest_seen == 0:
                break      # first run: one page of new posts; history continues via backfill below
        if top_id:
            cp["newest_id"] = max(newest_seen, top_id)
        yield {"checkpoint": cp}

        # 2) History: continue backwards from the oldest post reached so far.
        for _ in range(ctx.backfill_pages):
            if cp.get("backfill_done"):
                break
            r, soup = sc.fetch(f"https://t.me/s/{channel}?before={cp['backfill_before']}")
            divs = soup.find_all("div", attrs={"class": "tgme_widget_message", "data-post": True})
            if not divs:
                cp["backfill_done"] = True
                yield {"checkpoint": cp}
                break
            yield from self._parse(sc, soup, r.url, divs, author, job)
            oldest = min(_msg_id(d) for d in divs)
            if oldest >= cp["backfill_before"] or oldest <= 1:
                cp["backfill_done"] = True
            cp["backfill_before"] = oldest
            yield {"checkpoint": cp}

    def _channel_author(self, sc, channel):
        try:
            ent = sc.entity       # snscrape Channel (title, verified, description, members)
        except Exception as e:  # channel info is optional; posts are still collected
            log.info("telegram channel info unavailable for %s: %s", channel, e)
            ent = None
        if not ent:
            return Author(platform="telegram", username=channel, profile_url=f"https://t.me/{channel}")
        return Author(platform="telegram", username=ent.username, display_name=ent.title,
                      profile_url=f"https://t.me/{ent.username}", verified=ent.verified,
                      follower_count=ent.members, description=ent.description,
                      raw={"photo": ent.photo, "photos": ent.photos and int(ent.photos),
                           "videos": ent.videos and int(ent.videos), "links": ent.links and int(ent.links),
                           "files": ent.files and int(ent.files)})

    def _parse(self, sc, soup, page_url, divs, author, job):
        # snscrape yields items for the same divs in reversed order; zip them back up.
        items = list(sc._soup_to_items(soup, page_url))
        for div, item in zip(reversed(divs), items):
            pid = div["data-post"]                     # channel/123
            views = div.find("span", class_="tgme_widget_message_views")
            fwd = div.find(class_="tgme_widget_message_forwarded_from_name")
            sig = div.find("span", class_="tgme_widget_message_from_author")
            meta = div.find("span", class_="tgme_widget_message_meta")
            media = []
            for a in div.find_all("a", class_="tgme_widget_message_photo_wrap"):
                m = _BG_URL.search(a.get("style", ""))
                if m:
                    media.append(Media(kind="image", source_url=m.group(1)))
            for v in div.find_all("video"):
                if v.get("src"):
                    dur = div.find("time", class_="message_video_duration")
                    media.append(Media(kind="video", source_url=v["src"], duration_s=_duration(dur.text) if dur else None,
                                       extra={"duration_text": dur.text if dur else None}))
            for th in div.find_all("i", class_="tgme_widget_message_video_thumb"):
                m = _BG_URL.search(th.get("style", ""))
                if m:
                    media.append(Media(kind="thumbnail", source_url=m.group(1)))
            media = list({m.source_url: m for m in media}.values())   # same file can appear twice
            has_video_link = bool(div.find("a", class_="tgme_widget_message_video_player"))
            ptype = "video" if has_video_link else ("image" if media else "text")
            yield Post(
                platform="telegram", post_id=pid, post_url=f"https://t.me/{pid}", original_url=item.url,
                post_type=ptype, text=item.content, published_at=item.date, published_at_precision="exact",
                author=author, views=parse_count(views.text) if views else None,
                links=list(item.outlinks), media=media,
                source=self.source(page_url, job),
                extracted={
                    "channel": pid.split("/")[0], "message_id": int(pid.split("/")[1]),
                    "forwarded_from": fwd.get_text(strip=True) if fwd else None,
                    "forwarded_from_url": fwd.get("href") if fwd and fwd.name == "a" else None,
                    "author_signature": sig.get_text(strip=True) if sig else None,
                    "edited": bool(meta and "edited" in meta.get_text()),
                    "video_not_inline": has_video_link and not any(m.kind == "video" for m in media),
                    "link_preview": item.linkPreview and vars(item.linkPreview),
                },
                raw={"html": str(div)[:20000]},
            )
