"""Run one adapter against the live site without touching the database.

Usage: python tools/test_adapter.py <platform> <query> [query_type] [--enrich]
Prints a summary of what was collected and which fields were filled.
"""
import json
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from socialwatch import config  # noqa: E402
from socialwatch.adapters import get_adapter  # noqa: E402
from socialwatch.browser import Browser  # noqa: E402


class Ctx:
    checkpoint = {}
    backfill_pages = 1

    def is_known(self, ids):
        return set()


def main():
    platform, query = sys.argv[1], sys.argv[2]
    qtype = sys.argv[3] if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else \
        {"youtube": "keyword", "telegram": "channel", "access_monitor": "probe"}.get(platform, "hashtag")
    cfg = config.load()
    cfg.raw["collection"]["enrich_details"] = "--enrich" in sys.argv
    cfg.raw["browser"]["min_delay_s"] = 2
    b = Browser(platform + "_test", cfg)
    a = get_adapter(platform, cfg, b)
    job = {"id": 0, "query": query, "query_type": qtype}
    posts, other = [], []
    try:
        for x in a.collect(job, Ctx()):
            (posts if not isinstance(x, dict) else other).append(x)
            if len(posts) >= 60:
                break
    finally:
        b.close()
    print(f"posts: {len(posts)}   control messages: {json.dumps(other, default=str)[:600]}")
    if posts:
        fields = {}
        for p in posts:
            for k, v in asdict(p).items():
                if v not in (None, [], {}, ""):
                    fields[k] = fields.get(k, 0) + 1
        print("field fill counts:", fields)
        p = asdict(posts[0])
        p.pop("raw", None)
        print(json.dumps(p, indent=1, default=str, ensure_ascii=False)[:3000])


if __name__ == "__main__":
    main()
