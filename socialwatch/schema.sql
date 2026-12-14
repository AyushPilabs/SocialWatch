-- socialwatch PostgreSQL schema. Idempotent: safe to run on every start.
-- Original (raw) data, extracted fields, and analysis are kept in separate places.

CREATE TABLE IF NOT EXISTS topics (
    id            SERIAL PRIMARY KEY,
    category      TEXT NOT NULL,                 -- e.g. Politics
    subcategory   TEXT NOT NULL,                 -- e.g. BJP
    keywords      TEXT[] NOT NULL DEFAULT '{}',  -- search terms, any language
    hashtags      TEXT[] NOT NULL DEFAULT '{}',  -- without '#'
    telegram_channels TEXT[] NOT NULL DEFAULT '{}',
    instagram_accounts TEXT[] NOT NULL DEFAULT '{}',   -- public accounts followed on Instagram
    facebook_pages TEXT[] NOT NULL DEFAULT '{}',       -- public pages followed on Facebook
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (category, subcategory)
);

-- One row per (platform, query): the unit of scheduled work, with its checkpoint.
CREATE TABLE IF NOT EXISTS jobs (
    id            SERIAL PRIMARY KEY,
    platform      TEXT NOT NULL,
    query_type    TEXT NOT NULL,                 -- keyword | hashtag | channel | probe
    query         TEXT NOT NULL,
    topic_id      INT REFERENCES topics(id) ON DELETE SET NULL,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    status        TEXT NOT NULL DEFAULT 'pending', -- pending|running|ok|backoff|blocked|layout_changed|error
    interval_s    INT NOT NULL DEFAULT 900,
    next_run_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_run_at   TIMESTAMPTZ,
    last_success_at TIMESTAMPTZ,
    consecutive_failures INT NOT NULL DEFAULT 0,
    last_error    TEXT,
    checkpoint    JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (platform, query_type, query)
);

CREATE TABLE IF NOT EXISTS authors (
    id            BIGSERIAL PRIMARY KEY,
    platform      TEXT NOT NULL,
    author_key    TEXT NOT NULL,                 -- platform account id, else username
    username      TEXT,
    display_name  TEXT,
    profile_url   TEXT,
    account_id    TEXT,
    verified      BOOLEAN,
    follower_count BIGINT,
    description   TEXT,
    raw           JSONB,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (platform, author_key)
);

CREATE TABLE IF NOT EXISTS posts (
    id            BIGSERIAL PRIMARY KEY,
    platform      TEXT NOT NULL,
    post_id       TEXT NOT NULL,                 -- platform's own identifier
    post_url      TEXT,
    original_url  TEXT,
    post_type     TEXT,                          -- video|short|image|text|spotlight|...
    title         TEXT,
    text          TEXT,                          -- body / caption / description
    language      TEXT,
    hashtags      TEXT[] NOT NULL DEFAULT '{}',
    mentions      TEXT[] NOT NULL DEFAULT '{}',
    links         TEXT[] NOT NULL DEFAULT '{}',
    published_at  TIMESTAMPTZ,                   -- NULL when the site does not expose it
    published_at_precision TEXT,                 -- exact|day|relative_estimate|null
    first_collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    author_id     BIGINT REFERENCES authors(id),
    likes BIGINT, dislikes BIGINT, views BIGINT, plays BIGINT,
    shares BIGINT, reposts BIGINT, comments BIGINT,
    source        JSONB NOT NULL DEFAULT '{}'::jsonb,  -- website, source_url, method, browser
    extracted     JSONB NOT NULL DEFAULT '{}'::jsonb,  -- every extra normalised field
    raw           JSONB,                               -- original page data for this post
    content_hash  TEXT,                                -- for cross-post duplicate detection
    storage_dir   TEXT,                                -- primary YEAR/MONTH/PLATFORM/CATEGORY dir
    UNIQUE (platform, post_id)
);
CREATE INDEX IF NOT EXISTS posts_published_idx ON posts (published_at);
CREATE INDEX IF NOT EXISTS posts_collected_idx ON posts (first_collected_at);
CREATE INDEX IF NOT EXISTS posts_platform_idx ON posts (platform, published_at);
CREATE INDEX IF NOT EXISTS posts_hashtags_idx ON posts USING GIN (hashtags);
CREATE INDEX IF NOT EXISTS posts_hash_idx ON posts (content_hash);

-- Which search found the post (one post can be found by many queries).
CREATE TABLE IF NOT EXISTS post_sources (
    post_id       BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    job_id        INT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    search_query  TEXT NOT NULL,
    query_type    TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (post_id, job_id)
);

-- A post may belong to multiple categories.
CREATE TABLE IF NOT EXISTS post_topics (
    post_id       BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    topic_id      INT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    matched_by    TEXT NOT NULL,                 -- search | text_match
    matched_terms TEXT[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (post_id, topic_id)
);

-- Every observation of engagement numbers, so changes over time are kept.
CREATE TABLE IF NOT EXISTS engagement_history (
    id            BIGSERIAL PRIMARY KEY,
    post_id       BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    observed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    likes BIGINT, dislikes BIGINT, views BIGINT, plays BIGINT,
    shares BIGINT, reposts BIGINT, comments BIGINT
);
CREATE INDEX IF NOT EXISTS engagement_post_idx ON engagement_history (post_id, observed_at);

CREATE TABLE IF NOT EXISTS media (
    id            BIGSERIAL PRIMARY KEY,
    post_id       BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,                 -- image|video|thumbnail|audio
    source_url    TEXT NOT NULL,
    width INT, height INT, duration_s DOUBLE PRECISION, fps DOUBLE PRECISION,
    file_format   TEXT,
    declared_size BIGINT,
    download_policy TEXT NOT NULL DEFAULT 'download', -- download|url_only
    status        TEXT NOT NULL DEFAULT 'pending',    -- pending|downloading|downloaded|failed|url_only|expired
    local_path    TEXT,
    file_size     BIGINT,
    sha256        TEXT,
    mime_type     TEXT,
    attempts      INT NOT NULL DEFAULT 0,
    last_error    TEXT,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    downloaded_at TIMESTAMPTZ,
    extra         JSONB NOT NULL DEFAULT '{}'::jsonb
);
-- Uniqueness on a hash: signed CDN URLs can exceed the 2.7 KB btree row limit.
ALTER TABLE media DROP CONSTRAINT IF EXISTS media_post_id_source_url_key;
CREATE UNIQUE INDEX IF NOT EXISTS media_post_url_md5 ON media (post_id, md5(source_url));
CREATE INDEX IF NOT EXISTS media_status_idx ON media (status, next_attempt_at);

-- Analysis is stored apart from original data; one row per analyzer version.
CREATE TABLE IF NOT EXISTS analysis (
    post_id       BIGINT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    analyzer      TEXT NOT NULL,                 -- e.g. baseline-v1
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    result        JSONB NOT NULL,
    PRIMARY KEY (post_id, analyzer)
);

CREATE TABLE IF NOT EXISTS collection_log (
    id            BIGSERIAL PRIMARY KEY,
    at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    platform      TEXT,
    job_id        INT,
    level         TEXT NOT NULL,                 -- info|warning|error
    event         TEXT NOT NULL,                 -- run_ok|blocked|layout_changed|transient|...
    message       TEXT,
    details       JSONB
);
CREATE INDEX IF NOT EXISTS collection_log_at_idx ON collection_log (at);

CREATE TABLE IF NOT EXISTS platform_health (
    platform      TEXT PRIMARY KEY,
    status        TEXT NOT NULL,                 -- ok|degraded|blocked|down|starting
    worker_pid    INT,
    heartbeat_at  TIMESTAMPTZ,
    last_success_at TIMESTAMPTZ,
    last_error_at TIMESTAMPTZ,
    last_error    TEXT,
    consecutive_failures INT NOT NULL DEFAULT 0,
    access_note   TEXT
);

CREATE TABLE IF NOT EXISTS export_runs (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT NOT NULL,                 -- daily_jsonl|weekly_report|monthly_json|...
    period        TEXT NOT NULL,                 -- 2026-12-01 | 2026-W49 | 2026-12
    path          TEXT,
    rows          BIGINT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (kind, period)
);

-- added 2026-12-04: Instagram accounts / Facebook pages per topic (existing databases)
ALTER TABLE topics ADD COLUMN IF NOT EXISTS instagram_accounts TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE topics ADD COLUMN IF NOT EXISTS facebook_pages TEXT[] NOT NULL DEFAULT '{}';

-- added 2026-12-11: tracks "start a topic" requests made through backend/ (the FastAPI API).
-- It never collects anything itself -- it only records that a topic was requested through the
-- API, so the UI can poll a stable id; the real work is the same jobs/topics rows every other
-- entry point (CLI add-topic, config.toml) creates, picked up by the normal workers.
CREATE TABLE IF NOT EXISTS api_jobs (
    id            TEXT PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    topic_id      INT REFERENCES topics(id) ON DELETE SET NULL,
    category      TEXT NOT NULL,
    subcategory   TEXT NOT NULL,
    params        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'collecting',
    last_error    TEXT
);
CREATE INDEX IF NOT EXISTS api_jobs_topic_idx ON api_jobs (topic_id);

-- added 2026-12-11: bulk CSV-imported topics (e.g. KEYWORD.csv / words.csv) start "queued":
-- they exist for classification immediately, but sync_jobs only turns a topic into live search
-- jobs once jobs_released_at is set, so thousands of imported rows can't flood any platform at
-- once -- csv_topics.py releases a small batch per day. NULL on existing rows means "always was
-- active"; the DEFAULT now() below keeps every pre-existing topic active with no migration step.
ALTER TABLE topics ADD COLUMN IF NOT EXISTS jobs_released_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE topics ALTER COLUMN jobs_released_at DROP NOT NULL;
-- NULL means "all platforms" (every topic's current behaviour). CSV imports set this to a single
-- platform (e.g. {instagram}) so a bulk import never silently scales up every other platform too.
ALTER TABLE topics ADD COLUMN IF NOT EXISTS platforms_allowed TEXT[];

-- added 2026-12-11: which CSV file and row a queued topic came from, so release order can
-- follow an explicit file priority (e.g. "words.csv before KEYWORD.csv") and original row
-- order within a file, instead of just insertion id -- see csv_topics.py / [csv_import].files.
ALTER TABLE topics ADD COLUMN IF NOT EXISTS csv_source TEXT;
ALTER TABLE topics ADD COLUMN IF NOT EXISTS csv_row INT;
