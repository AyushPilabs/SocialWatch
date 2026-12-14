"""Normalised records produced by every adapter.

Rule: a field the site does not expose stays None. Nothing is invented or estimated
without saying so (see Post.published_at_precision).
"""
import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

HASHTAG_RE = re.compile(r"(?<![\w&])#([\wऀ-ॿ]+)", re.UNICODE)
MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9_.]{2,40})")
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


@dataclass
class Author:
    platform: str
    username: Optional[str] = None
    display_name: Optional[str] = None
    profile_url: Optional[str] = None
    account_id: Optional[str] = None
    verified: Optional[bool] = None
    follower_count: Optional[int] = None
    description: Optional[str] = None
    raw: Optional[dict] = None

    @property
    def key(self):
        return self.account_id or self.username or self.profile_url


@dataclass
class Media:
    kind: str                     # image | video | thumbnail | audio
    source_url: str
    width: Optional[int] = None
    height: Optional[int] = None
    duration_s: Optional[float] = None
    fps: Optional[float] = None
    file_format: Optional[str] = None
    declared_size: Optional[int] = None
    extra: dict = field(default_factory=dict)


@dataclass
class Post:
    platform: str
    post_id: str
    post_url: Optional[str] = None
    original_url: Optional[str] = None
    post_type: Optional[str] = None
    title: Optional[str] = None
    text: Optional[str] = None
    language: Optional[str] = None
    hashtags: list = field(default_factory=list)
    mentions: list = field(default_factory=list)
    links: list = field(default_factory=list)
    published_at: Optional[dt.datetime] = None
    published_at_precision: Optional[str] = None   # exact | day | relative_estimate
    author: Optional[Author] = None
    likes: Optional[int] = None
    dislikes: Optional[int] = None
    views: Optional[int] = None
    plays: Optional[int] = None
    shares: Optional[int] = None
    reposts: Optional[int] = None
    comments: Optional[int] = None
    media: list = field(default_factory=list)
    source: dict = field(default_factory=dict)     # website, source_url, collection_method, browser
    extracted: dict = field(default_factory=dict)  # other normalised platform fields
    raw: Optional[dict] = None                     # original page data for this post

    def finalize(self):
        """Fill hashtags/mentions/links from text when the site gave none."""
        body = " ".join(x for x in (self.title, self.text) if x)
        if not self.hashtags:
            self.hashtags = dedupe(HASHTAG_RE.findall(body))
        self.hashtags = dedupe(h.lstrip("#") for h in self.hashtags if h)
        if not self.mentions:
            self.mentions = dedupe(MENTION_RE.findall(body))
        if not self.links:
            self.links = dedupe(URL_RE.findall(body))
        return self

    @property
    def content_hash(self):
        body = re.sub(r"\W+", " ", " ".join(x for x in (self.title, self.text) if x)).strip().lower()
        if len(body) < 20:
            return None
        return hashlib.sha1(body.encode("utf-8")).hexdigest()


def dedupe(items):
    seen, out = set(), []
    for x in items:
        k = x.lower() if isinstance(x, str) else x
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out


def parse_count(s) -> Optional[int]:
    """'27,981 views' -> 27981, '841K' -> 841000, '1.8m' -> 1800000. None if not a number."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return int(s)
    m = re.search(r"(\d[\d,. ]*)\s*([KkMmBb]|thousand|million|billion|lakh|crore)?", str(s))
    if not m:
        return None
    num = m.group(1).replace(",", "").replace(" ", "")
    try:
        val = float(num)
    except ValueError:
        return None
    mult = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9,
            "lakh": 1e5, "crore": 1e7}.get((m.group(2) or "").lower(), 1)
    return int(round(val * mult))
