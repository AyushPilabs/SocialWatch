"""Topic classification: assigns a post to every topic whose keywords or hashtags
it contains (one post can belong to several categories), plus the topic of the
search that found it."""
import re
import unicodedata


def norm(s):
    return unicodedata.normalize("NFKC", s or "").casefold()


class Classifier:
    def __init__(self, topics):
        self.topics = topics
        self._kw = []
        for t in topics:
            pats = []
            for kw in t["keywords"] or []:
                k = norm(kw)
                if not k:
                    continue
                # word-boundary match for Latin text; plain substring for scripts without spaces/with matras
                if re.fullmatch(r"[\w\s.\-']+", k, re.ASCII):
                    pats.append((kw, re.compile(r"(?<!\w)" + re.escape(k) + r"(?!\w)")))
                else:
                    pats.append((kw, re.compile(re.escape(k))))
            self._kw.append((t, pats, {norm(h) for h in t["hashtags"] or []}))

    def match(self, post, job=None):
        """Return [(topic_id, matched_by, [terms])]."""
        text = norm(" ".join(x for x in (post.title, post.text) if x))
        tags = {norm(h) for h in post.hashtags or []}
        out = {}
        if job and job.get("topic_id"):
            out[job["topic_id"]] = ["search", [job["query"]]]
        for t, pats, htags in self._kw:
            terms = [kw for kw, p in pats if p.search(text)] + ["#" + h for h in htags & tags]
            if terms:
                if t["id"] in out:
                    out[t["id"]][1] += terms
                else:
                    out[t["id"]] = ["text_match", terms]
        return [(tid, by, sorted(set(terms))) for tid, (by, terms) in out.items()]

    def topic(self, topic_id):
        return next((t for t in self.topics if t["id"] == topic_id), None)
