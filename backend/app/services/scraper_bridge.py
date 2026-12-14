"""Bridges the FastAPI backend to the existing, UNMODIFIED socialwatch package.

Nothing here talks to a platform or opens a browser: it only reads/writes the same
PostgreSQL database the socialwatch workers already use, and reuses socialwatch's own
query/stat/export functions wherever possible, so the API can never disagree with the CLI
or the original dashboard about what a filter means.

"Starting a job" from the API means exactly what `socialwatch add-topic` means: a topic
(and its jobs) is created or extended, and socialwatch's own always-running background
workers pick it up on their normal schedule (see Worker.run_forever in socialwatch/worker.py).
There is no bounded, one-shot "job" in socialwatch's architecture -- the `api_jobs` table
only *tracks* that an API request happened; it never collects anything itself. An optional
immediate pass (`socialwatch run-once`) can be kicked off as a background subprocess so the
UI shows data sooner, without blocking the HTTP response and without replacing the
continuous collection the normal workers keep doing afterward.
"""
import datetime as dt
import logging
import subprocess
import sys
import uuid
from pathlib import Path

from socialwatch import dashboard as sw_dashboard
from socialwatch.db import J
from socialwatch.exports import DATE_EXPR, build_where

log = logging.getLogger("backend.scraper_bridge")
UTC = dt.timezone.utc

RECORD_SORTS = {
    "collected": "p.first_collected_at DESC",
    "published": f"{DATE_EXPR} DESC NULLS LAST",
    "views": "p.views DESC NULLS LAST",
    "likes": "p.likes DESC NULLS LAST",
}

# Same per-post shape socialwatch/dashboard.py's posts() builds for its "Posts & media" tab,
# so the new Table/Media-grid views need no new SQL design -- only a nicer client.
RECORDS_SQL = """
SELECT p.id, p.platform, p.post_id, p.post_url, p.post_type, p.title, left(p.text, 2000) AS text,
       p.language, p.hashtags, p.published_at, p.published_at_precision, p.first_collected_at,
       p.views, p.likes, p.comments, p.shares, p.reposts,
       a.username AS author_username, a.display_name AS author_display_name,
       a.profile_url AS author_profile_url, a.verified AS author_verified,
       (SELECT coalesce(json_agg(DISTINCT jsonb_build_object('category', t.category, 'subcategory', t.subcategory)), '[]')
          FROM post_topics pt JOIN topics t ON t.id = pt.topic_id WHERE pt.post_id = p.id) AS categories,
       (SELECT coalesce(json_agg(json_build_object('id', m.id, 'kind', m.kind, 'status', m.status,
                'mime', m.mime_type, 'width', m.width, 'height', m.height, 'duration_s', m.duration_s)
                ORDER BY m.id), '[]')
          FROM media m WHERE m.post_id = p.id) AS media
FROM posts p LEFT JOIN authors a ON a.id = p.author_id
"""


def _parse_date(s):
    if not s:
        return None
    return dt.datetime.combine(dt.date.fromisoformat(s), dt.time(), UTC)


def _iso(v):
    return v.isoformat() if isinstance(v, (dt.datetime, dt.date)) else v


def clean_filters(*, platform=None, category=None, subcategory=None, keyword=None, hashtag=None,
                  start=None, end=None):
    """The one place every endpoint turns query-string filters into exactly what
    socialwatch.exports.build_where / socialwatch.dashboard.stats expect, so the new API,
    the CLI export, and the original dashboard can never disagree on what a filter matches.
    An end date is treated as inclusive (the UI picks a calendar day, build_where wants an
    exclusive upper bound) -- the same convention socialwatch/dashboard.py uses.
    """
    s = _parse_date(start)
    e = _parse_date(end)
    if e:
        e = e + dt.timedelta(days=1)
    return {"platform": platform or None, "category": category or None, "subcategory": subcategory or None,
            "keyword": keyword or None, "hashtag": hashtag or None, "start": s, "end": e}


# ---------------------------------------------------------------- records (Table / Media grid)

def records_query(db, *, page=1, limit=25, sort="collected", **filters):
    where_sql, params = build_where(**filters)
    total = db.one(f"SELECT count(*) AS n FROM posts p {where_sql}", params)["n"]
    order = RECORD_SORTS.get(sort, RECORD_SORTS["collected"])
    rows = db.q(RECORDS_SQL + where_sql + f" ORDER BY {order}, p.id DESC LIMIT %s OFFSET %s",
               params + [limit, (page - 1) * limit])
    for r in rows:
        for m in r["media"]:
            # only a verified, downloaded file is ever served -- see utils.ranged_response
            # and socialwatch.dashboard.media_file's containment check.
            m["media_url"] = f"/api/media/{m['id']}" if m["status"] == "downloaded" else None
    return rows, total


# ---------------------------------------------------------------- stats / media (pure reuse)

def get_stats(db, cfg, filters):
    return sw_dashboard.stats(db, cfg, filters)


def get_media_file(db, cfg, media_id):
    return sw_dashboard.media_file(db, cfg, media_id)


# ---------------------------------------------------------------- jobs

def start_job(db, cfg, req):
    topic_id = db.upsert_topic(req.category, req.subcategory, req.keywords, req.hashtags,
                               req.telegram_channels, req.instagram_accounts, req.facebook_pages)
    before = {r["id"] for r in db.q("SELECT id FROM jobs WHERE topic_id=%s", (topic_id,))}
    db.sync_jobs(cfg)   # idempotent: creates only the jobs this topic is missing
    after = db.q("SELECT id, platform, query_type, query FROM jobs WHERE topic_id=%s", (topic_id,))
    new_rows = [r for r in after if r["id"] not in before]
    targets = new_rows or after   # topic already existed: still offer to re-run its jobs now
    job_id = str(uuid.uuid4())
    params = {"keywords": req.keywords, "hashtags": req.hashtags,
              "telegram_channels": req.telegram_channels,
              "instagram_accounts": req.instagram_accounts, "facebook_pages": req.facebook_pages}
    db.q("""INSERT INTO api_jobs (id, topic_id, category, subcategory, params, status)
            VALUES (%s,%s,%s,%s,%s,'collecting')""",
         (job_id, topic_id, req.category, req.subcategory, J(params)))
    return {"job_id": job_id, "topic_id": topic_id, "jobs_created": len(new_rows),
            "immediate_targets": [(r["platform"], r["query"]) for r in targets]}


def trigger_immediate(cfg, targets):
    """Runs `socialwatch run-once <platform> --query <query>` once per new (platform, query),
    as a background subprocess, so the dashboard shows data without waiting for the next
    scheduled run. This never replaces continuous collection: the normal workers keep
    picking these same jobs up forever afterward, on their configured interval."""
    venv_python = Path(cfg.root) / ".venv" / "Scripts" / "python.exe"
    python = str(venv_python) if venv_python.exists() else sys.executable
    for platform, query in targets:
        try:
            subprocess.Popen([python, "-X", "utf8", "-m", "socialwatch", "run-once", platform, "--query", query],
                             cwd=str(cfg.root), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            log.warning("immediate trigger failed for %s/%s: %s", platform, query, e)


def list_jobs(db, limit=50):
    rows = db.q("""SELECT aj.id AS job_id, aj.topic_id, aj.category, aj.subcategory, aj.created_at, aj.status,
                          (SELECT count(DISTINCT post_id) FROM post_topics WHERE topic_id = aj.topic_id) AS posts_collected
                   FROM api_jobs aj ORDER BY aj.created_at DESC LIMIT %s""", (limit,))
    return [dict(r, created_at=_iso(r["created_at"])) for r in rows]


# ---------------------------------------------------------------- media vault (grid UI)
#
# "Vault scope" = posts that have at least one media row (image/video/thumbnail) -- this
# screen is a media browser, not a general post browser (socialwatch/exports.py and
# /api/records already cover every post, media or not). A post's grid "kind" is decided by
# whether it has a `media` row of kind='video' at all, regardless of download status: some
# platforms (YouTube, Snapchat's original) never download the video itself (see
# docs/conclusion.md Section 5.5), but still show a thumbnail with a play-icon overlay, same
# as the reference UI expects for "Reels".

HAS_MEDIA_SQL = "EXISTS (SELECT 1 FROM media m WHERE m.post_id = p.id)"
MEDIA_TYPE_FILTER = {
    "video": "EXISTS (SELECT 1 FROM media m WHERE m.post_id = p.id AND m.kind = 'video')",
    "image": ("EXISTS (SELECT 1 FROM media m WHERE m.post_id = p.id AND m.kind IN ('image','thumbnail')) "
             "AND NOT EXISTS (SELECT 1 FROM media m2 WHERE m2.post_id = p.id AND m2.kind = 'video')"),
}

POSTS_SQL = """
SELECT p.id, p.platform, p.post_id, p.post_url, p.post_type, p.title, left(p.text, 4000) AS text,
       p.published_at, p.published_at_precision, p.first_collected_at, p.views, p.likes, p.comments, p.shares,
       a.username AS author_username, a.display_name AS author_display_name, a.profile_url AS author_profile_url,
       (SELECT coalesce(json_agg(DISTINCT jsonb_build_object('category', t.category, 'subcategory', t.subcategory)), '[]')
          FROM post_topics pt JOIN topics t ON t.id = pt.topic_id WHERE pt.post_id = p.id) AS categories,
       (SELECT coalesce(json_agg(json_build_object('id', m.id, 'kind', m.kind, 'status', m.status,
                'mime', m.mime_type, 'width', m.width, 'height', m.height, 'duration_s', m.duration_s,
                'local_path', CASE WHEN m.status = 'downloaded' THEN m.local_path END)
                ORDER BY m.id), '[]')
          FROM media m WHERE m.post_id = p.id) AS media
FROM posts p LEFT JOIN authors a ON a.id = p.author_id
"""


def _vault_where(*, category=None, platform=None, media_type=None, search=None):
    """WHERE clause over `posts p LEFT JOIN authors a`, scoped to the media vault.
    Kept separate from socialwatch.exports.build_where: the reference UI's "search" spans
    post id / author handle / caption at once, and filters by top-level category (not
    subcategory) -- a deliberately different, narrower contract than the general exports filter.
    """
    where, params = [HAS_MEDIA_SQL], []
    if platform:
        where.append("p.platform = %s")
        params.append(platform)
    if category:
        where.append("EXISTS (SELECT 1 FROM post_topics pt JOIN topics t ON t.id = pt.topic_id "
                     "WHERE pt.post_id = p.id AND t.category = %s)")
        params.append(category)
    if media_type in MEDIA_TYPE_FILTER:
        where.append(MEDIA_TYPE_FILTER[media_type])
    if search:
        where.append("(p.post_id ILIKE %s OR a.username ILIKE %s OR a.display_name ILIKE %s "
                     "OR p.title ILIKE %s OR p.text ILIKE %s)")
        s = f"%{search}%"
        params += [s, s, s, s, s]
    return " WHERE " + " AND ".join(where), params


def _shape_vault_post(r):
    media = r["media"] or []
    video = next((m for m in media if m["kind"] == "video" and m["status"] == "downloaded"), None)
    any_video = next((m for m in media if m["kind"] == "video"), None)
    image = next((m for m in media if m["kind"] == "image" and m["status"] == "downloaded"), None)
    thumb = next((m for m in media if m["kind"] == "thumbnail" and m["status"] == "downloaded"), None)
    kind = "video" if any_video else ("image" if (image or thumb) else "text")
    preview = image or thumb
    primary = video or image or thumb
    return {
        "id": r["id"], "platform": r["platform"], "post_id": r["post_id"], "post_url": r["post_url"],
        "post_type": r["post_type"], "title": r["title"], "text": r["text"],
        "published_at": _iso(r["published_at"]), "published_at_precision": r["published_at_precision"],
        "first_collected_at": _iso(r["first_collected_at"]),
        "views": r["views"], "likes": r["likes"], "comments": r["comments"], "shares": r["shares"],
        "author": {"username": r["author_username"], "display_name": r["author_display_name"],
                   "profile_url": r["author_profile_url"]},
        "categories": r["categories"] or [],
        "media_kind": kind,
        "preview_url": f"/api/media/{preview['id']}" if preview else None,
        "video_url": f"/api/media/{video['id']}" if video else None,
        "has_undownloaded_video": bool(any_video and not video),
        "local_path": primary.get("local_path") if primary else None,
    }


def get_categories(db, *, platform=None, media_type=None, search=None):
    """Every category defined in topics (config.toml's fixed set), each with its post count
    under the current platform/media_type/search filters -- 0, not omitted, if none match,
    so the dropdown's option list never jumps around as other filters change."""
    all_cats = [r["category"] for r in db.q("SELECT DISTINCT category FROM topics ORDER BY 1")]
    where_sql, params = _vault_where(platform=platform, media_type=media_type, search=search)
    counted = db.q(f"""SELECT t.category AS category, count(DISTINCT p.id) AS n
                       FROM posts p JOIN post_topics pt ON pt.post_id = p.id JOIN topics t ON t.id = pt.topic_id
                       LEFT JOIN authors a ON a.id = p.author_id
                       {where_sql}
                       GROUP BY 1""", params)
    counts = {r["category"]: r["n"] for r in counted}
    return [{"category": c, "count": counts.get(c, 0)} for c in all_cats]


def get_posts(db, *, category=None, platform=None, media_type=None, search=None, page=1, limit=24):
    where_sql, params = _vault_where(category=category, platform=platform, media_type=media_type, search=search)
    total = db.one(f"SELECT count(*) AS n FROM posts p LEFT JOIN authors a ON a.id = p.author_id {where_sql}",
                   params)["n"]
    rows = db.q(POSTS_SQL + where_sql + " ORDER BY p.first_collected_at DESC LIMIT %s OFFSET %s",
               params + [limit, (page - 1) * limit])
    return [_shape_vault_post(r) for r in rows], total


def vault_media_counts(db, *, category=None, platform=None, search=None):
    """Video/image/total counts for the hero stat cards -- deliberately NOT scoped by
    media_type (so the split is always visible in full, whatever the current Media Type
    filter is), but scoped by category/platform/search like everything else on screen."""
    where_sql, params = _vault_where(category=category, platform=platform, search=search)
    return db.one(f"""SELECT
            count(*) FILTER (WHERE EXISTS (SELECT 1 FROM media m WHERE m.post_id = p.id AND m.kind = 'video')) AS videos,
            count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM media m WHERE m.post_id = p.id AND m.kind = 'video')
                              AND EXISTS (SELECT 1 FROM media m2 WHERE m2.post_id = p.id AND m2.kind IN ('image','thumbnail'))) AS images,
            count(*) AS total
         FROM posts p LEFT JOIN authors a ON a.id = p.author_id {where_sql}""", params)


def storage_info(cfg):
    """Read-only summary for the "Storage Info" panel. There is no SQLite file or a
    user-editable path in this project -- socialwatch's own config.toml decides data_dir/dsn,
    and changing them here would do nothing to the already-running collector processes, so
    this is reporting, not configuration."""
    from urllib.parse import urlsplit

    u = urlsplit(cfg.dsn)
    return {
        "database": {"engine": "PostgreSQL", "host": u.hostname, "port": u.port,
                     "name": (u.path or "").lstrip("/")},
        "data_dir": str(cfg.path("data_dir")),
        "exports_dir": str(cfg.path("exports_dir")),
        "state_dir": str(cfg.path("state_dir")),
    }


def get_job(db, job_id):
    row = db.one("SELECT * FROM api_jobs WHERE id=%s", (job_id,))
    if not row:
        return None
    platform_jobs = db.q("""SELECT platform, query_type, query, status, next_run_at, last_run_at,
                                   last_success_at, consecutive_failures, last_error
                            FROM jobs WHERE topic_id=%s ORDER BY platform""", (row["topic_id"],))
    posts_collected = db.one("SELECT count(DISTINCT post_id) AS n FROM post_topics WHERE topic_id=%s",
                             (row["topic_id"],))["n"]
    job_ids = [j["id"] for j in db.q("SELECT id FROM jobs WHERE topic_id=%s", (row["topic_id"],))]
    logs = db.q("""SELECT at, platform, level, event, message FROM collection_log
                   WHERE job_id = ANY(%s) ORDER BY at DESC LIMIT 20""", (job_ids,)) if job_ids else []
    return {
        "job_id": row["id"], "topic_id": row["topic_id"], "category": row["category"],
        "subcategory": row["subcategory"], "created_at": _iso(row["created_at"]), "status": row["status"],
        "posts_collected": posts_collected,
        "platform_jobs": [dict(p, next_run_at=_iso(p["next_run_at"]), last_run_at=_iso(p["last_run_at"]),
                               last_success_at=_iso(p["last_success_at"])) for p in platform_jobs],
        "recent_logs": [dict(l, at=_iso(l["at"])) for l in logs],
    }
