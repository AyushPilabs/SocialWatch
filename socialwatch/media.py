"""Media download worker.

* Downloads only media rows with download_policy='download' (YouTube video streams
  are url_only; see adapters/youtube.py).
* Streams to <file>.part; resumes an interrupted download with an HTTP Range
  request when the server supports it, otherwise restarts.
* Verifies: HTTP status, Content-Length (when given) equals bytes on disk, the
  file's magic bytes match an image/video type, size > 0 and under the limit.
  Records SHA-256, MIME type and image dimensions; then atomically renames.
* status='downloaded' is set only after all checks pass. A URL that is expired or
  forbidden (403/404/410) is marked 'expired', never retried in a loop.
"""
import datetime as dt
import hashlib
import logging
import os
import time
from pathlib import Path

import psycopg
import requests

from .db import DB
from .storage import safe

log = logging.getLogger(__name__)
CHUNK = 1 << 16
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"

MAGIC = [
    (b"\xff\xd8\xff", "image/jpeg", "jpg"), (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"GIF87a", "image/gif", "gif"), (b"GIF89a", "image/gif", "gif"),
    (b"\x1a\x45\xdf\xa3", "video/webm", "webm"),
]


def sniff(head):
    for sig, mime, ext in MAGIC:
        if head.startswith(sig):
            return mime, ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis"):
            return "image/avif", "avif"
        if brand in (b"heic", b"heix", b"mif1"):
            return "image/heic", "heic"
        return "video/mp4", "mp4"
    return None, None


def image_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None, None


class MediaWorker:
    def __init__(self, cfg):
        self.cfg = cfg
        self.db = DB(cfg.dsn)
        self.data_dir = cfg.path("data_dir")
        self.max_bytes = int(cfg.get("media", "max_file_mb", default=300)) * 1024 * 1024
        self.max_attempts = int(cfg.get("media", "max_attempts", default=5))
        self.session = requests.Session()
        self.session.headers["User-Agent"] = UA

    def claim(self, n=10):
        return self.db.q(
            """UPDATE media SET status='downloading', attempts=attempts+1
               WHERE id IN (SELECT m.id FROM media m WHERE m.status IN ('pending','failed_retry')
                            AND m.download_policy='download' AND m.next_attempt_at <= now()
                            ORDER BY m.id LIMIT %s FOR UPDATE SKIP LOCKED)
               RETURNING *""", (n,))

    def run_forever(self):
        # downloads interrupted by a crash are made pending again (their .part files are resumed)
        self.db.q("UPDATE media SET status='pending' WHERE status='downloading'")
        self.db.health("media", "ok", pid=os.getpid())
        log.info("media worker started")
        while True:
            try:
                self.db.ensure()
                batch = self.claim()
                for m in batch:
                    self.process(m)
                self.db.health("media", "ok", pid=os.getpid())
                if not batch:
                    time.sleep(20)
            except psycopg.OperationalError as e:
                log.error("database unavailable: %s", e)
                time.sleep(15)

    def target_path(self, m):
        post = self.db.one("SELECT platform, post_id, storage_dir FROM posts WHERE id=%s", (m["post_id"],))
        base = Path(self.data_dir) / (post["storage_dir"] or "_unsorted") / "media"
        stem = safe(f"{post['post_id'].replace('/', '_').replace(':', '_')}_{m['kind']}_{m['id']}")
        return base, stem

    def process(self, m):
        base, stem = self.target_path(m)
        base.mkdir(parents=True, exist_ok=True)
        part = base / f"{stem}.part"
        try:
            final, info = self.download(m["source_url"], part, base, stem)
        except PermissionError as e:   # 403/404/410: link expired or not permitted
            self.db.q("UPDATE media SET status='expired', last_error=%s WHERE id=%s", (str(e)[:500], m["id"]))
            return
        except (requests.ConnectionError, requests.Timeout) as e:
            # Network-level failure (offline, DNS, timeout): not the file's fault, so it does not
            # use up an attempt. Partial .part data is kept and resumed.
            self.db.q("""UPDATE media SET status='failed_retry', attempts=greatest(attempts-1, 0), last_error=%s,
                         next_attempt_at=now() + interval '2 minutes' WHERE id=%s""",
                      (f"network: {type(e).__name__}: {e}"[:500], m["id"]))
            return
        except Exception as e:
            retry = m["attempts"] < self.max_attempts
            delay = 60 * 2 ** m["attempts"]
            self.db.q("""UPDATE media SET status=%s, last_error=%s, next_attempt_at=now() + make_interval(secs => %s)
                         WHERE id=%s""", ("failed_retry" if retry else "failed", f"{type(e).__name__}: {e}"[:500],
                                          float(delay), m["id"]))
            log.warning("media %s failed (attempt %s): %s", m["id"], m["attempts"], e)
            return
        rel = str(final.relative_to(self.data_dir))
        self.db.q("""UPDATE media SET status='downloaded', local_path=%s, file_size=%s, sha256=%s, mime_type=%s,
                     file_format=COALESCE(file_format, %s), width=COALESCE(width, %s), height=COALESCE(height, %s),
                     downloaded_at=now(), last_error=NULL WHERE id=%s""",
                  (rel, info["size"], info["sha256"], info["mime"], info["ext"], info["width"], info["height"], m["id"]))
        self.refresh_post_files(m["post_id"])

    def refresh_post_files(self, post_db_id):
        """Rewrite the post's JSON files so their media list shows the verified download."""
        from .exports import query_post
        from .storage import write_post_files
        try:
            write_post_files(self.data_dir, query_post(self.db, post_db_id))
        except OSError as e:
            log.warning("could not refresh files of post %s: %s", post_db_id, e)

    def download(self, url, part, base, stem):
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        with self.session.get(url, headers=headers, stream=True, timeout=(15, 60)) as r:
            if r.status_code in (401, 403, 404, 410):
                raise PermissionError(f"HTTP {r.status_code}")
            if r.status_code == 416:      # range beyond end: .part is complete or corrupt; restart cleanly
                part.unlink(missing_ok=True)
                raise IOError("HTTP 416, restarting download")
            r.raise_for_status()
            resumed = r.status_code == 206
            if have and not resumed:
                have = 0                  # server ignored Range: start over
            total = r.headers.get("Content-Length")
            expected = (int(total) + have) if total and total.isdigit() else None
            if expected and expected > self.max_bytes:
                raise IOError(f"file too large ({expected} bytes)")
            with open(part, "ab" if resumed else "wb") as f:
                for chunk in r.iter_content(CHUNK):
                    f.write(chunk)
                    if f.tell() > self.max_bytes:
                        raise IOError("file exceeds size limit")
                f.flush()
                os.fsync(f.fileno())
        size = part.stat().st_size
        if size == 0:
            raise IOError("empty file")
        if expected is not None and size != expected:
            raise IOError(f"incomplete download: {size} of {expected} bytes")
        h = hashlib.sha256()
        with open(part, "rb") as f:
            head = f.read(64)
            f.seek(0)
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        mime, ext = sniff(head)
        if mime is None:
            part.unlink(missing_ok=True)
            raise IOError(f"downloaded data is not a recognised image/video (starts {head[:12]!r})")
        final = base / f"{stem}.{ext}"
        os.replace(part, final)
        w, hgt = image_size(final) if mime.startswith("image/") else (None, None)
        return final, {"size": size, "sha256": h.hexdigest(), "mime": mime, "ext": ext, "width": w, "height": hgt}


def main(cfg):
    MediaWorker(cfg).run_forever()
