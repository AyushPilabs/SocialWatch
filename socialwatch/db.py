"""PostgreSQL access. Each collected post is committed in its own transaction,
so a crash loses at most the post being written at that moment."""
import datetime as dt
import json
import logging
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import Post

log = logging.getLogger(__name__)
SCHEMA = Path(__file__).with_name("schema.sql")

ENGAGEMENT = ("likes", "dislikes", "views", "plays", "shares", "reposts", "comments")

# Platform -> which topic fields become jobs, and of what query_type.
JOB_SOURCES = {
    "youtube": [("keywords", "keyword")],
    "snapchat": [("hashtags", "hashtag")],
    "mastodon": [("hashtags", "hashtag")],
    "telegram": [("telegram_channels", "channel")],
    "instagram": [("hashtags", "hashtag"), ("keywords", "keyword"), ("instagram_accounts", "account")],
    "facebook": [("facebook_pages", "page")],
}
# Followed accounts/pages/channels are always all used; max_queries_per_topic limits search terms only.
SEARCH_FIELDS = ("keywords", "hashtags")


def _default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    return str(o)


def J(o):
    """JSONB value that tolerates datetimes etc."""
    return Jsonb(o, dumps=lambda x: json.dumps(x, default=_default, ensure_ascii=False))


class DB:
    def __init__(self, dsn):
        self.dsn = dsn
        self.conn = None
        self.connect()

    def connect(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
        self.conn = psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True, connect_timeout=15)

    def ensure(self):
        """Reconnect if the connection dropped (e.g. database restarted)."""
        try:
            if self.conn.closed or self.conn.broken:
                raise psycopg.OperationalError("closed")
            self.conn.execute("SELECT 1")
        except psycopg.Error:
            log.warning("database connection lost; reconnecting")
            self.connect()

    def q(self, sql, params=None):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def one(self, sql, params=None):
        rows = self.q(sql, params)
        return rows[0] if rows else None

    # ---------------------------------------------------------------- setup
    def migrate(self):
        self.conn.execute(SCHEMA.read_text(encoding="utf-8"))

    def upsert_topic(self, category, subcategory, keywords=(), hashtags=(), telegram_channels=(),
                     instagram_accounts=(), facebook_pages=()):
        return self.one(
            """INSERT INTO topics (category, subcategory, keywords, hashtags, telegram_channels,
                                   instagram_accounts, facebook_pages)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (category, subcategory) DO UPDATE SET
                 keywords = topics.keywords || ARRAY(SELECT x FROM unnest(EXCLUDED.keywords) x WHERE NOT x = ANY(topics.keywords)),
                 hashtags = topics.hashtags || ARRAY(SELECT x FROM unnest(EXCLUDED.hashtags) x WHERE NOT x = ANY(topics.hashtags)),
                 telegram_channels = topics.telegram_channels || ARRAY(SELECT x FROM unnest(EXCLUDED.telegram_channels) x WHERE NOT x = ANY(topics.telegram_channels)),
                 instagram_accounts = topics.instagram_accounts || ARRAY(SELECT x FROM unnest(EXCLUDED.instagram_accounts) x WHERE NOT x = ANY(topics.instagram_accounts)),
                 facebook_pages = topics.facebook_pages || ARRAY(SELECT x FROM unnest(EXCLUDED.facebook_pages) x WHERE NOT x = ANY(topics.facebook_pages))
               RETURNING id""",
            (category, subcategory, list(keywords), [h.lstrip("#") for h in hashtags], list(telegram_channels),
             [a.lstrip("@") for a in instagram_accounts], list(facebook_pages)),
        )["id"]

    def topics(self):
        return self.q("SELECT * FROM topics WHERE enabled ORDER BY id")

    def upsert_topic_queued(self, category, subcategory, keywords=(), hashtags=(), platforms_allowed=None,
                            csv_source=None, csv_row=None):
        """Like upsert_topic, but for bulk CSV imports: the topic starts with
        jobs_released_at=NULL (queued, classification-only) and is scoped to
        platforms_allowed. On conflict, keywords/hashtags are merged, and csv_source/csv_row
        are filled in only if still unset -- an already-released topic's release state,
        platform scope, and original file/row (used for release ordering) are never reset
        by re-running the import."""
        return self.one(
            """INSERT INTO topics (category, subcategory, keywords, hashtags, platforms_allowed, jobs_released_at,
                                   csv_source, csv_row)
               VALUES (%s,%s,%s,%s,%s,NULL,%s,%s)
               ON CONFLICT (category, subcategory) DO UPDATE SET
                 keywords = topics.keywords || ARRAY(SELECT x FROM unnest(EXCLUDED.keywords) x WHERE NOT x = ANY(topics.keywords)),
                 hashtags = topics.hashtags || ARRAY(SELECT x FROM unnest(EXCLUDED.hashtags) x WHERE NOT x = ANY(topics.hashtags)),
                 csv_source = COALESCE(topics.csv_source, EXCLUDED.csv_source),
                 csv_row = COALESCE(topics.csv_row, EXCLUDED.csv_row)
               RETURNING id""",
            (category, subcategory, list(keywords), [h.lstrip("#") for h in hashtags],
             list(platforms_allowed) if platforms_allowed is not None else None, csv_source, csv_row),
        )["id"]

    def release_queued_topics(self, batch_size, priority_sources=()):
        """Move up to batch_size still-queued topics into the active set (so the next
        sync_jobs() call creates their jobs), choosing which ones by file priority first
        (earlier entries in priority_sources win), then original row order within a file,
        then id. Returns the released rows."""
        rows = self.q(
            """UPDATE topics SET jobs_released_at = now()
               WHERE id IN (
                 SELECT id FROM topics WHERE jobs_released_at IS NULL
                 ORDER BY array_position(%s::text[], csv_source), csv_row, id
                 LIMIT %s
               )
               RETURNING id, category, subcategory, csv_source""", (list(priority_sources), batch_size))
        return rows

    def sync_jobs(self, cfg):
        """Create a job for every (platform, query) implied by the topics. Existing jobs
        and their checkpoints are kept untouched."""
        created = 0
        # intervals come from config.toml: re-apply them to existing jobs
        for platform in list(JOB_SOURCES) + ["access_monitor"]:
            if cfg.platform(platform).get("interval_s"):
                self.q("UPDATE jobs SET interval_s=%s WHERE platform=%s", (cfg.platform(platform)["interval_s"], platform))
        for t in self.q("SELECT * FROM topics WHERE enabled AND jobs_released_at IS NOT NULL ORDER BY id"):
            for platform, sources in JOB_SOURCES.items():
                pc = cfg.platform(platform)
                if not pc.get("enabled"):
                    continue
                allowed = t.get("platforms_allowed")
                if allowed is not None and platform not in allowed:
                    continue
                # Search jobs are made from the first N terms of each field; all terms are
                # still used to classify posts. Keeps request volume reasonable with many topics.
                limit = pc.get("max_queries_per_topic")
                for fld, qtype in sources:
                    for q in (t[fld] or [])[:limit if fld in SEARCH_FIELDS else None]:
                        r = self.one(
                            """INSERT INTO jobs (platform, query_type, query, topic_id, interval_s)
                               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                            (platform, qtype, q, t["id"], pc.get("interval_s", 900)))
                        created += bool(r)
        if cfg.platform("access_monitor").get("enabled"):
            from .adapters.access_monitor import TARGETS
            for name in TARGETS:
                if cfg.platform(name).get("enabled"):
                    # a real collector now runs for this platform and reports its own health
                    self.q("UPDATE jobs SET enabled=false WHERE platform='access_monitor' AND query=%s", (name,))
                    continue
                r = self.one(
                    """INSERT INTO jobs (platform, query_type, query, interval_s)
                       VALUES ('access_monitor','probe',%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                    (name, cfg.platform("access_monitor").get("interval_s", 21600)))
                created += bool(r)
        return created

    # ---------------------------------------------------------------- jobs
    def due_jobs(self, platform, limit=50):
        return self.q(
            """SELECT j.*, t.category, t.subcategory FROM jobs j LEFT JOIN topics t ON t.id = j.topic_id
               WHERE j.platform = %s AND j.enabled AND j.next_run_at <= now()
               ORDER BY j.next_run_at LIMIT %s""", (platform, limit))

    def next_due_in(self, platform):
        r = self.one("SELECT EXTRACT(EPOCH FROM (min(next_run_at) - now())) AS s FROM jobs WHERE platform=%s AND enabled",
                     (platform,))
        return None if r is None or r["s"] is None else max(0.0, float(r["s"]))

    def mark_job(self, job_id, status, *, next_in_s, error=None, success=False, failed=False):
        self.q(
            """UPDATE jobs SET status=%s, last_run_at=now(),
                   next_run_at = now() + make_interval(secs => %s),
                   last_error = %s,
                   last_success_at = CASE WHEN %s THEN now() ELSE last_success_at END,
                   consecutive_failures = CASE WHEN %s THEN consecutive_failures + 1
                                               WHEN %s THEN 0 ELSE consecutive_failures END
               WHERE id=%s""",
            (status, float(next_in_s), error, success, failed, success, job_id))

    def save_checkpoint(self, job_id, checkpoint):
        self.q("UPDATE jobs SET checkpoint=%s WHERE id=%s", (J(checkpoint), job_id))

    def reset_running(self, platform):
        """After a crash, jobs left 'running' are made due again; checkpoints are kept."""
        self.q("UPDATE jobs SET status='pending', next_run_at=now() WHERE platform=%s AND status='running'", (platform,))

    # ---------------------------------------------------------------- posts
    def save_post(self, post: Post, job, topic_matches, storage_dir, media_policy):
        """Insert or update one post atomically. Returns (post_db_id, is_new)."""
        post.finalize()
        with self.conn.transaction():
            author_id = None
            a = post.author
            if a and a.key:
                author_id = self.one(
                    """INSERT INTO authors (platform, author_key, username, display_name, profile_url,
                                            account_id, verified, follower_count, description, raw)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (platform, author_key) DO UPDATE SET
                         username=COALESCE(EXCLUDED.username, authors.username),
                         display_name=COALESCE(EXCLUDED.display_name, authors.display_name),
                         profile_url=COALESCE(EXCLUDED.profile_url, authors.profile_url),
                         account_id=COALESCE(EXCLUDED.account_id, authors.account_id),
                         verified=COALESCE(EXCLUDED.verified, authors.verified),
                         follower_count=COALESCE(EXCLUDED.follower_count, authors.follower_count),
                         description=COALESCE(EXCLUDED.description, authors.description),
                         raw=COALESCE(EXCLUDED.raw, authors.raw), updated_at=now()
                       RETURNING id""",
                    (post.platform, a.key, a.username, a.display_name, a.profile_url, a.account_id,
                     a.verified, a.follower_count, a.description, J(a.raw) if a.raw else None))["id"]

            eng = [getattr(post, k) for k in ENGAGEMENT]
            row = self.one(
                f"""INSERT INTO posts (platform, post_id, post_url, original_url, post_type, title, text, language,
                         hashtags, mentions, links, published_at, published_at_precision, author_id,
                         {", ".join(ENGAGEMENT)}, source, extracted, raw, content_hash, storage_dir)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,{",".join(["%s"] * len(ENGAGEMENT))},%s,%s,%s,%s,%s)
                   ON CONFLICT (platform, post_id) DO UPDATE SET
                     post_url=COALESCE(EXCLUDED.post_url, posts.post_url),
                     title=COALESCE(EXCLUDED.title, posts.title),
                     text=COALESCE(EXCLUDED.text, posts.text),
                     language=COALESCE(EXCLUDED.language, posts.language),
                     hashtags=CASE WHEN cardinality(EXCLUDED.hashtags)>0 THEN EXCLUDED.hashtags ELSE posts.hashtags END,
                     mentions=CASE WHEN cardinality(EXCLUDED.mentions)>0 THEN EXCLUDED.mentions ELSE posts.mentions END,
                     links=CASE WHEN cardinality(EXCLUDED.links)>0 THEN EXCLUDED.links ELSE posts.links END,
                     -- a more precise date replaces a relative estimate, never the other way round
                     published_at=CASE WHEN posts.published_at_precision='exact' THEN posts.published_at
                                       ELSE COALESCE(EXCLUDED.published_at, posts.published_at) END,
                     published_at_precision=CASE WHEN posts.published_at_precision='exact' THEN 'exact'
                                       ELSE COALESCE(EXCLUDED.published_at_precision, posts.published_at_precision) END,
                     author_id=COALESCE(EXCLUDED.author_id, posts.author_id),
                     {", ".join(f"{k}=COALESCE(EXCLUDED.{k}, posts.{k})" for k in ENGAGEMENT)},
                     extracted=posts.extracted || EXCLUDED.extracted,
                     raw=COALESCE(EXCLUDED.raw, posts.raw),
                     content_hash=COALESCE(EXCLUDED.content_hash, posts.content_hash),
                     last_collected_at=now()
                   RETURNING id, (xmax = 0) AS inserted, storage_dir""",
                (post.platform, post.post_id, post.post_url, post.original_url, post.post_type, post.title,
                 post.text, post.language, post.hashtags, post.mentions, post.links, post.published_at,
                 post.published_at_precision, author_id, *eng, J(post.source), J(post.extracted),
                 J(post.raw) if post.raw is not None else None, post.content_hash, storage_dir))
            pid, is_new = row["id"], row["inserted"]
            if row["storage_dir"] is None:
                self.q("UPDATE posts SET storage_dir=%s WHERE id=%s", (storage_dir, pid))

            if any(v is not None for v in eng):
                last = self.one(f"SELECT {', '.join(ENGAGEMENT)} FROM engagement_history WHERE post_id=%s "
                                f"ORDER BY observed_at DESC LIMIT 1", (pid,))
                if last is None or [last[k] for k in ENGAGEMENT] != eng:
                    self.q(f"INSERT INTO engagement_history (post_id, {', '.join(ENGAGEMENT)}) "
                           f"VALUES (%s,{','.join(['%s'] * len(ENGAGEMENT))})", (pid, *eng))

            if job:
                self.q("""INSERT INTO post_sources (post_id, job_id, search_query, query_type)
                          VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                       (pid, job["id"], job["query"], job["query_type"]))
            for topic_id, matched_by, terms in topic_matches:
                self.q("""INSERT INTO post_topics (post_id, topic_id, matched_by, matched_terms)
                          VALUES (%s,%s,%s,%s) ON CONFLICT (post_id, topic_id) DO UPDATE
                          SET matched_terms = (SELECT array_agg(DISTINCT x) FROM
                              unnest(post_topics.matched_terms || EXCLUDED.matched_terms) x)""",
                       (pid, topic_id, matched_by, list(terms)))
            for m in post.media:
                policy = "url_only" if m.extra.get("no_download") else media_policy(post.platform, m.kind)
                self.q("""INSERT INTO media (post_id, kind, source_url, width, height, duration_s, fps,
                                             file_format, declared_size, download_policy, status, extra)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                          ON CONFLICT (post_id, md5(source_url)) DO NOTHING""",
                       (pid, m.kind, m.source_url, m.width, m.height, m.duration_s, m.fps, m.file_format,
                        m.declared_size, policy, "pending" if policy == "download" else "url_only", J(m.extra)))
        return pid, is_new

    def known_post_ids(self, platform, post_ids):
        if not post_ids:
            return set()
        rows = self.q("SELECT post_id FROM posts WHERE platform=%s AND post_id = ANY(%s)", (platform, list(post_ids)))
        return {r["post_id"] for r in rows}

    def find_duplicates(self, content_hash, exclude_id):
        if not content_hash:
            return []
        return [r["id"] for r in self.q("SELECT id FROM posts WHERE content_hash=%s AND id<>%s LIMIT 20",
                                        (content_hash, exclude_id))]

    def save_analysis(self, post_db_id, analyzer, result):
        self.q("""INSERT INTO analysis (post_id, analyzer, result) VALUES (%s,%s,%s)
                  ON CONFLICT (post_id, analyzer) DO UPDATE SET result=EXCLUDED.result, created_at=now()""",
               (post_db_id, analyzer, J(result)))

    # ---------------------------------------------------------------- health & logs
    def log_event(self, platform, job_id, level, event, message=None, details=None):
        try:
            self.q("""INSERT INTO collection_log (platform, job_id, level, event, message, details)
                      VALUES (%s,%s,%s,%s,%s,%s)""",
                   (platform, job_id, level, event, (message or "")[:4000], J(details) if details else None))
        except psycopg.Error as e:
            log.error("could not write collection_log: %s", e)

    def health(self, platform, status=None, *, pid=None, success=False, error=None, access_note=None):
        self.q("""INSERT INTO platform_health (platform, status) VALUES (%s, 'starting')
                  ON CONFLICT (platform) DO NOTHING""", (platform,))
        self.q("""UPDATE platform_health SET
                    status = COALESCE(%s::text, platform_health.status),
                    worker_pid = COALESCE(%s::int, platform_health.worker_pid),
                    heartbeat_at = now(),
                    last_success_at = CASE WHEN %s::boolean THEN now() ELSE platform_health.last_success_at END,
                    last_error_at = CASE WHEN %s::text IS NOT NULL THEN now() ELSE platform_health.last_error_at END,
                    last_error = COALESCE(%s::text, platform_health.last_error),
                    consecutive_failures = CASE WHEN %s::boolean THEN 0 WHEN %s::text IS NOT NULL
                        THEN platform_health.consecutive_failures + 1 ELSE platform_health.consecutive_failures END,
                    access_note = COALESCE(%s::text, platform_health.access_note)
                  WHERE platform = %s""",
               (status, pid, success, error, error, success, error, access_note, platform))
