"""Feasibility probe: load each platform's public search/hashtag page in a real
(headless) browser WITHOUT logging in, and report what is actually visible.

It does not log in, solve CAPTCHAs or try to evade anything. It just records
what an anonymous visitor sees.

Usage:  python tools/probe_platforms.py [keyword]
Writes: tools/probe_report.json
"""
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

KW = sys.argv[1] if len(sys.argv) > 1 else "Indian Army"
TAG = re.sub(r"\W+", "", KW).lower()
Q = urllib.parse.quote(KW)

TARGETS = {
    "youtube_search": f"https://www.youtube.com/results?search_query={Q}&sp=CAI%253D",
    "reddit_search_old": f"https://old.reddit.com/search?q={Q}&sort=new",
    "reddit_search_new": f"https://www.reddit.com/search/?q={Q}&sort=new",
    "telegram_channel_search": f"https://t.me/s/indianarmy_official?q={Q}",
    "x_search": f"https://x.com/search?q={Q}&f=live",
    "x_profile": "https://x.com/adgpi",
    "instagram_hashtag": f"https://www.instagram.com/explore/tags/{TAG}/",
    "instagram_profile": "https://www.instagram.com/indianarmy.adgpi/",
    "facebook_search": f"https://www.facebook.com/search/posts/?q={Q}",
    "facebook_page": "https://www.facebook.com/IndianArmy/",
    "tiktok_search": f"https://www.tiktok.com/search?q={Q}",
    "tiktok_tag": f"https://www.tiktok.com/tag/{TAG}",
    "snapchat_search": f"https://www.snapchat.com/search?q={Q}",
    "snapchat_tag": f"https://www.snapchat.com/tag/{TAG}",
    "mastodon_tag": f"https://mastodon.social/tags/{TAG}",
    "bluesky_search": f"https://bsky.app/search?q={Q}",
}

LOGIN_HINTS = re.compile(
    r"log ?in to|sign ?in to|sign up to see|create an account|login required|you must log in|"
    r"see more on|join .* to see|log in or sign up|accounts/login|i/flow/login|checkpoint|captcha",
    re.I,
)
POST_SELECTORS = {
    "youtube_search": "ytd-video-renderer",
    "reddit_search_old": "div.search-result-link",
    "reddit_search_new": "[data-testid='search-post-unit'], search-telemetry-tracker, a[href*='/comments/']",
    "telegram_channel_search": "div.tgme_widget_message[data-post]",
    "x_search": "article[data-testid='tweet']",
    "x_profile": "article[data-testid='tweet']",
    "instagram_hashtag": "a[href*='/p/'], a[href*='/reel/']",
    "instagram_profile": "a[href*='/p/'], a[href*='/reel/']",
    "facebook_search": "div[role='article']",
    "facebook_page": "div[role='article']",
    "tiktok_search": "a[href*='/video/']",
    "tiktok_tag": "a[href*='/video/']",
    "snapchat_search": "a[href*='/spotlight/'], a[href*='/p/']",
    "snapchat_tag": "a[href*='/spotlight/'], a[href*='/p/']",
    "mastodon_tag": "article, div.status",
    "bluesky_search": "[data-testid^='feedItem']",
}


def probe(page, name, url):
    rec = {"name": name, "url": url}
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        rec["status"] = resp.status if resp else None
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        time.sleep(3)
        rec["final_url"] = page.url
        rec["title"] = page.title()
        html = page.content()
        body = page.inner_text("body")[:20000] if page.query_selector("body") else ""
        rec["redirected_to_login"] = bool(re.search(r"login|signin|accounts/|i/flow", page.url, re.I))
        m = LOGIN_HINTS.search(body)
        rec["login_wall_text"] = m.group(0) if m else None
        rec["captcha_or_block"] = bool(re.search(r"captcha|verify you are human|unusual traffic|blocked|too many requests", body, re.I))
        rec["post_elements"] = len(page.query_selector_all(POST_SELECTORS[name]))
        rec["embedded_json"] = {
            "ytInitialData": "ytInitialData" in html,
            "ld_json": html.count('application/ld+json'),
            "og_meta": html.count('property="og:'),
            "SIGI_STATE/UNIVERSAL_DATA": ("SIGI_STATE" in html) or ("__UNIVERSAL_DATA_FOR_REHYDRATION__" in html),
            "__NEXT_DATA__": "__NEXT_DATA__" in html,
        }
        rec["body_sample"] = re.sub(r"\s+", " ", body)[:300]
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"[:300]
    return rec


def main():
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="en-US", viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        for name, url in TARGETS.items():
            r = probe(page, name, url)
            results.append(r)
            print(f"{name:26} status={r.get('status')} posts={r.get('post_elements')} "
                  f"login={r.get('redirected_to_login') or r.get('login_wall_text')} "
                  f"block={r.get('captcha_or_block')} err={r.get('error', '')[:80]}", flush=True)
        browser.close()
    out = Path(__file__).with_name("probe_report.json")
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
