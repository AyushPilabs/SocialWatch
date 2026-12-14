"""Platform-specific JSON documents.

Each platform gets its own JSON structure using that platform's own terms (a YouTube
video and its channel, a Telegram message and its channel, a Snapchat Spotlight and its
creator, a Mastodon status and its account). Every document also carries the same
envelope (ids, dates, categories, search queries, media, analysis) so they can be
compared. Values a platform does not show are null, never guessed.

Input is one row of exports.BASE_SQL (the authoritative, merged database record).
"""
import datetime as dt

SCHEMA_VERSION = 1


def _iso(v):
    return v.isoformat() if isinstance(v, (dt.datetime, dt.date)) else v


def _media(row):
    return [{
        "kind": m.get("kind"), "status": m.get("status"), "downloaded": m.get("status") == "downloaded",
        "local_path": m.get("local_path"), "source_url": m.get("source_url"),
        "width": m.get("width"), "height": m.get("height"), "duration_s": m.get("duration_s"), "fps": m.get("fps"),
        "file_format": m.get("file_format"), "file_size": m.get("file_size"), "sha256": m.get("sha256"),
    } for m in (row.get("media") or [])]


def envelope(row):
    src = row.get("source") or {}
    queries = sorted(row.get("search_queries") or [])
    return {
        "schema": f"socialwatch/{row['platform']}/v{SCHEMA_VERSION}",
        "platform": row["platform"],
        "db_id": row["id"],
        "post_id": row["post_id"],
        "url": row["post_url"],
        "published_at": _iso(row.get("published_at")),
        "published_at_precision": row.get("published_at_precision"),   # exact | estimated | null
        "first_collected_at": _iso(row.get("first_collected_at")),
        "last_collected_at": _iso(row.get("last_collected_at")),
        "language": row.get("language"),
        "categories": sorted(row.get("categories") or []),
        "search_queries": queries,
        # The single keyword/hashtag the search_query that originally found this post used --
        # search_queries above is every query that has ever matched it, which can grow over time.
        "source_keyword": src.get("search_keyword") or src.get("search_hashtag") or (queries[0] if queries else None),
        # Which bulk-import CSV file(s) (see csv_topics.py) any matching topic came from, if any.
        # Empty for posts matched only by curated (config.toml/add-topic) topics.
        "csv_source": sorted(row.get("csv_sources") or []),
        "collection": {"method": src.get("collection_method"), "browser": src.get("browser"),
                       "source_url": src.get("source_url"), "website": src.get("website")},
    }


def _youtube(row, x):
    return {
        "video": {
            "video_id": row["post_id"], "type": row.get("post_type"), "title": row.get("title"),
            "description": row.get("text"), "duration_s": x.get("duration_s"), "length_text": x.get("length_text"),
            "category": x.get("category"), "tags": x.get("keywords"), "hashtags": row.get("hashtags") or [],
            "links": row.get("links") or [], "is_live_content": x.get("is_live_content"),
            "is_unlisted": x.get("is_unlisted"), "is_family_safe": x.get("is_family_safe"),
            "captions": x.get("captions_available"), "available_countries_count": x.get("available_countries_count"),
            "published_text": x.get("published_text"), "detail_page_read": x.get("detail_page"),
        },
        "channel": {
            "channel_id": row.get("author_account_id"), "name": row.get("author_display_name"),
            "handle": row.get("author_username"), "url": row.get("author_profile_url"),
            "verified": row.get("author_verified"), "subscribers": row.get("author_follower_count"),
        },
        "statistics": {"views": row.get("views"), "likes": row.get("likes"), "comments": row.get("comments"),
                       "dislikes": row.get("dislikes")},
    }


def _telegram(row, x):
    return {
        "message": {
            "message_id": x.get("message_id"), "text": row.get("text"), "hashtags": row.get("hashtags") or [],
            "mentions": row.get("mentions") or [], "links": row.get("links") or [],
            "link_preview": x.get("link_preview"), "edited": x.get("edited"),
            "forwarded_from": x.get("forwarded_from"), "forwarded_from_url": x.get("forwarded_from_url"),
            "author_signature": x.get("author_signature"), "video_not_inline": x.get("video_not_inline"),
        },
        "channel": {
            "username": row.get("author_username") or x.get("channel"), "title": row.get("author_display_name"),
            "url": row.get("author_profile_url"), "verified": row.get("author_verified"),
            "subscribers": row.get("author_follower_count"), "description": row.get("author_description"),
        },
        "statistics": {"views": row.get("views")},
    }


def _snapchat(row, x):
    return {
        "spotlight": {
            "story_id": x.get("story_id"), "description": row.get("text"), "hashtags": row.get("hashtags") or [],
            "created_at": _iso(row.get("published_at")) or x.get("source_creation_at"),
            "duration_s": x.get("duration_s"),
            "watermarked_video_url": x.get("watermarked_video_url"),
            "watermarked_video_dimensions": x.get("watermarked_video_dimensions"),
            # Written by Snapchat, not by the creator:
            "platform_generated": {"title": row.get("title"), "description": x.get("platform_description"),
                                   "keywords": x.get("platform_keywords"), "related_topics": x.get("related_topics")},
        },
        "creator": {
            "username": row.get("author_username"), "display_name": row.get("author_display_name"),
            "user_id": row.get("author_account_id"), "profile_url": row.get("author_profile_url"),
            "verified": row.get("author_verified"), "subscribers": row.get("author_follower_count"),
        },
        "statistics": {"views": row.get("views"), "shares": row.get("shares"), "comments": row.get("comments"),
                       "boosts": x.get("boost_count"), "recommends": x.get("recommend_count"),
                       "subscribes": x.get("subscribe_count")},
    }


def _mastodon(row, x):
    return {
        "status": {
            "status_id": x.get("local_status_id"), "instance": x.get("instance"), "content": row.get("text"),
            "content_warning": x.get("content_warning"), "hashtags": row.get("hashtags") or [],
            "mentions": row.get("mentions") or [], "links": row.get("links") or [],
            "link_card_images": x.get("link_card_images"),
        },
        "account": {
            "handle": row.get("author_username"), "display_name": row.get("author_display_name"),
            "profile_url": row.get("author_profile_url"),
        },
        # Tag timelines do not show these to logged-out visitors:
        "statistics": {"replies": row.get("comments"), "boosts": row.get("reposts"), "favourites": row.get("likes")},
    }


def _instagram(row, x):
    return {
        "instagram": {
            "shortcode": x.get("shortcode") or row["post_id"], "caption": row.get("text"),
            "hashtags": row.get("hashtags") or [], "mentions": row.get("mentions") or [],
            "media_type": row.get("post_type"), "product_type": x.get("product_type"),
            "carousel_count": x.get("carousel_count"), "permalink": row.get("post_url"),
            "timestamp": _iso(row.get("published_at")), "location": x.get("location"),
            "width": x.get("width"), "height": x.get("height"), "video_duration_s": x.get("video_duration_s"),
            "caption_is_edited": x.get("caption_is_edited"), "coauthors": x.get("coauthors"),
            "tagged_users": x.get("tagged_users"), "accessibility_caption": x.get("accessibility_caption"),
        },
        "user": {
            "username": row.get("author_username"), "full_name": row.get("author_display_name"),
            "profile_url": row.get("author_profile_url"), "verified": row.get("author_verified"),
            "user_id": row.get("author_account_id"), "followers": row.get("author_follower_count"),
            # Only ever populated by an 'account' job (it alone visits the profile page) -- a
            # post found via keyword/hashtag search has this null until its author's own
            # account job runs at least once. See InstagramAdapter._profile/_parse.
            "bio": row.get("author_description"),
        },
        # views: Instagram's post page does not include play/view counts (null)
        "statistics": {"likes": row.get("likes"), "comments": row.get("comments"), "views": row.get("views"),
                       "counts_hidden_by_owner": x.get("like_and_view_counts_disabled")},
    }


def _facebook(row, x):
    return {
        "post": {
            "post_id": row["post_id"], "message": row.get("text"), "hashtags": row.get("hashtags") or [],
            "links": row.get("links") or [], "permalink": row.get("post_url"), "post_type": row.get("post_type"),
            "timestamp": _iso(row.get("published_at")), "source_section": x.get("source_section"),
            "reel_video_id": x.get("reel_video_id"),
        },
        "page_or_profile": {
            "name": row.get("author_display_name"), "username": row.get("author_username"),
            "page_url": row.get("author_profile_url"), "verified": row.get("author_verified"),
            "page_id": row.get("author_account_id"), "followers": row.get("author_follower_count"),
        },
        "statistics": {"reactions": row.get("likes"), "top_reactions": x.get("top_reactions"),
                       "comments": row.get("comments"), "shares": row.get("shares"), "views": row.get("views")},
    }


def _x(row, x):
    return {
        "tweet": {
            "tweet_id": row["post_id"], "text": row.get("text"), "hashtags": row.get("hashtags") or [],
            "mentions": row.get("mentions") or [], "links": row.get("links") or [],
            "permalink": row.get("post_url"), "timestamp": _iso(row.get("published_at")),
            "language": row.get("language"),
        },
        "user": {
            "username": row.get("author_username"), "display_name": row.get("author_display_name"),
            "profile_url": row.get("author_profile_url"), "verified": row.get("author_verified"),
        },
        "statistics": {"likes": row.get("likes"), "replies": row.get("comments"), "reposts": row.get("reposts"),
                       "views": row.get("views"), "quotes": x.get("quotes")},
    }


def _generic(row, x):
    return {
        "post": {"type": row.get("post_type"), "title": row.get("title"), "text": row.get("text"),
                 "hashtags": row.get("hashtags") or [], "mentions": row.get("mentions") or [],
                 "links": row.get("links") or [], "extra": x},
        "author": {"username": row.get("author_username"), "display_name": row.get("author_display_name"),
                   "account_id": row.get("author_account_id"), "profile_url": row.get("author_profile_url"),
                   "verified": row.get("author_verified"), "followers": row.get("author_follower_count")},
        "statistics": {k: row.get(k) for k in ("views", "likes", "comments", "shares", "reposts", "plays")},
    }


SHAPERS = {"youtube": _youtube, "telegram": _telegram, "snapchat": _snapchat, "mastodon": _mastodon,
           "instagram": _instagram, "facebook": _facebook, "x": _x}


def shape(row, include_analysis=True):
    x = dict(row.get("extracted") or {})
    doc = envelope(row)
    doc.update(SHAPERS.get(row["platform"], _generic)(row, x))
    doc["media"] = _media(row)
    if include_analysis:
        doc["analysis"] = row.get("analysis")
    return doc


def by_platform(rows):
    """{platform: [documents]} for a list of BASE_SQL rows."""
    out = {}
    for r in rows:
        out.setdefault(r["platform"], []).append(shape(r))
    return out
