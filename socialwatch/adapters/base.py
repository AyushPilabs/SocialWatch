import datetime as dt
import re


class Adapter:
    """An adapter turns one job (platform + query) into Posts.

    collect(job, ctx) is a generator that yields either:
      * a models.Post  -> saved immediately by the worker, or
      * {"checkpoint": {...}} -> persisted immediately, so a crash resumes here.

    ctx.checkpoint is the job's last saved checkpoint (dict), ctx.is_known(ids)
    returns the subset of post ids already stored, and ctx.backfill_pages is how
    many older pages to fetch per run where the site supports history.
    """
    platform = None
    collection_method = "browser"

    def __init__(self, cfg, browser):
        self.cfg = cfg
        self.browser = browser

    def collect(self, job, ctx):
        raise NotImplementedError

    def source(self, url, job, **extra):
        return {
            "platform": self.platform,
            "website": re.sub(r"^https?://([^/]+).*$", r"\1", url or ""),
            "source_url": url,
            "search_query": job["query"] if job else None,
            "query_type": job["query_type"] if job else None,
            "search_keyword": job["query"] if job and job["query_type"] == "keyword" else None,
            "search_hashtag": job["query"] if job and job["query_type"] == "hashtag" else None,
            "collection_method": self.collection_method,
            "browser": self.browser.name if self.browser and self.collection_method == "browser" else None,
            "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            **extra,
        }


_REL = re.compile(r"(\d+)\s*(second|sec|minute|min|hour|hr|day|week|month|year|mo|yr|[smhdwy])s?\b", re.I)
_UNIT_S = {"mo": 2629800, "yr": 31557600,"second": 1, "sec": 1, "s": 1, "minute": 60, "min": 60, "m": 60, "hour": 3600, "hr": 3600,
           "h": 3600, "day": 86400, "d": 86400, "week": 604800, "w": 604800, "month": 2629800,
           "year": 31557600, "y": 31557600}


def relative_to_datetime(text, now=None):
    """'2 days ago' / '2d ago' -> approximate UTC datetime (caller must mark it relative_estimate)."""
    if not text:
        return None
    m = _REL.search(text)
    if not m:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    return now - dt.timedelta(seconds=int(m.group(1)) * _UNIT_S[m.group(2).lower()])


def from_ms(ms):
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
