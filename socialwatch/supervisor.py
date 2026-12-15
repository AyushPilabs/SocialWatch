"""Supervisor: starts one worker process per enabled platform plus the media
downloader, restarts any process that exits, and runs the export scheduler.

A crash in one platform's process never affects the others. Restart delay grows
(5s, 10s, ... up to 5 min) if a worker keeps crashing, and resets once it has run
for 10 minutes. Only one supervisor can run at a time (state/supervisor.lock).
"""
import datetime as dt
import logging
import subprocess
import sys
import threading
import time

from filelock import FileLock, Timeout

from . import csv_topics, pilens_push
from .db import DB
from .exports import Exporter

log = logging.getLogger(__name__)
COLLECTORS = ["youtube", "telegram", "snapchat", "mastodon", "instagram", "facebook", "access_monitor"]


class Child:
    def __init__(self, name, args, log_dir):
        self.name, self.args, self.log_dir = name, args, log_dir
        self.proc = None
        self.started = 0.0
        self.delay = 5.0
        self.next_start = 0.0
        self.restarts = 0

    def start(self):
        out = open(self.log_dir / f"{self.name}.out.log", "ab")
        self.proc = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "socialwatch", *self.args],
                                     stdout=out, stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out.close()
        self.started = time.time()
        log.info("started %s (pid %s)", self.name, self.proc.pid)

    def check(self):
        now = time.time()
        if self.proc is None:
            if now >= self.next_start:
                self.start()
            return
        code = self.proc.poll()
        if code is None:
            if now - self.started > 600:
                self.delay = 5.0
            return
        self.restarts += 1
        log.error("%s exited with code %s; restarting in %.0fs (restart #%d)", self.name, code, self.delay,
                  self.restarts)
        self.proc = None
        self.next_start = now + self.delay
        self.delay = min(300.0, self.delay * 2)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def export_loop(cfg, stop):
    db = None
    while not stop.is_set():
        try:
            db = db or DB(cfg.dsn)
            db.ensure()
            for kind, res in Exporter(cfg, db).run_due():
                log.info("export %s -> %s", kind, res)
            if cfg.get("csv_import", "enabled", default=False):
                csv_topics.scan_and_queue(cfg, db)
                csv_topics.release_due_batch(cfg, db)
            pilens_push.push_due(cfg, db)   # Pi-Lens Mechanism 5; never raises
        except Exception as e:
            log.exception("export scheduler error: %s", e)
            db = None
        stop.wait(600)


def run(cfg):
    lock = FileLock(str(cfg.path("state_dir") / "supervisor.lock"))
    try:
        lock.acquire(timeout=1)
    except Timeout:
        log.error("another supervisor is already running (state/supervisor.lock); exiting")
        return 1
    log_dir = cfg.path("logs_dir")
    children = [Child(p, ["worker", p], log_dir) for p in COLLECTORS if cfg.platform(p).get("enabled")]
    if cfg.get("media", "download", default=True):
        children.append(Child("media", ["media-worker"], log_dir))
    stop = threading.Event()
    threading.Thread(target=export_loop, args=(cfg, stop), daemon=True, name="exports").start()
    log.info("supervisor running %d processes: %s", len(children), ", ".join(c.name for c in children))
    try:
        while True:
            for c in children:
                c.check()
            time.sleep(5)
    except KeyboardInterrupt:
        log.info("stopping (Ctrl+C)")
    finally:
        stop.set()
        for c in children:
            c.stop()
        lock.release()
        log.info("supervisor stopped at %s", dt.datetime.now().isoformat(timespec="seconds"))
    return 0
