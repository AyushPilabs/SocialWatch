"""Baseline analysis (analyzer 'baseline-v1'), stored apart from original data in
the `analysis` table.

It only computes what can be done reliably without a language model:
language detection, topic/category matches, dictionary-based entity spotting
(people, organisations, countries, Indian states), top keywords, hashtags,
mentions, link domains and exact-duplicate detection.

Deep analysis (summary, sentiment, claims, main message, news/opinion type,
OCR, image description, speech transcription) is NOT faked here: those fields are
listed under "not_computed" until a deep analyzer is added as a separate
analyzer version (stage 2).
"""
import collections
import re
import urllib.parse

from langdetect import DetectorFactory, detect_langs
from langdetect.lang_detect_exception import LangDetectException

DetectorFactory.seed = 0
ANALYZER = "baseline-v1"

GAZETTEER = {
    "person": ["Narendra Modi", "Rahul Gandhi", "Arvind Kejriwal", "Amit Shah", "Sonia Gandhi",
               "Priyanka Gandhi", "Rajnath Singh", "Mallikarjun Kharge", "Yogi Adityanath", "Mamata Banerjee",
               "Upendra Dwivedi", "Anil Chauhan", "Donald Trump", "Joe Biden", "Xi Jinping", "Vladimir Putin",
               "Shehbaz Sharif", "Asim Munir"],
    "organization": ["BJP", "Bharatiya Janata Party", "Indian National Congress", "Aam Aadmi Party", "AAP",
                     "Indian Army", "Indian Navy", "Indian Air Force", "IAF", "DRDO", "ISRO", "CRPF", "BSF",
                     "ITBP", "NSG", "Ministry of Defence", "MoD", "Election Commission", "Supreme Court", "RSS",
                     "US Army", "U.S. Army", "Pentagon", "NATO", "United Nations", "UN", "Pakistan Army", "PLA",
                     "Rashtriya Swayamsevak Sangh", "Samajwadi Party", "TMC", "Trinamool Congress", "DMK", "Shiv Sena"],
    "country": ["India", "Pakistan", "China", "Bangladesh", "Nepal", "Sri Lanka", "Afghanistan", "Myanmar",
                "Bhutan", "United States", "USA", "Russia", "Ukraine", "Israel", "Iran", "United Kingdom", "UK",
                "France", "Germany", "Japan", "Australia", "Canada", "Saudi Arabia", "UAE", "Maldives"],
    "location": ["Delhi", "New Delhi", "Mumbai", "Kolkata", "Chennai", "Bengaluru", "Hyderabad", "Kashmir",
                 "Jammu", "Ladakh", "Siachen", "Arunachal Pradesh", "Assam", "Manipur", "Punjab", "Gujarat",
                 "Rajasthan", "Uttar Pradesh", "Bihar", "Maharashtra", "Kerala", "Tamil Nadu", "Karnataka",
                 "West Bengal", "Odisha", "Madhya Pradesh", "Haryana", "Uttarakhand", "Himachal Pradesh",
                 "Telangana", "Andhra Pradesh", "Goa", "Sikkim", "LoC", "LAC", "Galwan", "Doklam"],
}
_GZ = {kind: [(name, re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)",
                                0 if name.isupper() else re.IGNORECASE)) for name in names]
       for kind, names in GAZETTEER.items()}

STOP = set("""a an the and or but if of to in on at by for with from as is are was were be been being this that these
those it its into about over after before than then so such not no yes can will just also more most very you your we our
they their he she his her them i me my us has have had do does did up out new video watch full episode news live today
http https www com shorts subscribe channel like share follow official ka ki ke hai hain se ko aur me mein par bhi""".split())


def detect_language(text):
    if not text or len(text.strip()) < 15:
        return None, None
    try:
        best = detect_langs(text)[0]
        return best.lang, round(best.prob, 3)
    except LangDetectException:
        return None, None


def analyze(post, topic_matches, topic_lookup, duplicates):
    text = " ".join(x for x in (post.title, post.text) if x)
    lang, conf = detect_language(text)
    entities = collections.defaultdict(list)
    for kind, pats in _GZ.items():
        for name, p in pats:
            if p.search(text):
                entities[kind].append(name)
    words = re.findall(r"[^\W\d_]{3,}", text.lower())
    keywords = [w for w, _ in collections.Counter(w for w in words if w not in STOP).most_common(12)]
    domains = sorted({urllib.parse.urlparse(u).netloc.lower().removeprefix("www.") for u in post.links or []} - {""})
    topics = []
    for tid, by, terms in topic_matches:
        t = topic_lookup(tid)
        if t:
            topics.append({"category": t["category"], "subcategory": t["subcategory"], "matched_by": by, "terms": terms})
    return {
        "analyzer": ANALYZER,
        "language": lang, "language_confidence": conf,
        "main_topic": topics[0]["category"] if topics else None,
        "subtopic": topics[0]["subcategory"] if topics else None,
        "topics": topics,
        "entities": {k: v for k, v in entities.items()},
        "people": entities.get("person", []), "organizations": entities.get("organization", []),
        "countries": entities.get("country", []), "locations": entities.get("location", []),
        "hashtags": post.hashtags, "mentions": post.mentions, "keywords": keywords, "link_domains": domains,
        "duplicate_of_post_ids": duplicates,
        "text_length": len(text),
        "not_computed": ["summary", "sentiment", "main_message", "context", "important_claims",
                         "news_opinion_informational", "related_posts_semantic", "ocr", "image_description",
                         "visible_objects", "speech_transcription", "important_timestamps"],
        "not_computed_reason": "requires the deep analyzer (stage 2); baseline does not guess these",
    }
