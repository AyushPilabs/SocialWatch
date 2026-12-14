"""Bulk-import a Keyword,Hashtag CSV (e.g. instagram_100k_keywords.csv) as socialwatch topics.

Groups rows that differ only by a known trailing suffix (News/Update/Alert/.../Watch)
into one topic per stem: category = stem's first word (e.g. "Delhi", "India"),
subcategory = the rest (e.g. "Heritage"). All 30 variants per stem are kept as
keywords/hashtags for classification; config.toml's max_queries_per_topic still caps
how many of them become actual search jobs (politeness, unchanged).

Usage:  python tools/import_csv_topics.py instagram_100k_keywords.csv
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from socialwatch import config
from socialwatch.db import DB

SUFFIXES = sorted([
    "News", "Update", "Alert", "Breaking", "Report", "Raid", "Arrest", "Seized", "Exposed",
    "Investigation", "Crisis", "Live", "Viral", "Video", "Warning", "Incident", "Operation",
    "Ban", "Action", "Latest", "Case", "Today", "Issue", "Threat", "Analysis", "Ground Report",
    "Fact", "Truth", "Scandal", "Watch",
], key=len, reverse=True)


def stem_of(keyword):
    for s in SUFFIXES:
        if keyword.endswith(" " + s):
            return keyword[: -(len(s) + 1)]
    return keyword


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "instagram_100k_keywords.csv")
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    groups = defaultdict(lambda: {"keywords": [], "hashtags": []})
    for r in rows:
        kw, tag = r["Keyword"].strip(), r["Hashtag"].strip()
        stem = stem_of(kw)
        words = stem.split(" ", 1)
        category, subcategory = words[0], (words[1] if len(words) > 1 else words[0])
        g = groups[(category, subcategory)]
        if kw not in g["keywords"]:
            g["keywords"].append(kw)
        if tag and tag.lstrip("#") not in g["hashtags"]:
            g["hashtags"].append(tag.lstrip("#"))

    cfg = config.load()
    db = DB(cfg.dsn)
    for (category, subcategory), g in groups.items():
        db.upsert_topic(category, subcategory, g["keywords"], g["hashtags"])
    n = db.sync_jobs(cfg)
    print(f"{len(rows)} rows -> {len(groups)} topics upserted; {n} new jobs created")


if __name__ == "__main__":
    main()
