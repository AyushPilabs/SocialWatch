"""Exports. Nothing here deletes data.

Automatic (run by the supervisor; each period is done once and recorded in export_runs,
so periods missed while the system was off are caught up):
  exports/daily/YYYY/MM/YYYY-MM-DD.jsonl        posts by publication date (else collection date)
  exports/daily/YYYY/MM/YYYY-MM-DD/<platform>.json   same day, one file per platform in its own structure
  exports/weekly/YYYY-Www.md                    weekly report
  exports/monthly/YYYY-MM/posts.json|.csv|.xlsx  + monthly report.md
  exports/monthly/YYYY-MM/platforms/<platform>.json  one file per platform (see platform_json.py)
  exports/backups/socialwatch-YYYYMMDD.dump     daily pg_dump (custom format)

On demand (CLI or dashboard): any filter combination of date range, platform,
category, subcategory, keyword (search query), hashtag; formats jsonl/json/csv/xlsx, and
platform_json: a ZIP with one JSON file per platform, each in that platform's own structure.
"""
import csv
import datetime as dt
import io
import json
import logging
import shutil
import subprocess
import zipfile
from pathlib import Path

from .storage import atomic_write_bytes

log = logging.getLogger(__name__)
UTC = dt.timezone.utc
DATE_EXPR = "COALESCE(p.published_at, p.first_collected_at)"

BASE_SQL = f"""
SELECT p.id, p.platform, p.post_id, p.post_url, p.original_url, p.post_type, p.title, p.text, p.language,
       p.hashtags, p.mentions, p.links, p.published_at, p.published_at_precision,
       p.first_collected_at, p.last_collected_at,
       p.likes, p.dislikes, p.views, p.plays, p.shares, p.reposts, p.comments,
       p.source, p.extracted, p.storage_dir,
       a.username AS author_username, a.display_name AS author_display_name, a.profile_url AS author_profile_url,
       a.account_id AS author_account_id, a.verified AS author_verified, a.follower_count AS author_follower_count,
       a.description AS author_description,
       (SELECT array_agg(DISTINCT t.category || '/' || t.subcategory) FROM post_topics pt JOIN topics t ON t.id=pt.topic_id
         WHERE pt.post_id=p.id) AS categories,
       (SELECT array_agg(DISTINCT ps.search_query) FROM post_sources ps WHERE ps.post_id=p.id) AS search_queries,
       (SELECT array_agg(DISTINCT t.csv_source) FROM post_topics pt JOIN topics t ON t.id=pt.topic_id
         WHERE pt.post_id=p.id AND t.csv_source IS NOT NULL) AS csv_sources,
       (SELECT jsonb_agg(jsonb_build_object('kind',m.kind,'source_url',m.source_url,'status',m.status,
               'local_path',m.local_path,'width',m.width,'height',m.height,'duration_s',m.duration_s,'fps',m.fps,
               'file_format',m.file_format,'file_size',m.file_size,'sha256',m.sha256)) FROM media m WHERE m.post_id=p.id) AS media,
       (SELECT an.result FROM analysis an WHERE an.post_id=p.id ORDER BY an.created_at DESC LIMIT 1) AS analysis
FROM posts p LEFT JOIN authors a ON a.id=p.author_id
"""
CSV_COLS = ["id", "platform", "post_id", "post_url", "post_type", "title", "text", "language", "hashtags", "mentions",
            "links", "published_at", "published_at_precision", "first_collected_at", "likes", "dislikes", "views",
            "plays", "shares", "reposts", "comments", "author_username", "author_display_name", "author_profile_url",
            "author_verified", "author_follower_count", "categories", "search_queries", "media_count",
            "media_downloaded", "storage_dir"]


def query_posts(db, *, limit=None, offset=0, **filters):
    where_sql, params = build_where(**filters)
    sql = BASE_SQL + where_sql + f" ORDER BY {DATE_EXPR}, p.id"
    if limit:
        sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
    return db.q(sql, params)


def query_post(db, post_db_id):
    """The full merged record of one post (BASE_SQL row) plus its raw page data."""
    row = db.one(BASE_SQL + " WHERE p.id = %s", (post_db_id,))
    if row is not None:
        row["raw"] = db.one("SELECT raw FROM posts WHERE id=%s", (post_db_id,))["raw"]
    return row


def build_where(*, start=None, end=None, platform=None, category=None, subcategory=None, keyword=None,
                hashtag=None):
    """WHERE clause over posts aliased `p`; shared by exports and the dashboard."""
    where, params = [], []
    if start:
        where.append(f"{DATE_EXPR} >= %s"); params.append(start)
    if end:
        where.append(f"{DATE_EXPR} < %s"); params.append(end)
    if platform:
        where.append("p.platform = %s"); params.append(platform)
    if category or subcategory:
        cond, sub = ["pt.post_id = p.id"], []
        if category:
            cond.append("t.category = %s"); sub.append(category)
        if subcategory:
            cond.append("t.subcategory = %s"); sub.append(subcategory)
        where.append(f"EXISTS (SELECT 1 FROM post_topics pt JOIN topics t ON t.id=pt.topic_id WHERE {' AND '.join(cond)})")
        params += sub
    if keyword:
        where.append("(EXISTS (SELECT 1 FROM post_sources ps WHERE ps.post_id=p.id AND ps.search_query ILIKE %s)"
                     " OR p.title ILIKE %s OR p.text ILIKE %s)")
        params += [keyword, f"%{keyword}%", f"%{keyword}%"]
    if hashtag:
        where.append("EXISTS (SELECT 1 FROM unnest(p.hashtags) h WHERE lower(h) = lower(%s))")
        params.append(hashtag.lstrip("#"))
    return (" WHERE " + " AND ".join(where) if where else ""), params


def _default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    return str(o)


def to_jsonl(rows):
    return "".join(json.dumps(r, ensure_ascii=False, default=_default) + "\n" for r in rows).encode("utf-8")


def to_json(rows):
    return json.dumps(rows, ensure_ascii=False, default=_default, indent=1).encode("utf-8")


def _flat(r):
    out = {}
    for c in CSV_COLS:
        if c == "media_count":
            v = len(r.get("media") or [])
        elif c == "media_downloaded":
            v = sum(1 for m in r.get("media") or [] if m.get("status") == "downloaded")
        else:
            v = r.get(c)
        if isinstance(v, list):
            v = "; ".join(str(x) for x in v)
        elif isinstance(v, dt.datetime):
            v = v.isoformat()
        out[c] = v
    return out


def to_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLS)
    w.writeheader()
    for r in rows:
        w.writerow(_flat(r))
    return buf.getvalue().encode("utf-8-sig")   # BOM so Excel opens Hindi/Unicode correctly


def to_xlsx(rows, sheets_by=None):
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=False)
    groups = {"All posts": rows}
    if sheets_by:
        for r in rows:
            groups.setdefault(str(r.get(sheets_by)), []).append(r)
    first = True
    for name, rs in groups.items():
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = name[:31].replace("/", "_")
        ws.append(CSV_COLS)
        for r in rs:
            f = _flat(r)
            ws.append([(str(f[c])[:32000] if f[c] is not None and not isinstance(f[c], (int, float)) else f[c])
                       for c in CSV_COLS])
        ws.freeze_panes = "A2"
        for i, c in enumerate(CSV_COLS, 1):
            ws.column_dimensions[get_column_letter(i)].width = 60 if c in ("title", "text") else 18
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def platform_files(rows):
    """{"<platform>.json": bytes}: each platform's posts in that platform's own JSON structure."""
    from .platform_json import by_platform
    return {f"{plat}.json": json.dumps({"platform": plat, "count": len(docs), "posts": docs},
                                       ensure_ascii=False, default=_default, indent=1).encode("utf-8")
            for plat, docs in sorted(by_platform(rows).items())}


def to_platform_zip(rows):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in platform_files(rows).items():
            z.writestr(name, data)
    return buf.getvalue()


FORMATS = {"jsonl": to_jsonl, "json": to_json, "csv": to_csv, "xlsx": to_xlsx, "platform_json": to_platform_zip}
EXTENSIONS = {"platform_json": "zip"}


def summary(db, start, end):
    p = (start, end)
    w = f"WHERE {DATE_EXPR} >= %s AND {DATE_EXPR} < %s"
    return {
        "total": db.one(f"SELECT count(*) n FROM posts p {w}", p)["n"],
        "by_platform": db.q(f"SELECT platform, count(*) n FROM posts p {w} GROUP BY 1 ORDER BY 2 DESC", p),
        "by_topic": db.q(f"""SELECT t.category, t.subcategory, count(DISTINCT p.id) n FROM posts p
                            JOIN post_topics pt ON pt.post_id=p.id JOIN topics t ON t.id=pt.topic_id {w}
                            GROUP BY 1,2 ORDER BY 3 DESC""", p),
        "by_day": db.q(f"SELECT {DATE_EXPR}::date AS day, count(*) n FROM posts p {w} GROUP BY 1 ORDER BY 1", p),
        "top_hashtags": db.q(f"""SELECT h, count(*) n FROM posts p, unnest(p.hashtags) h {w}
                                GROUP BY 1 ORDER BY 2 DESC LIMIT 20""", p),
        "media": db.q(f"""SELECT m.status, count(*) n FROM media m JOIN posts p ON p.id=m.post_id {w}
                         GROUP BY 1 ORDER BY 2 DESC""", p),
        "errors": db.q("""SELECT platform, event, count(*) n FROM collection_log
                         WHERE at >= %s AND at < %s AND level='error' GROUP BY 1,2 ORDER BY 3 DESC""", p),
    }


def report_md(title, s):
    lines = [f"# {title}", "", f"Total posts: **{s['total']}**", "", "## By platform", "",
             "| Platform | Posts |", "|---|---:|"] + [f"| {r['platform']} | {r['n']} |" for r in s["by_platform"]]
    lines += ["", "## By category", "", "| Category | Subcategory | Posts |", "|---|---|---:|"] + \
             [f"| {r['category']} | {r['subcategory']} | {r['n']} |" for r in s["by_topic"]]
    lines += ["", "## By day", "", "| Day | Posts |", "|---|---:|"] + [f"| {r['day']} | {r['n']} |" for r in s["by_day"]]
    lines += ["", "## Top hashtags", ""] + [f"- #{r['h']} ({r['n']})" for r in s["top_hashtags"]]
    lines += ["", "## Media", ""] + [f"- {r['status']}: {r['n']}" for r in s["media"]]
    lines += ["", "## Collection errors", ""] + ([f"- {r['platform']} / {r['event']}: {r['n']}" for r in s["errors"]]
                                                  or ["- none"])
    return ("\n".join(lines) + "\n").encode("utf-8")


class Exporter:
    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        self.out = cfg.path("exports_dir")

    def _done(self, kind, period):
        return self.db.one("SELECT 1 FROM export_runs WHERE kind=%s AND period=%s", (kind, period)) is not None

    def _needs(self, kind, period, start, end):
        """True if never exported, or posts for this period arrived after the last export
        (history backfill adds old posts later); the file is then rewritten as a superset."""
        r = self.db.one("SELECT created_at FROM export_runs WHERE kind=%s AND period=%s", (kind, period))
        if r is None:
            return self.db.one(f"SELECT 1 FROM posts p WHERE {DATE_EXPR} >= %s AND {DATE_EXPR} < %s LIMIT 1",
                               (start, end)) is not None
        return self.db.one(f"""SELECT 1 FROM posts p WHERE {DATE_EXPR} >= %s AND {DATE_EXPR} < %s
                               AND p.first_collected_at > %s LIMIT 1""", (start, end, r["created_at"])) is not None

    def _record(self, kind, period, path, rows):
        self.db.q("""INSERT INTO export_runs (kind, period, path, rows) VALUES (%s,%s,%s,%s)
                     ON CONFLICT (kind, period) DO UPDATE SET path=EXCLUDED.path, rows=EXCLUDED.rows, created_at=now()""",
                  (kind, period, str(path), rows))

    def daily(self, day):
        start = dt.datetime.combine(day, dt.time(), UTC)
        rows = query_posts(self.db, start=start, end=start + dt.timedelta(days=1))
        path = self.out / "daily" / f"{day:%Y}" / f"{day:%m}" / f"{day:%Y-%m-%d}.jsonl"
        atomic_write_bytes(path, to_jsonl(rows))
        for name, data in platform_files(rows).items():
            atomic_write_bytes(path.with_suffix("") / name, data)
        self._record("daily_jsonl", day.isoformat(), path, len(rows))
        return path, len(rows)

    def weekly(self, monday):
        start = dt.datetime.combine(monday, dt.time(), UTC)
        y, w, _ = monday.isocalendar()
        s = summary(self.db, start, start + dt.timedelta(days=7))
        path = self.out / "weekly" / f"{y}-W{w:02d}.md"
        atomic_write_bytes(path, report_md(f"Weekly report {y}-W{w:02d} ({monday} to {monday + dt.timedelta(days=6)})", s))
        self._record("weekly_report", f"{y}-W{w:02d}", path, s["total"])
        return path, s["total"]

    def monthly(self, year, month):
        start = dt.datetime(year, month, 1, tzinfo=UTC)
        end = dt.datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
        rows = query_posts(self.db, start=start, end=end)
        d = self.out / "monthly" / f"{year}-{month:02d}"
        atomic_write_bytes(d / "posts.json", to_json(rows))
        for name, data in platform_files(rows).items():
            atomic_write_bytes(d / "platforms" / name, data)
        atomic_write_bytes(d / "posts.csv", to_csv(rows))
        atomic_write_bytes(d / "posts.xlsx", to_xlsx(rows, sheets_by="platform"))
        atomic_write_bytes(d / "report.md", report_md(f"Monthly report {start:%B %Y}", summary(self.db, start, end)))
        self._record("monthly", f"{year}-{month:02d}", d, len(rows))
        return d, len(rows)

    def backup(self, tag=None):
        tag = tag or dt.datetime.now().strftime("%Y%m%d")
        pg_dump = shutil.which("pg_dump") or str(self.cfg.root / "pgsql" / "bin" / "pg_dump.exe")
        path = self.out / "backups" / f"socialwatch-{tag}.dump"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".dump.tmp")
        subprocess.run([pg_dump, "-Fc", "-f", str(tmp), "-d", self.cfg.dsn], check=True, capture_output=True,
                       timeout=3600)
        tmp.replace(path)
        self._record("backup", tag, path, None)
        return path

    def run_due(self, now=None):
        """Create every finished period's exports that are missing (catches up after downtime)."""
        now = now or dt.datetime.now(UTC)
        today = now.date()
        first = self.db.one(f"SELECT min({DATE_EXPR})::date AS d FROM posts p")["d"]
        if first is None:
            return []
        done = []
        day0 = lambda d: dt.datetime.combine(d, dt.time(), UTC)   # noqa: E731
        recent = max(first, today - dt.timedelta(days=400))   # older days are covered by monthly exports
        d = recent
        while d < today:
            if self._needs("daily_jsonl", d.isoformat(), day0(d), day0(d + dt.timedelta(days=1))):
                done.append(("daily", self.daily(d)))
            d += dt.timedelta(days=1)
        monday = recent - dt.timedelta(days=recent.weekday())
        while monday + dt.timedelta(days=7) <= today:
            y, w, _ = monday.isocalendar()
            if self._needs("weekly_report", f"{y}-W{w:02d}", day0(monday), day0(monday + dt.timedelta(days=7))):
                done.append(("weekly", self.weekly(monday)))
            monday += dt.timedelta(days=7)
        y, m = first.year, first.month
        while (y, m) < (today.year, today.month):
            ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
            if self._needs("monthly", f"{y}-{m:02d}", dt.datetime(y, m, 1, tzinfo=UTC), dt.datetime(ny, nm, 1, tzinfo=UTC)):
                done.append(("monthly", self.monthly(y, m)))
            y, m = ny, nm
        tag = today.strftime("%Y%m%d")
        if not self._done("backup", tag):
            try:
                done.append(("backup", self.backup(tag)))
            except Exception as e:
                log.error("backup failed: %s", e)
        return done
