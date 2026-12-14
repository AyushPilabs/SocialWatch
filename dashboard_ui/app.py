"""Read-only presentation dashboard for the socialwatch Instagram dataset.

Separate process, separate DB connections (opened with
default_transaction_read_only=on so even a mistake can't write), never imports
or touches anything that the running scraper (socialwatch.worker / .media /
.supervisor) writes to. Only reads socialwatch.config for the DSN and data_dir,
and media files already saved under data_dir, via Postgres and the filesystem.
"""
import sys
from pathlib import Path

import psycopg
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from socialwatch import config as cfgmod  # noqa: E402

PLATFORM = "instagram"  # kept as the default/fallback; endpoints now accept a `platforms` filter
cfg = cfgmod.load(None)
DATA_DIR = Path(cfg.path("data_dir"))

app = FastAPI(title="socialwatch dashboard (read-only)")


def ro_conn():
    """A fresh read-only connection per request; cheap and avoids any shared
    state with the scraper's own connections."""
    return psycopg.connect(
        cfg.dsn, row_factory=dict_row, autocommit=True, connect_timeout=10,
        options="-c default_transaction_read_only=on",
    )


def q(sql, params=None):
    with ro_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def one(sql, params=None):
    rows = q(sql, params)
    return rows[0] if rows else None


def all_platforms():
    return [r["platform"] for r in q("SELECT DISTINCT platform FROM posts ORDER BY 1")]


def resolve_platforms(platforms: str):
    """`platforms` is a comma-separated list from the query string; empty means
    "all platforms that have ever collected a post" (the dashboard's default)."""
    if platforms:
        return [p for p in platforms.split(",") if p]
    return all_platforms()


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/api/platforms")
def platforms_endpoint():
    rows = q("SELECT platform, count(*) AS post_count FROM posts GROUP BY platform ORDER BY post_count DESC")
    return rows


@app.get("/api/overview")
def overview(platforms: str = Query(default="")):
    plats = resolve_platforms(platforms)
    posts_total = one("SELECT count(*) AS n FROM posts WHERE platform = ANY(%s)", (plats,))["n"]
    media_rows = q(
        "SELECT m.kind, m.status, count(*) AS n FROM media m JOIN posts p ON p.id=m.post_id "
        "WHERE p.platform = ANY(%s) GROUP BY m.kind, m.status ORDER BY 1, 2", (plats,))
    media_total = sum(r["n"] for r in media_rows)
    jobs_rows = q("SELECT status, count(*) AS n FROM jobs WHERE platform = ANY(%s) GROUP BY status", (plats,))
    jobs_by_status = {r["status"]: r["n"] for r in jobs_rows}
    csv_rows = q(
        "SELECT csv_source, "
        "count(*) FILTER (WHERE jobs_released_at IS NOT NULL) AS released, count(*) AS total "
        "FROM topics WHERE csv_source IN ('words.csv', 'KEYWORD.csv') GROUP BY csv_source")
    csv_progress = {r["csv_source"]: {"released": r["released"], "total": r["total"]} for r in csv_rows}
    accounts_total = one("SELECT count(*) AS n FROM authors WHERE platform = ANY(%s)", (plats,))["n"]
    last_run_ok = one(
        "SELECT max(at) AS t FROM collection_log WHERE platform = ANY(%s) AND event='run_ok'", (plats,))["t"]
    run_ok_today = one(
        "SELECT count(*) AS n FROM collection_log WHERE platform = ANY(%s) AND event='run_ok' "
        "AND at >= date_trunc('day', now())", (plats,))["n"]
    handle_tracked = one(
        "SELECT count(DISTINCT ps.post_id) AS n FROM post_sources ps JOIN posts p ON p.id = ps.post_id "
        "WHERE ps.query_type = 'account' AND p.platform = ANY(%s)", (plats,))["n"]
    daily_rows = q(
        "SELECT date_trunc('day', first_collected_at)::date AS d, count(*) AS n FROM posts "
        "WHERE platform = ANY(%s) AND first_collected_at >= now() - interval '14 days' "
        "GROUP BY 1 ORDER BY 1", (plats,))
    by_day = {r["d"].isoformat(): r["n"] for r in daily_rows}
    from datetime import date, timedelta
    today = date.today()
    posts_last_14d = [{"date": (today - timedelta(days=i)).isoformat(),
                        "count": by_day.get((today - timedelta(days=i)).isoformat(), 0)}
                       for i in range(13, -1, -1)]
    return {
        "posts_total": posts_total,
        "media_total": media_total,
        "media_by_kind_status": media_rows,
        "jobs_by_status": jobs_by_status,
        "csv_progress": csv_progress,
        "accounts_total": accounts_total,
        "last_run_ok_at": last_run_ok.isoformat() if last_run_ok else None,
        "run_ok_today": run_ok_today,
        "handle_tracked_posts": handle_tracked,
        "posts_last_14d": posts_last_14d,
    }


@app.get("/api/platform-summary")
def platform_summary():
    """Real per-platform counts for the dashboard's 'By platform' cards -- no
    fabricated fields (no sentiment/fraud/flagging exists in this pipeline).
    'live' reflects an actually-recent worker heartbeat, not the (often stale,
    since a stopped worker's row is never updated again) platform_health.status."""
    posts_rows = q(
        "SELECT platform, count(*) AS posts_total, "
        "count(*) FILTER (WHERE first_collected_at >= now() - interval '24 hours') AS new_24h "
        "FROM posts GROUP BY platform")
    jobs_rows = q(
        "SELECT platform, count(*) FILTER (WHERE status IN ('error','blocked')) AS errors, "
        "count(*) FILTER (WHERE status = 'ok') AS jobs_ok, count(*) AS jobs_total "
        "FROM jobs WHERE platform <> 'access_monitor' GROUP BY platform")
    health_rows = q(
        "SELECT platform, status, heartbeat_at, last_error, "
        "(heartbeat_at >= now() - interval '10 minutes') AS live "
        "FROM platform_health WHERE platform NOT IN ('media', 'access_monitor')")
    by_platform = {r["platform"]: dict(r) for r in posts_rows}
    for r in jobs_rows:
        by_platform.setdefault(r["platform"], {"platform": r["platform"], "posts_total": 0, "new_24h": 0})
        by_platform[r["platform"]].update(errors=r["errors"], jobs_ok=r["jobs_ok"], jobs_total=r["jobs_total"])
    for r in health_rows:
        by_platform.setdefault(r["platform"], {"platform": r["platform"], "posts_total": 0, "new_24h": 0})
        by_platform[r["platform"]].update(
            live=bool(r["live"]), health_status=r["status"],
            heartbeat_at=r["heartbeat_at"].isoformat() if r["heartbeat_at"] else None)
    for p in by_platform.values():
        p.setdefault("errors", 0); p.setdefault("jobs_ok", 0); p.setdefault("jobs_total", 0)
        p.setdefault("live", False); p.setdefault("health_status", None); p.setdefault("heartbeat_at", None)
    return sorted(by_platform.values(), key=lambda p: -p["posts_total"])


@app.get("/api/languages")
def languages(platforms: str = Query(default=""), top: int = Query(default=4, le=12)):
    plats = resolve_platforms(platforms)
    rows = q(
        "SELECT language, count(*) AS n FROM posts WHERE platform = ANY(%s) AND language IS NOT NULL "
        "GROUP BY language ORDER BY n DESC", (plats,))
    head, rest = rows[:top], rows[top:]
    result = [{"language": r["language"], "count": r["n"]} for r in head]
    if rest:
        result.append({"language": "other", "count": sum(r["n"] for r in rest)})
    analyzed_total = one("SELECT count(*) AS n FROM posts WHERE platform = ANY(%s) AND language IS NOT NULL", (plats,))["n"]
    return {"items": result, "analyzed_total": analyzed_total}


@app.get("/api/keywords")
def keywords(search: str = Query(default=""), limit: int = Query(default=30, le=200),
             platforms: str = Query(default="")):
    plats = resolve_platforms(platforms)
    like = f"%{search}%"
    rows = q(
        "SELECT ps.search_query AS keyword, count(DISTINCT ps.post_id) AS post_count "
        "FROM post_sources ps JOIN posts p ON p.id = ps.post_id "
        "WHERE p.platform = ANY(%s) AND ps.search_query ILIKE %s "
        "GROUP BY ps.search_query ORDER BY post_count DESC LIMIT %s",
        (plats, like, limit))
    return rows


@app.get("/api/categories")
def categories(search: str = Query(default=""), limit: int = Query(default=30, le=200),
               platforms: str = Query(default="")):
    plats = resolve_platforms(platforms)
    like = f"%{search}%"
    rows = q(
        "SELECT t.category, t.subcategory, count(DISTINCT pt.post_id) AS post_count "
        "FROM post_topics pt JOIN topics t ON t.id = pt.topic_id JOIN posts p ON p.id = pt.post_id "
        "WHERE p.platform = ANY(%s) AND (t.category ILIKE %s OR t.subcategory ILIKE %s) "
        "GROUP BY t.category, t.subcategory ORDER BY post_count DESC LIMIT %s",
        (plats, like, like, limit))
    return rows


@app.get("/api/accounts")
def accounts(search: str = Query(default=""), limit: int = Query(default=30, le=200),
             platforms: str = Query(default="")):
    plats = resolve_platforms(platforms)
    like = f"%{search}%"
    rows = q(
        "SELECT a.username, a.display_name, a.follower_count, a.profile_url, a.platform, "
        "count(p.id) AS post_count "
        "FROM authors a LEFT JOIN posts p ON p.author_id = a.id AND p.platform = ANY(%s) "
        "WHERE a.platform = ANY(%s) AND (a.username ILIKE %s OR a.display_name ILIKE %s) "
        "GROUP BY a.id ORDER BY post_count DESC LIMIT %s",
        (plats, plats, like, like, limit))
    return rows


POST_SELECT = (
    "SELECT p.id, p.platform, p.post_id, p.post_url, p.title, p.text, p.published_at, p.first_collected_at, "
    "p.likes, p.comments, p.hashtags, p.language, "
    "a.username AS author_username, a.display_name AS author_display_name, "
    "a.profile_url AS author_profile_url, a.follower_count AS author_follower_count, "
    "a.verified AS author_verified, "
    "(SELECT array_agg(DISTINCT ps.search_query) FROM post_sources ps WHERE ps.post_id=p.id) AS search_queries, "
    "(SELECT bool_or(ps4.query_type = 'account') FROM post_sources ps4 WHERE ps4.post_id=p.id) AS handle_tracked, "
    "(SELECT array_agg(DISTINCT (t.category || '/' || t.subcategory)) FROM post_topics pt JOIN topics t "
    " ON t.id=pt.topic_id WHERE pt.post_id=p.id) AS categories, "
    "(SELECT array_agg(DISTINCT t.csv_source) FROM post_topics pt JOIN topics t ON t.id=pt.topic_id "
    " WHERE pt.post_id=p.id AND t.csv_source IS NOT NULL) AS csv_sources, "
    "(SELECT a2.result FROM analysis a2 WHERE a2.post_id=p.id AND a2.analyzer='baseline-v1' "
    " ORDER BY a2.created_at DESC LIMIT 1) AS analysis_result, "
    "(SELECT jsonb_agg(jsonb_build_object('kind', m.kind, 'status', m.status, 'local_path', m.local_path)) "
    " FROM media m WHERE m.post_id=p.id) AS media "
    "FROM posts p LEFT JOIN authors a ON a.id = p.author_id "
)


def build_post_filters(platforms_list, search, hashtag, keyword, category, account, media_filter, download_status,
                        date_from="", date_to=""):
    where = ["p.platform = ANY(%s)"]
    params = [platforms_list]
    if date_from:
        where.append("COALESCE(p.published_at, p.first_collected_at) >= %s")
        params.append(date_from)
    if date_to:
        where.append("COALESCE(p.published_at, p.first_collected_at) < (%s::date + interval '1 day')")
        params.append(date_to)
    if search:
        like = f"%{search}%"
        where.append(
            "(p.title ILIKE %s OR p.text ILIKE %s OR p.post_id ILIKE %s OR a.username ILIKE %s "
            "OR EXISTS (SELECT 1 FROM post_sources ps3 WHERE ps3.post_id=p.id AND ps3.search_query ILIKE %s) "
            "OR EXISTS (SELECT 1 FROM post_topics pt3 JOIN topics t3 ON t3.id=pt3.topic_id "
            " WHERE pt3.post_id=p.id AND (t3.category ILIKE %s OR t3.subcategory ILIKE %s)))")
        params += [like, like, like, like, like, like, like]
    if hashtag:
        where.append("EXISTS (SELECT 1 FROM unnest(p.hashtags) h WHERE h ILIKE %s)")
        params.append(f"%{hashtag.lstrip('#')}%")
    if keyword:
        where.append("EXISTS (SELECT 1 FROM post_sources ps2 WHERE ps2.post_id=p.id AND ps2.search_query = %s)")
        params.append(keyword)
    if category:
        where.append(
            "EXISTS (SELECT 1 FROM post_topics pt2 JOIN topics t2 ON t2.id=pt2.topic_id "
            " WHERE pt2.post_id=p.id AND t2.category = %s)")
        params.append(category)
    if account:
        where.append("a.username = %s")
        params.append(account)
    if media_filter == "image":
        where.append("EXISTS (SELECT 1 FROM media m2 WHERE m2.post_id=p.id AND m2.kind='image' AND m2.status='downloaded')")
    elif media_filter == "video":
        where.append("EXISTS (SELECT 1 FROM media m2 WHERE m2.post_id=p.id AND m2.kind='video' AND m2.status='downloaded')")
    elif media_filter == "has_media":
        where.append("EXISTS (SELECT 1 FROM media m2 WHERE m2.post_id=p.id AND m2.status='downloaded')")
    if download_status == "downloaded":
        where.append("EXISTS (SELECT 1 FROM media m3 WHERE m3.post_id=p.id AND m3.status='downloaded')")
    elif download_status == "missing":
        where.append("NOT EXISTS (SELECT 1 FROM media m3 WHERE m3.post_id=p.id AND m3.status='downloaded')")
    return where, params


def attach_media_urls(rows):
    for r in rows:
        for m in (r["media"] or []):
            if m.get("local_path"):
                m["url"] = "/media/" + m["local_path"].replace("\\", "/")
    return rows


@app.get("/api/posts")
def posts(search: str = Query(default=""), hashtag: str = Query(default=""),
          keyword: str = Query(default=""), category: str = Query(default=""),
          account: str = Query(default=""), media_filter: str = Query(default="any"),
          download_status: str = Query(default="any"), platforms: str = Query(default=""),
          date_from: str = Query(default=""), date_to: str = Query(default=""),
          limit: int = Query(default=24, le=100), offset: int = Query(default=0)):
    plats = resolve_platforms(platforms)
    where, params = build_post_filters(plats, search, hashtag, keyword, category, account, media_filter,
                                        download_status, date_from, date_to)
    where_sql = " WHERE " + " AND ".join(where)
    total = one("SELECT count(*) AS n FROM posts p LEFT JOIN authors a ON a.id = p.author_id" + where_sql, params)["n"]
    sql = (POST_SELECT + where_sql +
           " ORDER BY COALESCE(p.published_at, p.first_collected_at) DESC LIMIT %s OFFSET %s")
    rows = q(sql, params + [limit, offset])
    return {"total": total, "offset": offset, "limit": limit, "items": attach_media_urls(rows)}


@app.get("/api/posts/export")
def posts_export(search: str = Query(default=""), hashtag: str = Query(default=""),
                  keyword: str = Query(default=""), category: str = Query(default=""),
                  account: str = Query(default=""), media_filter: str = Query(default="any"),
                  download_status: str = Query(default="any"), platforms: str = Query(default=""),
                  date_from: str = Query(default=""), date_to: str = Query(default=""),
                  fmt: str = Query(default="csv")):
    """Export every post matching the current filters (not just the current page),
    capped at 5000 rows so an unbounded filter can't stall the read-only connection."""
    plats = resolve_platforms(platforms)
    where, params = build_post_filters(plats, search, hashtag, keyword, category, account, media_filter,
                                        download_status, date_from, date_to)
    where_sql = " WHERE " + " AND ".join(where)
    sql = (
        "SELECT p.id, p.platform, p.post_id, p.post_url, p.title, p.text, p.published_at, p.language, "
        "p.likes, p.comments, a.username AS author_username "
        "FROM posts p LEFT JOIN authors a ON a.id = p.author_id" + where_sql +
        " ORDER BY COALESCE(p.published_at, p.first_collected_at) DESC LIMIT 5000")
    rows = q(sql, params)
    import csv as csvmod
    import io
    import json as jsonmod
    from fastapi.responses import Response
    if fmt == "json":
        body = jsonmod.dumps(rows, default=str, indent=2)
        return Response(body, media_type="application/json",
                         headers={"Content-Disposition": 'attachment; filename="socialwatch_filtered_posts.json"'})
    buf = io.StringIO()
    cols = ["id", "platform", "post_id", "post_url", "author_username", "title", "text",
            "published_at", "language", "likes", "comments"]
    w = csvmod.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, "") for c in cols])
    return Response(buf.getvalue(), media_type="text/csv",
                     headers={"Content-Disposition": 'attachment; filename="socialwatch_filtered_posts.csv"'})


@app.get("/api/posts/{post_db_id}")
def post_detail(post_db_id: int):
    row = one(POST_SELECT + " WHERE p.id = %s", (post_db_id,))
    if row is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    attach_media_urls([row])
    raw = one("SELECT raw, extracted FROM posts WHERE id = %s", (post_db_id,))
    row["raw"] = raw["raw"]
    row["extracted"] = raw["extracted"]
    return row


@app.get("/api/filter-options")
def filter_options(platforms: str = Query(default="")):
    plats = resolve_platforms(platforms)
    # There are thousands of distinct categories (near-one-per-CSV-topic); a dropdown
    # only needs the ones that actually have posts worth browsing, ranked by volume.
    cats = q(
        "SELECT t.category, count(DISTINCT pt.post_id) AS post_count "
        "FROM post_topics pt JOIN topics t ON t.id=pt.topic_id JOIN posts p ON p.id=pt.post_id "
        "WHERE p.platform = ANY(%s) GROUP BY t.category ORDER BY post_count DESC LIMIT 150", (plats,))
    return {"categories": [{"category": r["category"], "post_count": r["post_count"]} for r in cats]}


# Media files are served strictly for reading; StaticFiles never writes.
app.mount("/media", StaticFiles(directory=str(DATA_DIR)), name="media")

if __name__ == "__main__":
    import threading
    import time
    import webbrowser

    import uvicorn

    def _open_browser():
        time.sleep(1.5)
        webbrowser.open("http://127.0.0.1:8080")

    threading.Thread(target=_open_browser, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="info")
