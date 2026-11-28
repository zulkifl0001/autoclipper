CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('BOUNTY', 'THEME_PAGE')),
    autonomy_mode TEXT NOT NULL CHECK (autonomy_mode IN ('COPILOT', 'AUTOPILOT', 'BLITZ')),
    score_threshold INTEGER NOT NULL DEFAULT 75,
    min_duration_sec INTEGER NOT NULL DEFAULT 20,
    max_duration_sec INTEGER NOT NULL DEFAULT 58,
    watermark_path TEXT,
    required_tags TEXT,
    whop_campaign_url TEXT,
    rpm_rate REAL DEFAULT 0.0,
    editing_preset_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PAUSED', 'COMPLETED')),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK (platform IN ('TWITCH', 'KICK', 'YOUTUBE', 'LOCAL')),
    channel_url TEXT NOT NULL,
    streamer_name TEXT NOT NULL,
    is_live INTEGER NOT NULL DEFAULT 0,
    spike_z_threshold REAL NOT NULL DEFAULT 2.8,
    webcam_roi_override_json TEXT,
    last_checked_at DATETIME
);

CREATE TABLE IF NOT EXISTS spike_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    detected_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    chat_z_score REAL NOT NULL,
    audio_z_score REAL NOT NULL,
    composite_score REAL NOT NULL,
    raw_segment_path TEXT,
    chat_slice_path TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'ANALYZING', 'CLIPPED', 'DISCARDED', 'ERROR'))
);

CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    spike_event_id INTEGER REFERENCES spike_events(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    virality_score INTEGER NOT NULL,
    hype_factor REAL NOT NULL DEFAULT 0.0,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    layout_mode TEXT NOT NULL CHECK (layout_mode IN ('SPLIT_GAMEPLAY_FACECAM', 'SINGLE_SPEAKER_TRACK', 'DUAL_SPEAKER_VERTICAL_SPLIT')),
    duration_sec REAL NOT NULL,
    raw_start_sec REAL NOT NULL,
    raw_end_sec REAL NOT NULL,
    cold_open_json TEXT,
    transcript_json TEXT NOT NULL,
    copy_metadata_json TEXT NOT NULL DEFAULT '{}',
    rendered_mp4_path TEXT,
    qc_passed INTEGER NOT NULL DEFAULT 0,
    qc_notes TEXT,
    status TEXT NOT NULL DEFAULT 'RENDERING' CHECK (status IN ('RENDERING', 'REVIEW', 'APPROVED', 'SCHEDULED', 'PUBLISHED', 'REJECTED')),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS social_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL CHECK (platform IN ('TIKTOK', 'YOUTUBE', 'INSTAGRAM', 'WHOP')),
    handle TEXT NOT NULL,
    profile_dir TEXT NOT NULL,
    proxy_url TEXT,
    daily_post_limit INTEGER NOT NULL DEFAULT 4,
    min_interval_minutes INTEGER NOT NULL DEFAULT 150,
    warmup_stage INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'NEEDS_LOGIN', 'COOLDOWN', 'DISABLED'))
);

CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
    scheduled_for DATETIME,
    published_at DATETIME,
    post_url TEXT,
    whop_submission_status TEXT DEFAULT 'N/A' CHECK (whop_submission_status IN ('N/A', 'PENDING', 'SUBMITTED', 'VERIFIED', 'FAILED')),
    views_24h INTEGER DEFAULT 0,
    views_72h INTEGER DEFAULT 0,
    likes INTEGER DEFAULT 0,
    comments INTEGER DEFAULT 0,
    shares INTEGER DEFAULT 0,
    estimated_earnings_usd REAL DEFAULT 0.0,
    verified_earnings_usd REAL DEFAULT 0.0,
    metrics_source TEXT DEFAULT 'NONE',
    cr_submission_id TEXT,
    cr_review_status TEXT,
    cr_min_clip_views INTEGER DEFAULT 0,
    cr_eligible INTEGER DEFAULT 0,
    last_polled_at DATETIME
);

CREATE TABLE IF NOT EXISTS publication_metric_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER NOT NULL REFERENCES publications(id) ON DELETE CASCADE,
    polled_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    estimated_earnings_usd REAL NOT NULL DEFAULT 0.0,
    verified_earnings_usd REAL NOT NULL DEFAULT 0.0,
    whop_submission_status TEXT DEFAULT 'N/A',
    metrics_source TEXT NOT NULL DEFAULT 'NONE'
);

CREATE INDEX IF NOT EXISTS idx_clips_status_score ON clips(status, virality_score DESC);
CREATE INDEX IF NOT EXISTS idx_publications_schedule ON publications(scheduled_for, published_at);
CREATE INDEX IF NOT EXISTS idx_spikes_source_time ON spike_events(source_id, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_pub_snapshots_pub_time ON publication_metric_snapshots(publication_id, polled_at DESC);
CREATE INDEX IF NOT EXISTS idx_pub_snapshots_time ON publication_metric_snapshots(polled_at ASC);
