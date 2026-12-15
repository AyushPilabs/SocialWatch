"""Sends newly collected posts to Pi-Lens (its Mechanism 5) through POST /api/v1/ingest.

Turned on by [pilens_push] enabled = true in config.toml. The Pi-Lens address and API key come from
the environment or from the git-ignored .env file next to config.toml:

    PILENS_URL=https://pi-lens.pi-labs.ai
    PILENS_API_KEY=pl_...            (a key made by an admin account in Pi-Lens -> Settings -> API access)

How it works:
  * state/pilens_push.json holds the id of the last post handed over. Each run sends the posts after it,
    oldest first, in batches of [pilens_push] batch_size (Pi-Lens takes at most 100 per batch).
  * On the very first run, with send_history = false, the cursor starts at the newest post: only posts
    collected from then on are sent. With send_history = true every stored post is sent once.
  * Platforms Pi-Lens does not take (youtube, snapchat, mastodon) are skipped, not sent.
  * The cursor moves only after Pi-Lens has answered 200. When Pi-Lens is off (503), unreachable,
    or refuses the key (401/403), nothing is lost: the same posts are tried again next run.
  * Pi-Lens itself ignores a post it already has (it counts it as a duplicate), so sending one twice is harmless.

Run by the supervisor's export loop (every 10 minutes); can be run by hand with
    python -m socialwatch pilens-push            (send what is due now)
    python -m socialwatch pilens-push --dry-run  (show what would be sent, send nothing)
"""
import json
import logging
import os
import urllib.error
import urllib.request

from .storage import atomic_write_bytes

log = logging.getLogger(__name__)

SUPPORTED = ("instagram", "telegram", "twitter", "x", "facebook")
MAX_TEXT = 20000
STATE_FILE = "pilens_push.json"

POSTS_SQL = """
SELECT p.id, p.platform, p.post_url, p.title, p.text, p.published_at, p.first_collected_at,
       p.likes, p.views, p.plays, p.shares, p.reposts, p.comments,
       a.username, a.display_name, a.author_key,
       m.kind AS media_kind, m.source_url AS media_url,
       k.keyword
FROM posts p
LEFT JOIN authors a ON a.id = p.author_id
LEFT JOIN LATERAL (
    SELECT kind, source_url FROM media
    WHERE post_id = p.id AND kind IN ('video', 'image', 'thumbnail')
    ORDER BY CASE kind WHEN 'video' THEN 0 WHEN 'image' THEN 1 ELSE 2 END, id
    LIMIT 1) m ON true
LEFT JOIN LATERAL (
    SELECT COALESCE(pt.matched_terms[1], t.subcategory) AS keyword
    FROM post_topics pt JOIN topics t ON t.id = pt.topic_id
    WHERE pt.post_id = p.id
    ORDER BY (pt.matched_by = 'search') DESC, pt.topic_id
    LIMIT 1) k ON true
WHERE p.id > %s
ORDER BY p.id
LIMIT %s
"""


class PushError(Exception):
    """Pi-Lens could not take the batch now; the cursor is not moved."""


def read_env_file(path):
    """KEY=value lines of a .env file (no shell expansion). Missing file -> {}."""
    out = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.lower().startswith("export "):
            key = key[7:].strip()
        out[key] = value.strip().strip('"').strip("'")
    return out


def settings(cfg):
    """(url, key) from the environment first, then .env beside config.toml."""
    env = read_env_file(cfg.root / ".env")
    url = os.environ.get("PILENS_URL") or env.get("PILENS_URL") or ""
    key = os.environ.get("PILENS_API_KEY") or env.get("PILENS_API_KEY") or ""
    return url.strip().rstrip("/"), key.strip()


def _count(*values):
    for v in values:
        if v is not None:
            try:
                return max(0, int(v))
            except (TypeError, ValueError):
                continue
    return None


def _iso(value):
    return value.isoformat() if value is not None else None


def to_pilens(row):
    """One socialwatch post row -> one Pi-Lens ingest item, or None when Pi-Lens cannot take it."""
    platform = (row.get("platform") or "").lower()
    url = row.get("post_url")
    if platform not in SUPPORTED or not url:
        return None
    parts = [s.strip() for s in (row.get("title"), row.get("text")) if s and s.strip()]
    if len(parts) == 2 and parts[1].startswith(parts[0]):
        parts = parts[1:]                       # title is often just the start of the caption
    text = "\n\n".join(parts)[:MAX_TEXT]
    author = row.get("username") or row.get("display_name") or row.get("author_key") or ""
    item = {
        "platform": platform,
        "url": url,
        "text": text,
        "author": author.lstrip("@")[:200],
        "like_count": _count(row.get("likes")),
        "retweet_count": _count(row.get("shares"), row.get("reposts")),
        "reply_count": _count(row.get("comments")),
        "view_count": _count(row.get("views"), row.get("plays")),
        "posted_at": _iso(row.get("published_at") or row.get("first_collected_at")),
    }
    if row.get("media_url"):
        item["media_type"] = "video" if row.get("media_kind") == "video" else "image"
        item["media_url"] = row["media_url"]
    if row.get("keyword"):
        item["discovered_via_keyword"] = row["keyword"][:200]
    return {k: v for k, v in item.items() if v is not None}


def send(url, key, items, timeout=60):
    """POSTs one batch; returns Pi-Lens's answer. Raises PushError when it should be retried later."""
    body = json.dumps({"posts": items}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url + "/api/v1/ingest", data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key,
        "User-Agent": "socialwatch-pilens-push"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8") or "{}").get("error") or ""
        except Exception:
            detail = ""
        if e.code == 400:
            # The batch as a whole was refused (not one post): retrying the same batch cannot help.
            log.error("Pi-Lens refused a batch (400): %s - skipping it", detail)
            return {"error": detail, "added": 0, "duplicates": 0, "rejected_count": len(items)}
        hint = {401: "the API key is wrong or was revoked",
                403: "the API key must belong to an admin account",
                429: "too many requests; will try again later",
                503: "Mechanism 5 is switched off in Pi-Lens"}.get(e.code, "")
        raise PushError(f"HTTP {e.code} {detail or hint}".strip()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PushError(f"cannot reach Pi-Lens: {getattr(e, 'reason', e)}") from None


class Pusher:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self.state_path = cfg.path("state_dir") / STATE_FILE
        self.batch_size = max(1, min(100, int(cfg.get("pilens_push", "batch_size", default=25))))
        self.max_batches = max(1, int(cfg.get("pilens_push", "max_batches_per_run", default=40)))
        self.send_history = bool(cfg.get("pilens_push", "send_history", default=False))

    def load_cursor(self):
        try:
            return int(json.loads(self.state_path.read_text(encoding="utf-8"))["last_id"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save_cursor(self, last_id, totals):
        state = {"last_id": last_id, **totals}
        atomic_write_bytes(self.state_path, json.dumps(state, indent=2).encode("utf-8"))

    def run(self, dry_run=False):
        """Sends what is due. Returns a summary dict (also logged)."""
        url, key = settings(self.cfg)
        if not url or not key:
            msg = "PILENS_URL or PILENS_API_KEY is not set (put them in .env beside config.toml)"
            log.warning("pilens push: %s", msg)
            return {"error": msg}
        cursor = self.load_cursor()
        if cursor is None:
            if self.send_history:
                cursor = 0
            else:
                newest = self.db.one("SELECT COALESCE(max(id), 0) AS n FROM posts")["n"]
                cursor = int(newest)
                if not dry_run:
                    self.save_cursor(cursor, {"note": "started here: only posts collected after this are sent"})
                log.info("pilens push: first run, starting after post id %s (send_history=false)", cursor)
        totals = {"sent": 0, "added": 0, "duplicates": 0, "rejected": 0, "skipped_platform": 0}
        for _ in range(self.max_batches):
            rows = self.db.q(POSTS_SQL, (cursor, self.batch_size))
            if not rows:
                break
            items = [i for i in (to_pilens(r) for r in rows) if i]
            totals["skipped_platform"] += len(rows) - len(items)
            last = rows[-1]["id"]
            if dry_run:
                for i in items:
                    print(json.dumps(i, ensure_ascii=False, default=str)[:300])
                totals["sent"] += len(items)
                cursor = last
                continue
            if items:
                answer = send(url, key, items)          # PushError -> stop; cursor stays where it was
                totals["sent"] += len(items)
                totals["added"] += int(answer.get("added") or 0)
                totals["duplicates"] += int(answer.get("duplicates") or 0)
                totals["rejected"] += int(answer.get("rejected_count") or 0)
                for r in (answer.get("rejected") or [])[:5]:
                    log.warning("pilens push: rejected %s: %s", r.get("url"), r.get("reason"))
            cursor = last
            self.save_cursor(cursor, {})
        log.info("pilens push: %s (cursor %s)", totals, cursor)
        return {**totals, "cursor": cursor}


def push_due(cfg, db):
    """Called by the supervisor's export loop. Never raises: Pi-Lens being down must not stop exports."""
    if not cfg.get("pilens_push", "enabled", default=False):
        return None
    try:
        return Pusher(cfg, db).run()
    except PushError as e:
        log.warning("pilens push: not sent now, will retry: %s", e)
    except Exception as e:
        log.exception("pilens push failed: %s", e)
    return None
