"""Date-wise / month-wise file layout and atomic writes.

data/<YEAR>/<MM-Month>/<Platform>/<Category>/<Subcategory>/{posts,media,metadata}/

* The date is the post's publication date when the site exposes it, otherwise the
  date it was first collected (recorded in the file as date_basis).
* Months are named "12-December" so folders sort in calendar order.
* A post in several categories gets its JSON in each category folder; its media
  is stored once, in the primary category folder, and referenced from the others.
* Files are written to a temp file and atomically renamed, so a crash never leaves
  a half-written file. Nothing here ever deletes data.
"""
import datetime as dt
import json
import os
import re
import tempfile
import time
from pathlib import Path

PLATFORM_NAMES = {"youtube": "YouTube", "telegram": "Telegram", "snapchat": "Snapchat", "mastodon": "Mastodon",
                  "instagram": "Instagram", "facebook": "Facebook", "x": "X", "reddit": "Reddit", "tiktok": "TikTok"}
UNCATEGORIZED = ("_Uncategorized", "_General")


def safe(name, maxlen=120):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name)).strip(" .")
    return (name or "_")[:maxlen]


def post_date(post, collected_at=None):
    if post.published_at:
        return post.published_at.astimezone(dt.timezone.utc), "published"
    return (collected_at or dt.datetime.now(dt.timezone.utc)), "collected"


def category_dir(data_dir, platform, when, category, subcategory):
    return (Path(data_dir) / f"{when:%Y}" / f"{when:%m-%B}" / PLATFORM_NAMES.get(platform, platform.title())
            / safe(category) / safe(subcategory))


def primary_dir(data_dir, post, topics):
    when, _ = post_date(post)
    cat, sub = (topics[0]["category"], topics[0]["subcategory"]) if topics else UNCATEGORIZED
    return str(category_dir(data_dir, post.platform, when, cat, sub).relative_to(data_dir))


def atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # On Windows, a brief external lock (AV scan, indexer) can make os.replace raise
        # PermissionError (WinError 5) even though nothing is actually wrong with the write —
        # retry a few times before giving up, rather than losing the already-written content.
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj):
    atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=1, default=str).encode("utf-8"))


def row_date(row):
    if row.get("published_at"):
        return row["published_at"].astimezone(dt.timezone.utc), "published"
    return row["first_collected_at"].astimezone(dt.timezone.utc), "collected"


def write_post_files(data_dir, row):
    """Write one post (its merged database record, exports.query_post) into every category
    folder it belongs to, as that platform's own JSON structure (platform_json). Built from
    the database rather than the page just scraped, so an engagement-only refresh can never
    blank fields stored earlier. Returns the primary dir (relative to data_dir)."""
    from .platform_json import shape
    when, basis = row_date(row)
    cats = [tuple(c.split("/", 1)) for c in sorted(row.get("categories") or [])] or [UNCATEGORIZED]
    doc = shape(row)
    doc["date_basis"] = basis   # which date chose the folder: published, or collected when the site shows none
    fname = safe(row["post_id"].replace("/", "_").replace(":", "_")) + ".json"
    meta = {"post_id": row["post_id"], "platform": row["platform"], "source": row.get("source"),
            "raw_page_data": row.get("raw"), "analysis": row.get("analysis")}
    primary = None
    for cat, sub in cats:
        d = category_dir(data_dir, row["platform"], when, cat, sub)
        primary = primary or d
        atomic_write_json(d / "posts" / fname, doc)
        atomic_write_json(d / "metadata" / fname, meta)
    return str(primary.relative_to(data_dir))
