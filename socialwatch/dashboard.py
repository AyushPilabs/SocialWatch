"""Local dashboard: http://127.0.0.1:8765  (listens on localhost only).

Shows totals, platform/keyword/category/daily/monthly statistics, new posts,
failed jobs, worker health, database/media storage and analysis coverage, with
filters (date range, platform, category, keyword, hashtag) and downloads of the
filtered data as CSV / JSONL / JSON / Excel at any time.

The "Posts & media" view lists the posts from PostgreSQL with their categories and
plays the downloaded images/videos (served from the data folder by /media/<id>).
"""
import datetime as dt
import json
import logging
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .db import DB
from .exports import DATE_EXPR, EXTENSIONS, FORMATS, build_where, query_posts

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("dashboard.html")
FILTERS = ("start", "end", "platform", "category", "subcategory", "keyword", "hashtag")


def _filters(qs):
    f = {k: (qs.get(k, [""])[0].strip() or None) for k in FILTERS}
    for k in ("start", "end"):
        if f[k]:
            d = dt.datetime.combine(dt.date.fromisoformat(f[k]), dt.time(), dt.timezone.utc)
            f[k] = d + dt.timedelta(days=1) if k == "end" else d   # end date is inclusive in the UI
    return f


def _json(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    return str(o)


def stats(db, cfg, f):
    w, p = build_where(**f)
    and_ = " AND " if w else " WHERE "
    data_dir = cfg.path("data_dir")
    out = {
        "totals": db.one(f"""SELECT count(*) AS posts,
                 count(*) FILTER (WHERE p.first_collected_at > now() - interval '24 hours') AS new_24h,
                 count(*) FILTER (WHERE p.published_at_precision='exact') AS exact_dates,
                 count(DISTINCT p.author_id) AS authors FROM posts p {w}""", p),
        "by_platform": db.q(f"SELECT p.platform AS k, count(*) AS n FROM posts p {w} GROUP BY 1 ORDER BY 2 DESC", p),
        "by_category": db.q(f"""SELECT t.category || ' / ' || t.subcategory AS k, count(DISTINCT p.id) AS n
                 FROM posts p JOIN post_topics pt ON pt.post_id=p.id JOIN topics t ON t.id=pt.topic_id {w}
                 GROUP BY 1 ORDER BY 2 DESC""", p),
        "by_keyword": db.q(f"""SELECT ps.search_query AS k, count(DISTINCT p.id) AS n
                 FROM posts p JOIN post_sources ps ON ps.post_id=p.id {w} GROUP BY 1 ORDER BY 2 DESC LIMIT 25""", p),
        "by_day": db.q(f"""SELECT {DATE_EXPR}::date AS k, count(*) AS n FROM posts p {w}
                 {and_} {DATE_EXPR} > now() - interval '60 days' GROUP BY 1 ORDER BY 1""", p),
        "by_month": db.q(f"""SELECT to_char({DATE_EXPR}, 'YYYY-MM') AS k, count(*) AS n FROM posts p {w}
                 GROUP BY 1 ORDER BY 1 DESC LIMIT 24""", p),
        "collected_by_day": db.q(f"""SELECT p.first_collected_at::date AS k, count(*) AS n FROM posts p {w}
                 GROUP BY 1 ORDER BY 1 DESC LIMIT 30""", p),
        "top_hashtags": db.q(f"""SELECT h AS k, count(*) AS n FROM posts p, unnest(p.hashtags) h {w}
                 GROUP BY 1 ORDER BY 2 DESC LIMIT 20""", p),
        "analysis": db.one(f"""SELECT count(*) AS posts, count(a.post_id) AS analyzed FROM posts p
                 LEFT JOIN analysis a ON a.post_id=p.id {w}""", p),
        "media": db.q(f"""SELECT m.status AS k, count(*) AS n, coalesce(sum(m.file_size),0) AS bytes
                 FROM media m JOIN posts p ON p.id=m.post_id {w} GROUP BY 1 ORDER BY 2 DESC""", p),
        "recent": db.q(f"""SELECT p.platform, p.post_url, coalesce(p.title, left(p.text, 160)) AS text, p.published_at,
                 p.first_collected_at, p.views, p.likes FROM posts p {w}
                 ORDER BY p.first_collected_at DESC LIMIT 25""", p),
        # system-wide (not filtered)
        "health": db.q("SELECT * FROM platform_health ORDER BY platform"),
        "failed_jobs": db.q("""SELECT platform, query_type, query, status, consecutive_failures, last_error, next_run_at
                 FROM jobs WHERE status NOT IN ('ok','pending','running') ORDER BY platform, id"""),
        "jobs": db.q("SELECT platform, status, count(*) AS n FROM jobs GROUP BY 1,2 ORDER BY 1,2"),
        "db_bytes": db.one("SELECT pg_database_size(current_database()) AS b")["b"],
        "media_bytes_on_disk": sum(x.stat().st_size for x in Path(data_dir).rglob("media/*") if x.is_file()),
        "filter_options": {
            "platforms": [r["platform"] for r in db.q("SELECT DISTINCT platform FROM posts ORDER BY 1")],
            "categories": [r["category"] for r in db.q("SELECT DISTINCT category FROM topics ORDER BY 1")],
            "subcategories": [r["subcategory"] for r in db.q("SELECT DISTINCT subcategory FROM topics ORDER BY 1")],
            "keywords": [r["query"] for r in db.q("SELECT DISTINCT query FROM jobs WHERE query_type <> 'probe' ORDER BY 1")],
        },
        "generated_at": dt.datetime.now(dt.timezone.utc),
    }
    return out


MEDIA_FILTER = {
    "with": "EXISTS (SELECT 1 FROM media m WHERE m.post_id=p.id AND m.status='downloaded')",
    "images": "EXISTS (SELECT 1 FROM media m WHERE m.post_id=p.id AND m.status='downloaded' AND m.mime_type LIKE 'image/%%' AND m.kind <> 'thumbnail')",
    "videos": "EXISTS (SELECT 1 FROM media m WHERE m.post_id=p.id AND m.status='downloaded' AND m.mime_type LIKE 'video/%%')",
}
SORTS = {"collected": "p.first_collected_at DESC", "published": "p.published_at DESC NULLS LAST",
         "views": "p.views DESC NULLS LAST", "likes": "p.likes DESC NULLS LAST"}
PAGE_SIZE = 48


def posts(db, f, qs):
    """One page of posts for the browser view, with categories and every media item."""
    w, p = build_where(**f)
    mf = MEDIA_FILTER.get(qs.get("media", [""])[0])
    if mf:
        w = (w + " AND " if w else " WHERE ") + mf
    order = SORTS.get(qs.get("sort", ["collected"])[0], SORTS["collected"])
    page = max(0, int(qs.get("page", ["0"])[0]))
    total = db.one(f"SELECT count(*) AS n FROM posts p {w}", p)["n"]
    rows = db.q(f"""
        SELECT p.id, p.platform, p.post_url, p.post_type, p.title, left(p.text, 2000) AS text, p.language,
               p.hashtags, p.published_at, p.published_at_precision, p.first_collected_at,
               p.views, p.likes, p.comments, p.shares, p.reposts,
               a.username, a.display_name, a.profile_url, a.verified,
               (SELECT coalesce(json_agg(DISTINCT jsonb_build_object('c', t.category, 's', t.subcategory)), '[]')
                  FROM post_topics pt JOIN topics t ON t.id = pt.topic_id WHERE pt.post_id = p.id) AS topics,
               (SELECT coalesce(json_agg(json_build_object('id', m.id, 'kind', m.kind, 'status', m.status,
                        'mime', m.mime_type, 'w', m.width, 'h', m.height, 'dur', m.duration_s,
                        'size', m.file_size, 'url', m.source_url) ORDER BY m.id), '[]')
                  FROM media m WHERE m.post_id = p.id) AS media
        FROM posts p LEFT JOIN authors a ON a.id = p.author_id {w}
        ORDER BY {order}, p.id DESC LIMIT %s OFFSET %s""", p + [PAGE_SIZE, page * PAGE_SIZE])
    for r in rows:   # source URLs can be kilobytes long; the page only needs them for not-downloaded items
        for m in r["media"]:
            if m["status"] == "downloaded":
                m.pop("url", None)
    return {"total": total, "page": page, "page_size": PAGE_SIZE, "posts": rows}


def media_file(db, cfg, media_id):
    """Path of a downloaded, verified media file, only if it lies inside the data folder."""
    r = db.one("SELECT local_path, mime_type FROM media WHERE id=%s AND status='downloaded'", (media_id,))
    if not r or not r["local_path"]:
        return None, None
    root = Path(cfg.path("data_dir")).resolve()
    path = (root / r["local_path"]).resolve()
    if root not in path.parents or not path.is_file():
        return None, None
    return path, r["mime_type"] or "application/octet-stream"


def make_handler(cfg):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            log.info("%s %s", self.address_string(), fmt % a)

        def send(self, code, body, ctype, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send_file(self, path, mime):
            """Serve a file, honouring a single HTTP Range so videos can seek."""
            size = path.stat().st_size
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                a, _, b = rng[6:].split(",")[0].partition("-")
                try:
                    if a:
                        start, end = int(a), (int(b) if b else size - 1)
                    else:
                        start = max(0, size - int(b))
                except ValueError:
                    pass
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416); self.send_header("Content-Range", f"bytes */{size}"); self.end_headers()
                    return
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("Content-Length", str(end - start + 1))
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    pass   # the browser stopped reading (seek / closed tab)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            try:
                if u.path == "/":
                    return self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                db = DB(cfg.dsn)
                try:
                    f = _filters(qs)
                    if u.path == "/api/stats":
                        body = json.dumps(stats(db, cfg, f), default=_json, ensure_ascii=False).encode("utf-8")
                        return self.send(200, body, "application/json; charset=utf-8")
                    if u.path == "/api/posts":
                        body = json.dumps(posts(db, f, qs), default=_json, ensure_ascii=False).encode("utf-8")
                        return self.send(200, body, "application/json; charset=utf-8")
                    if u.path.startswith("/media/"):
                        path, mime = media_file(db, cfg, int(u.path.rsplit("/", 1)[1]))
                        if not path:
                            return self.send(404, b"media not downloaded", "text/plain")
                        return self.send_file(path, mime)
                    if u.path == "/export":
                        fmt = qs.get("format", ["csv"])[0]
                        if fmt not in FORMATS:
                            return self.send(400, b"bad format", "text/plain")
                        rows = query_posts(db, **f)
                        ctype = {"csv": "text/csv; charset=utf-8", "jsonl": "application/x-ndjson",
                                 "json": "application/json",
                                 "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 "platform_json": "application/zip"}[fmt]
                        name = f"socialwatch-{dt.datetime.now():%Y%m%d-%H%M%S}.{EXTENSIONS.get(fmt, fmt)}"
                        return self.send(200, FORMATS[fmt](rows), ctype,
                                         {"Content-Disposition": f'attachment; filename="{name}"'})
                finally:
                    db.conn.close()
                return self.send(404, b"not found", "text/plain")
            except ValueError as e:
                return self.send(400, str(e).encode(), "text/plain")
            except Exception as e:
                log.exception("dashboard error")
                return self.send(500, f"{type(e).__name__}: {e}".encode(), "text/plain")
    return H


def serve(cfg, port=8765):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg))
    print(f"dashboard: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
