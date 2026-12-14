"""Mastodon public hashtag timelines via the instance website (Playwright):
https://<instance>/tags/<tag>

The timeline is virtualised (off-screen posts are collapsed placeholders without
date/author), so each post is scrolled into view and read while rendered.
Scrolling to the bottom loads older posts, which gives historical depth.
Engagement counters are not shown on the logged-out tag timeline -> null.
Note: snscrape's mastodon module no longer works (the site became a JS app)."""
import datetime as dt
import logging

from ..errors import LayoutChanged
from ..models import Author, Media, Post
from .base import Adapter

log = logging.getLogger(__name__)
MAX_DEPTH = 25

JS_READ = """async () => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const out = [];
  const ids = [...document.querySelectorAll('article[data-id]')].map(a => a.dataset.id);
  for (const id of ids) {
    let el = document.querySelector(`article[data-id="${id}"]`);
    if (!el) continue;
    if (!el.querySelector('time[datetime]')) { el.scrollIntoView({block: 'center'}); await sleep(150);
      el = document.querySelector(`article[data-id="${id}"]`); }
    if (!el) continue;
    const t = el.querySelector('time[datetime]');
    if (!t) continue;
    const link = t.closest('a');
    const acct = el.querySelector('a[data-main-account-link]') || el.querySelector('header a[href^="/@"]');
    const nameEl = el.querySelector('.display-name__html, .display-name strong');
    const body = el.querySelector('[lang]');
    const media = [...el.querySelectorAll('img, video')]
      .filter(m => !m.closest('header') && !m.closest('.account__avatar') && (m.currentSrc || m.src))
      .map(m => ({tag: m.tagName.toLowerCase(), src: m.currentSrc || m.src, alt: m.alt || null,
                  w: m.naturalWidth || m.videoWidth || null, h: m.naturalHeight || m.videoHeight || null,
                  card: !!m.closest('a[href^="http"]') && !m.closest('[class*="media"]')}));
    const cw = el.querySelector('[class*="spoiler"], [class*="contentWarning"] p');
    out.push({
      id, datetime: t.getAttribute('datetime'), href: link ? link.href : null,
      acct_href: acct ? acct.href : null, display_name: nameEl ? nameEl.innerText.trim() : null,
      lang: body ? body.getAttribute('lang') : null, text: body ? (() => {
        // Mastodon shortens links with hidden spans; show the real URL instead, keep paragraphs.
        const c = body.cloneNode(true);
        c.querySelectorAll('a[href^="http"]').forEach(a => { if (!/\\/tags\\/|\\/@/.test(a.href)) a.textContent = a.href; });
        const ps = [...c.querySelectorAll('p')];
        return (ps.length ? ps.map(p => { p.querySelectorAll('br').forEach(b => b.replaceWith('\\n')); return p.textContent; }).join('\\n\\n')
                          : c.textContent).trim(); })() : null,
      html: body ? body.innerHTML.slice(0, 20000) : null,
      tags: [...el.querySelectorAll('a[href*="/tags/"]')].map(a => decodeURIComponent(a.href.split('/tags/')[1] || '')),
      mentions: [...el.querySelectorAll('a.mention:not(.hashtag), a[class*="mention"]:not([class*="hashtag"])')].map(a => a.href),
      links: [...(body ? body.querySelectorAll('a[href^="http"]') : [])].map(a => a.href).filter(h => !h.includes('/tags/')),
      media, content_warning: cw ? cw.innerText.trim() : null,
    });
  }
  return out;
}"""


class MastodonAdapter(Adapter):
    platform = "mastodon"

    def collect(self, job, ctx):
        instance = self.cfg.platform("mastodon").get("instance", "mastodon.social")
        tag = job["query"].lstrip("#")
        url = f"https://{instance}/tags/{tag}"
        cp = dict(ctx.checkpoint)
        page = self.browser.open(url, wait_for="article[data-id] time[datetime]", settle_s=2)
        found = {}
        try:
            depth = min(MAX_DEPTH, int(cp.get("backfill_depth", 0)) + ctx.backfill_pages)
            stale = 0
            for i in range(depth + 1):
                before = len(found)
                for rec in self.browser.evaluate(page, JS_READ) or []:
                    found.setdefault(rec["id"], rec)
                if i == 0 and not found:
                    if "No posts" in page.inner_text("body"):
                        break
                    raise LayoutChanged("no readable article[data-id] posts on tag timeline")
                stale = stale + 1 if len(found) == before else 0
                if stale >= 2:
                    cp["history_end_reached"] = True
                    break
                page.mouse.wheel(0, 30000)
                page.wait_for_timeout(2500)
            cp["backfill_depth"] = depth
        finally:
            page.close()
        for rec in found.values():
            yield self._post(rec, instance, url, job)
        yield {"checkpoint": cp}

    def _post(self, r, instance, url, job):
        acct = None
        if r.get("acct_href"):
            acct = r["acct_href"].rstrip("/").rsplit("/@", 1)[-1]
            if "@" not in acct:
                acct = f"{acct}@{instance}"
        media = []
        for m in r.get("media") or []:
            if m.get("card"):
                continue   # link-preview image of an external site, not the post's own media
            media.append(Media(kind="video" if m["tag"] == "video" else "image", source_url=m["src"],
                               width=m.get("w") or None, height=m.get("h") or None,
                               extra={"alt_text": m.get("alt")}))
        cards = [m["src"] for m in (r.get("media") or []) if m.get("card")]
        return Post(
            platform="mastodon", post_id=f"{instance}:{r['id']}", post_url=r.get("href"),
            post_type="image" if media else "text", text=r.get("text"), language=r.get("lang"),
            hashtags=[t for t in r.get("tags") or [] if t],
            mentions=[m.rstrip("/").rsplit("/@", 1)[-1] for m in r.get("mentions") or []],
            links=r.get("links") or [],
            published_at=dt.datetime.fromisoformat(r["datetime"].replace("Z", "+00:00")),
            published_at_precision="exact",
            author=Author(platform="mastodon", username=acct, display_name=r.get("display_name"),
                          profile_url=r.get("acct_href")),
            media=media, source=self.source(url, job, instance=instance),
            extracted={"instance": instance, "local_status_id": r["id"],
                       "content_warning": r.get("content_warning"), "link_card_images": cards or None},
            raw={"html": r.get("html")},
        )
