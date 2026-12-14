"""Bulk-imports keyword/hashtag rows from CSV files (e.g. KEYWORD.csv, words.csv) as
queued topics, then releases a small batch of them per day into active collection.

Why queued + drip-released rather than created live: each CSV row becomes its own
topic, and with ~4,000 rows per file a straight import would create thousands of
Instagram search jobs at once -- tens of times the request volume the single
Instagram session is tuned for (see config.toml [platforms.instagram] and
docs/conclusion.md). Importing is instant and idempotent (safe to re-run any time
new rows are added -- see scan_and_queue); only release_due_batch's drip feed is
rate-limited, by [csv_import].batch_per_day in config.toml.

Every imported topic is scoped to platforms_allowed=['instagram'] (see
schema.sql/db.sync_jobs), so this can never spill into YouTube/Snapchat/Mastodon/
Facebook job creation even though they also read the same keywords/hashtags fields.
"""
import csv
import datetime as dt
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)


def _slug(s):
    s = re.sub(r"[^\w]+", "_", (s or "").strip())
    return s.strip("_") or "Uncategorized"


def _rows(path, category_col, keyword_col, hashtag_cols):
    with open(path, newline="", encoding="utf-8-sig") as f:
        for i, row in enumerate(csv.DictReader(f), start=1):
            category = (row.get(category_col) or "").strip()
            keyword = (row.get(keyword_col) or "").strip()
            if not category or not keyword:
                continue
            hashtags = [h.strip() for h in (row.get(c, "") for c in hashtag_cols) if h and h.strip()]
            yield i, category, keyword, hashtags


def _priority_sources(cfg):
    """File priority for release order, highest first: the order files are listed in
    [[csv_import.files]] in config.toml. To release words.csv before KEYWORD.csv, list
    words.csv first there."""
    return [Path(f["path"]).name for f in cfg.get("csv_import", "files", default=[])]


def scan_and_queue(cfg, db):
    """Re-read every file in [[csv_import.files]] and upsert each row as a queued
    topic, tagged with its source file and original row number (so release order can
    follow file priority + row order, not insertion order). Safe to call repeatedly
    (e.g. every supervisor export_loop tick) -- rows already imported are no-ops; new
    rows appended to a CSV are picked up on the next call without anything else changing."""
    files = cfg.get("csv_import", "files", default=[])
    total = 0
    for f in files:
        path = cfg.root / f["path"]
        if not path.exists():
            log.warning("csv_import: %s not found, skipping", path)
            continue
        n = 0
        for row_n, category, keyword, hashtags in _rows(path, f["category_column"], f["keyword_column"],
                                                         f.get("hashtag_columns", [])):
            db.upsert_topic_queued(_slug(category), _slug(keyword), [keyword], hashtags,
                                   platforms_allowed=["instagram"], csv_source=path.name, csv_row=row_n)
            n += 1
        log.info("csv_import: scanned %s (%d rows)", path.name, n)
        total += n
    return total


def release_due_batch(cfg, db, force=False):
    """Once per day at most, release the next batch of still-queued topics into
    active collection (jobs_released_at set, then sync_jobs() materializes their
    Instagram jobs), highest-priority file and earliest row first. Returns how many
    were released (0 if not due yet or nothing left to release). force=True bypasses
    the once-a-day cap (manual testing only -- the supervisor never passes it)."""
    if not cfg.get("csv_import", "enabled", default=False):
        return 0
    last = db.one("SELECT max(jobs_released_at) AS t FROM topics WHERE csv_source IS NOT NULL")["t"]
    if not force and last and (dt.datetime.now(dt.timezone.utc) - last) < dt.timedelta(days=1):
        return 0
    batch_size = int(cfg.get("csv_import", "batch_per_day", default=20))
    released = db.release_queued_topics(batch_size, priority_sources=_priority_sources(cfg))
    if released:
        db.sync_jobs(cfg)
        remaining = db.one("SELECT count(*) n FROM topics WHERE jobs_released_at IS NULL")["n"]
        for t in released:
            log.info("csv_import: released %s/%s (from %s) for active collection (%d still queued)",
                     t["category"], t["subcategory"], t["csv_source"], remaining)
    return len(released)
