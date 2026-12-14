"""Per-platform collection worker: runs forever, one process per platform.

Loop: pick due jobs -> collect -> save each post immediately -> save checkpoint ->
schedule next run. Failures are classified (see errors.py):
  transient       -> retried in-run with exponential backoff + jitter, then the job
                     backs off (doubling, capped at the job interval)
  blocked         -> job paused for `blocked_recheck_s`; never retried quickly
  layout_changed  -> job re-checked after `layout_changed_recheck_s`
A failing job never stops other jobs; a crashing worker is restarted by the
supervisor and resumes from the saved checkpoints.
"""
import logging
import os
import random
import time
import traceback

import psycopg

from . import analysis, storage
from .adapters import get_adapter
from .browser import Browser
from .classify import Classifier
from .db import DB
from .errors import AccessBlocked, LayoutChanged, TransientError
from .exports import query_post

log = logging.getLogger(__name__)


class JobCtx:
    def __init__(self, db, platform, job, backfill_pages):
        self.db = db
        self.platform = platform
        self.checkpoint = dict(job["checkpoint"] or {})
        self.backfill_pages = backfill_pages

    def is_known(self, ids):
        return self.db.known_post_ids(self.platform, ids)

    def lacking(self, ids, extracted_key):
        """Known posts whose `extracted` lacks a key (e.g. detail page failed earlier)."""
        if not ids:
            return set()
        rows = self.db.q("SELECT post_id FROM posts WHERE platform=%s AND post_id = ANY(%s) "
                         "AND NOT (extracted ? %s)", (self.platform, list(ids), extracted_key))
        return {r["post_id"] for r in rows}


class Worker:
    def __init__(self, platform, cfg):
        self.platform = platform
        self.cfg = cfg
        self.db = DB(cfg.dsn)
        self.data_dir = cfg.path("data_dir")
        self.browser = Browser(platform, cfg) if platform != "telegram" else None
        self.adapter = get_adapter(platform, cfg, self.browser)
        c = cfg.get("collection", default={})
        self.max_retries = int(c.get("max_retries", 3))
        self.backoff_base = float(c.get("backoff_base_s", 5))
        self.blocked_recheck = int(c.get("blocked_recheck_s", 21600))
        self.layout_recheck = int(c.get("layout_changed_recheck_s", 3600))
        self.backfill_pages = int(c.get("backfill_pages_per_run", 3))
        self.url_only = cfg.get("media", "url_only_kinds", default={}) or {}
        self.download_media = cfg.get("media", "download", default=True)
        self._topics_loaded = 0
        self._last_beat = 0.0
        self.classifier = None

    def media_policy(self, platform, kind):
        if not self.download_media or kind in self.url_only.get(platform, []):
            return "url_only"
        return "download"

    def refresh_topics(self):
        if time.time() - self._topics_loaded > 300 or self.classifier is None:
            self.classifier = Classifier(self.db.topics())
            self._topics_loaded = time.time()

    # ------------------------------------------------------------------ main loop
    def run_forever(self):
        self.db.reset_running(self.platform)
        self.db.health(self.platform, "starting", pid=os.getpid())
        log.info("[%s] worker started (pid %s)", self.platform, os.getpid())
        try:
            while True:
                try:
                    self.db.ensure()
                    self.refresh_topics()
                    jobs = self.db.due_jobs(self.platform)
                    for job in jobs:
                        self.run_job(job)
                        self.db.health(self.platform, pid=os.getpid())
                    wait = self.db.next_due_in(self.platform)
                    self.db.health(self.platform, pid=os.getpid())
                    time.sleep(min(30.0, wait if wait is not None else 30.0) if not jobs else 1)
                except psycopg.OperationalError as e:
                    log.error("[%s] database unavailable: %s; retrying in 15s", self.platform, e)
                    time.sleep(15)
        finally:
            if self.browser:
                self.browser.close()

    def run_job(self, job):
        jid, q = job["id"], job["query"]
        self.db.q("UPDATE jobs SET status='running', last_run_at=now() WHERE id=%s", (jid,))
        ctx = JobCtx(self.db, self.platform, job, self.backfill_pages)
        stats = {"new": 0, "updated": 0}
        partial = None
        attempt = 0
        while True:
            try:
                for item in self.adapter.collect(job, ctx):
                    if isinstance(item, dict):
                        if "checkpoint" in item:
                            ctx.checkpoint = item["checkpoint"]
                            self.db.save_checkpoint(jid, ctx.checkpoint)
                        if "access_result" in item:
                            self.record_access(item["access_result"])
                        if "health" in item:   # partial restriction reported by an adapter
                            st, note = item["health"]
                            partial = st
                            self.db.health(self.platform, st, error=note, access_note=note)
                            self.db.log_event(self.platform, jid, "warning", "partial_block", note)
                        continue
                    is_new = self.save(item, job)
                    stats["new" if is_new else "updated"] += 1
                    if time.time() - self._last_beat > 30:   # long jobs still report liveness
                        self.db.health(self.platform, pid=os.getpid())
                        self._last_beat = time.time()
                break
            except TransientError as e:
                attempt += 1
                if attempt > self.max_retries:
                    nf = job["consecutive_failures"] + 1
                    backoff = min(job["interval_s"], self.backoff_base * 60 * 2 ** min(nf, 6))
                    self.fail(job, "backoff", e, backoff)
                    return
                delay = self.backoff_base * 2 ** (attempt - 1) * (1 + random.random() * 0.3)
                log.warning("[%s] job %s %r transient error (%s), retry %d/%d in %.0fs",
                            self.platform, jid, q, e, attempt, self.max_retries, delay)
                self.db.log_event(self.platform, jid, "warning", "transient", str(e), {"attempt": attempt})
                time.sleep(delay)
            except AccessBlocked as e:
                self.fail(job, "blocked", e, self.blocked_recheck)
                self.db.health(self.platform, "blocked", error=str(e)[:500], access_note=str(e)[:500])
                return
            except LayoutChanged as e:
                self.fail(job, "layout_changed", e, self.layout_recheck)
                self.db.health(self.platform, "degraded", error=f"layout changed: {e}"[:500])
                return
            except Exception as e:   # unknown bug: keep the worker alive, record full traceback
                self.fail(job, "error", e, min(job["interval_s"], 1800), tb=traceback.format_exc())
                return
        self.db.mark_job(jid, "ok", next_in_s=job["interval_s"], success=True)
        self.db.log_event(self.platform, jid, "info", "run_ok", f"{q}: {stats['new']} new, {stats['updated']} updated",
                          stats)
        self.db.health(self.platform, partial or "ok", success=True)
        log.info("[%s] job %s %r: %d new, %d updated", self.platform, jid, q, stats["new"], stats["updated"])

    def fail(self, job, status, exc, next_in, tb=None):
        msg = f"{type(exc).__name__}: {exc}"
        log.error("[%s] job %s %r -> %s: %s", self.platform, job["id"], job["query"], status, msg)
        self.db.mark_job(job["id"], status, next_in_s=next_in, error=msg[:2000], failed=True)
        self.db.log_event(self.platform, job["id"], "error", getattr(exc, "event", "error"), msg,
                          {"traceback": tb} if tb else None)
        if status in ("backoff", "error"):
            self.db.health(self.platform, "degraded", error=msg[:500])

    def record_access(self, r):
        status = {"visible": "accessible_no_collector", "blocked": "blocked", "login_required": "blocked",
                  "unreachable": "down", "no_content": "blocked"}.get(r["status"], r["status"])
        self.db.health(r["target"], status, access_note=f"{r['status']}: {r.get('note')}"[:1000],
                       error=None if r["status"] == "visible" else r.get("note"))
        self.db.log_event(r["target"], None, "info", f"access_{r['status']}", r.get("note"), r)

    # ------------------------------------------------------------------ save one post
    def save(self, post, job):
        post.finalize()
        # Adapters send already-stored posts back with only fresh engagement numbers
        # (no title/text/raw). Those must not replace the stored analysis or files.
        refresh_only = not post.title and not post.text and post.raw is None
        matches = self.classifier.match(post, job)
        topics = [self.classifier.topic(tid) for tid, _, _ in matches]
        topics = [t for t in topics if t]
        rel_dir = storage.primary_dir(self.data_dir, post, topics)
        db_id, is_new = self.db.save_post(post, job, matches, rel_dir, self.media_policy)
        if is_new or not refresh_only:
            dups = self.db.find_duplicates(post.content_hash, db_id)
            result = analysis.analyze(post, matches, self.classifier.topic, dups)
            if post.language is None and result["language"]:
                self.db.q("UPDATE posts SET language=%s, extracted = extracted || '{\"language_source\":\"detected\"}' "
                          "WHERE id=%s AND language IS NULL", (result["language"], db_id))
            self.db.save_analysis(db_id, analysis.ANALYZER, result)
        try:
            row = query_post(self.db, db_id)
            primary = storage.write_post_files(self.data_dir, row)
            if primary != row.get("storage_dir"):
                self.db.q("UPDATE posts SET storage_dir=%s WHERE id=%s", (primary, db_id))
        except OSError as e:   # DB already has the post; file mirror failure is logged, not fatal
            self.db.log_event(self.platform, job["id"], "error", "storage_error", str(e), {"post_id": post.post_id})
        return is_new


def main(platform, cfg):
    Worker(platform, cfg).run_forever()
