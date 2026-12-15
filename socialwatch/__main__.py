"""socialwatch command line.

  python -m socialwatch init                      create tables, seed topics from config.toml, create jobs
  python -m socialwatch add-topic CATEGORY SUB --keywords "a,b" --hashtags "x,y" [--telegram "chan1,chan2"]
                                                  [--instagram "acct1,acct2"] [--facebook "page1,page2"]
  python -m socialwatch topics | jobs | status
  python -m socialwatch run                       supervisor: all workers + media + scheduled exports (runs forever)
  python -m socialwatch worker PLATFORM           a single platform worker (the supervisor starts these)
  python -m socialwatch media-worker
  python -m socialwatch run-once PLATFORM [--query Q]   run due/selected jobs once and exit (testing)
  python -m socialwatch export --format csv --from 2026-12-01 --to 2026-12-31 [--platform youtube]
                               [--category Politics] [--subcategory BJP] [--keyword ...] [--hashtag ...] [-o file]
  python -m socialwatch rebuild-files             rewrite all per-post JSON files from the database
  python -m socialwatch export-due                daily/weekly/monthly exports + backup that are due
  python -m socialwatch backup
  python -m socialwatch dashboard [--port 8765]
  python -m socialwatch login instagram|x|facebook [--wait 900] [--manual]   one-time visible login window
  python -m socialwatch import-cookies instagram cookies.txt   use the owner's own session (only that site's cookies)
  python -m socialwatch csv-import [--force-release]   scan [[csv_import.files]] now, show queued/released counts
                                                  (the supervisor already does this on its own every export_loop
                                                  tick; --force-release bypasses the once-a-day cap, for testing)
"""
import argparse
import datetime as dt
import logging
import logging.handlers
import sys

from . import config


def setup_logging(cfg, name):
    log_dir = cfg.path("logs_dir")
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(log_dir / f"{name}.log", maxBytes=20_000_000, backupCount=10,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [fh, sh]
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("snscrape").setLevel(logging.WARNING)


def _csv(s):
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _date(s):
    return dt.datetime.combine(dt.date.fromisoformat(s), dt.time(), dt.timezone.utc) if s else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="socialwatch")
    ap.add_argument("--config")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    a = sp.add_parser("add-topic")
    a.add_argument("category"); a.add_argument("subcategory")
    a.add_argument("--keywords", default=""); a.add_argument("--hashtags", default="")
    a.add_argument("--telegram", default="")
    a.add_argument("--instagram", default="", help="public Instagram accounts to follow")
    a.add_argument("--facebook", default="", help="public Facebook pages to follow")
    sp.add_parser("topics"); sp.add_parser("jobs"); sp.add_parser("status")
    sp.add_parser("run")
    w = sp.add_parser("worker"); w.add_argument("platform")
    sp.add_parser("media-worker")
    o = sp.add_parser("run-once"); o.add_argument("platform"); o.add_argument("--query")
    e = sp.add_parser("export")
    e.add_argument("--format", choices=["jsonl", "json", "csv", "xlsx", "platform_json"], default="csv")
    e.add_argument("--from", dest="start"); e.add_argument("--to", dest="end", help="exclusive")
    for f in ("platform", "category", "subcategory", "keyword", "hashtag"):
        e.add_argument(f"--{f}")
    e.add_argument("-o", "--output")
    sp.add_parser("export-due"); sp.add_parser("backup")
    sp.add_parser("rebuild-files", help="rewrite every post's JSON files from the database (platform structure)")
    d = sp.add_parser("dashboard"); d.add_argument("--port", type=int, default=8765)
    lg = sp.add_parser("login"); lg.add_argument("platform"); lg.add_argument("--wait", type=int, default=900)
    lg.add_argument("--manual", action="store_true")
    ic = sp.add_parser("import-cookies"); ic.add_argument("platform"); ic.add_argument("file")
    ci = sp.add_parser("csv-import"); ci.add_argument("--force-release", action="store_true")
    pp = sp.add_parser("pilens-push", help="send new posts to Pi-Lens now (see socialwatch/pilens_push.py)")
    pp.add_argument("--dry-run", action="store_true", help="print what would be sent; send nothing")
    args = ap.parse_args(argv)

    cfg = config.load(args.config)
    log_name = {"worker": f"worker-{getattr(args, 'platform', '')}", "media-worker": "media", "run": "supervisor"}.get(
        args.cmd, "cli")
    setup_logging(cfg, log_name)

    if args.cmd == "run":
        from .supervisor import run
        return run(cfg)
    if args.cmd == "worker":
        from .worker import main as wm
        return wm(args.platform, cfg)
    if args.cmd == "media-worker":
        from .media import main as mm
        return mm(cfg)
    if args.cmd == "import-cookies":
        from .login import import_cookies
        return import_cookies(cfg, args.platform, args.file)
    if args.cmd == "login":
        from .login import login
        return login(cfg, args.platform, args.wait, args.manual)
    if args.cmd == "dashboard":
        from .dashboard import serve
        return serve(cfg, args.port)

    from .db import DB
    db = DB(cfg.dsn)
    if args.cmd == "init":
        db.migrate()
        for t in cfg.get("topics", default=[]):
            db.upsert_topic(t["category"], t["subcategory"], t.get("keywords", []), t.get("hashtags", []),
                            t.get("telegram_channels", []), t.get("instagram_accounts", []),
                            t.get("facebook_pages", []))
        n = db.sync_jobs(cfg)
        print(f"schema ready; {len(db.topics())} topics; {n} new jobs")
    elif args.cmd == "add-topic":
        tid = db.upsert_topic(args.category, args.subcategory, _csv(args.keywords), _csv(args.hashtags),
                              _csv(args.telegram), _csv(args.instagram), _csv(args.facebook))
        n = db.sync_jobs(cfg)
        print(f"topic {tid} saved; {n} new jobs created (collection starts on the next worker cycle)")
    elif args.cmd == "topics":
        for t in db.topics():
            print(f"{t['id']:>3} {t['category']}/{t['subcategory']}  kw={t['keywords']} #={t['hashtags']} "
                  f"tg={t['telegram_channels']} ig={t['instagram_accounts']} fb={t['facebook_pages']}")
    elif args.cmd == "jobs":
        for j in db.q("SELECT * FROM jobs ORDER BY platform, id"):
            print(f"{j['id']:>4} {j['platform']:<15} {j['query_type']:<8} {j['query'][:30]:<30} {j['status']:<15} "
                  f"next={j['next_run_at']:%m-%d %H:%M} fails={j['consecutive_failures']} {(j['last_error'] or '')[:60]}")
    elif args.cmd == "status":
        for h in db.q("SELECT * FROM platform_health ORDER BY platform"):
            print(f"{h['platform']:<15} {h['status']:<24} heartbeat={h['heartbeat_at'] and h['heartbeat_at'].strftime('%m-%d %H:%M:%S')} "
                  f"fails={h['consecutive_failures']} {(h['access_note'] or h['last_error'] or '')[:90]}")
        r = db.one("SELECT count(*) n, count(*) FILTER (WHERE first_collected_at > now() - interval '24 hours') d FROM posts")
        m = db.q("SELECT status, count(*) n FROM media GROUP BY 1 ORDER BY 1")
        print(f"posts: {r['n']} total, {r['d']} in last 24h; media: " + ", ".join(f"{x['status']}={x['n']}" for x in m))
    elif args.cmd == "run-once":
        from .worker import Worker
        wk = Worker(args.platform, cfg)
        wk.refresh_topics()
        jobs = db.q("SELECT * FROM jobs WHERE platform=%s AND enabled" + (" AND query=%s" if args.query else ""),
                    (args.platform, args.query) if args.query else (args.platform,))
        try:
            for j in jobs:
                wk.run_job(j)
        finally:
            if wk.browser:
                wk.browser.close()
    elif args.cmd == "export":
        from .exports import EXTENSIONS, FORMATS, query_posts
        from .storage import atomic_write_bytes
        rows = query_posts(db, start=_date(args.start), end=_date(args.end), platform=args.platform,
                           category=args.category, subcategory=args.subcategory, keyword=args.keyword,
                           hashtag=args.hashtag)
        out = args.output or str(cfg.path("exports_dir") / "adhoc" /
                                 f"export-{dt.datetime.now():%Y%m%d-%H%M%S}.{EXTENSIONS.get(args.format, args.format)}")
        atomic_write_bytes(out, FORMATS[args.format](rows))
        print(f"{len(rows)} posts -> {out}")
    elif args.cmd == "rebuild-files":
        from .rebuild import rebuild
        rebuild(cfg, db)
    elif args.cmd == "export-due":
        from .exports import Exporter
        for kind, res in Exporter(cfg, db).run_due():
            print(kind, res)
    elif args.cmd == "backup":
        from .exports import Exporter
        print(Exporter(cfg, db).backup(dt.datetime.now().strftime("%Y%m%d-%H%M%S")))
    elif args.cmd == "csv-import":
        from . import csv_topics
        n = csv_topics.scan_and_queue(cfg, db)
        released = csv_topics.release_due_batch(cfg, db, force=args.force_release)
        queued = db.one("SELECT count(*) n FROM topics WHERE jobs_released_at IS NULL")["n"]
        active = db.one("SELECT count(*) n FROM topics WHERE jobs_released_at IS NOT NULL")["n"]
        print(f"scanned {n} CSV rows; released {released} topics this run; "
              f"{queued} topics still queued, {active} active (includes non-CSV topics)")
    elif args.cmd == "pilens-push":
        from .pilens_push import Pusher, PushError
        try:
            print(Pusher(cfg, db).run(dry_run=args.dry_run))
        except PushError as e:
            print(f"not sent: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
