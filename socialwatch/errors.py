"""Error classes decide what the worker does next.

TransientError  -> retry with exponential backoff (timeouts, 5xx, browser crash).
AccessBlocked   -> stop this job, record it, re-check only after a long cooldown.
                   Never retried quickly and never worked around (no proxies,
                   no CAPTCHA solving, no fingerprint tricks, no logging in).
LayoutChanged   -> the page loaded but the expected structure is gone; record and
                   re-check hourly, since retrying immediately will not help.
"""


class CollectorError(Exception):
    event = "error"


class TransientError(CollectorError):
    event = "transient"


class AccessBlocked(CollectorError):
    event = "blocked"


class LayoutChanged(CollectorError):
    event = "layout_changed"
