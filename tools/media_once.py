"""Process pending media downloads once (up to N batches) and exit. For testing.
Usage: python tools/media_once.py [batches]"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from socialwatch import config  # noqa: E402
from socialwatch.media import MediaWorker  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
w = MediaWorker(config.load())
w.db.q("UPDATE media SET status='pending' WHERE status='downloading'")
for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 3):
    batch = w.claim(10)
    if not batch:
        break
    for m in batch:
        w.process(m)
for r in w.db.q("SELECT status, kind, count(*) n, sum(file_size) bytes FROM media GROUP BY 1,2 ORDER BY 1,2"):
    print(r)
