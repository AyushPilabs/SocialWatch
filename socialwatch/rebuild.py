"""Rewrite derived files from the database (the source of truth). Never deletes anything.

1. Re-runs the baseline analysis for posts whose stored analysis has no text although the
   post has a title/text (earlier, an engagement-only refresh could overwrite it).
2. Rewrites every post's posts/ and metadata/ JSON in its platform's own structure.
3. Re-creates the daily and monthly exports already made, so they include the
   per-platform JSON files.
"""
import datetime as dt
import logging
from types import SimpleNamespace

from . import analysis, storage
from .exports import Exporter, query_post

log = logging.getLogger(__name__)


def repair_analysis(db):
    rows = db.q("""SELECT p.id, p.title, p.text, p.links, p.hashtags, p.mentions, p.content_hash
                   FROM posts p JOIN analysis a ON a.post_id = p.id AND a.analyzer = %s
                   WHERE coalesce((a.result->>'text_length')::int, 0) = 0
                     AND (coalesce(p.title, '') <> '' OR coalesce(p.text, '') <> '')""", (analysis.ANALYZER,))
    topics = {t["id"]: t for t in db.q("SELECT * FROM topics")}
    for r in rows:
        matches = [(m["topic_id"], m["matched_by"], m["matched_terms"] or [])
                   for m in db.q("SELECT * FROM post_topics WHERE post_id=%s ORDER BY topic_id", (r["id"],))]
        post = SimpleNamespace(title=r["title"], text=r["text"], links=r["links"], hashtags=r["hashtags"],
                               mentions=r["mentions"])
        dups = db.find_duplicates(r["content_hash"], r["id"])
        db.save_analysis(r["id"], analysis.ANALYZER, analysis.analyze(post, matches, topics.get, dups))
    return len(rows)


def rebuild(cfg, db):
    n = repair_analysis(db)
    print(f"analysis re-run for {n} posts whose stored analysis had lost its text")
    data_dir = cfg.path("data_dir")
    ids = [r["id"] for r in db.q("SELECT id FROM posts ORDER BY id")]
    done = errors = 0
    for i, pid in enumerate(ids, 1):
        try:
            row = query_post(db, pid)
            primary = storage.write_post_files(data_dir, row)
            if primary != row.get("storage_dir"):
                db.q("UPDATE posts SET storage_dir=%s WHERE id=%s", (primary, pid))
            done += 1
        except OSError as e:
            errors += 1
            log.error("could not write files for post %s: %s", pid, e)
        if i % 500 == 0:
            print(f"  {i}/{len(ids)} posts written", flush=True)
    print(f"post files rewritten in platform structure: {done} ({errors} errors)")
    ex = Exporter(cfg, db)
    days = [dt.date.fromisoformat(r["period"]) for r in db.q("SELECT period FROM export_runs WHERE kind='daily_jsonl'")]
    months = [r["period"] for r in db.q("SELECT period FROM export_runs WHERE kind='monthly'")]
    for d in days:
        ex.daily(d)
    for m in months:
        y, mo = map(int, m.split("-"))
        ex.monthly(y, mo)
    print(f"exports re-created with per-platform JSON: {len(days)} daily, {len(months)} monthly")
