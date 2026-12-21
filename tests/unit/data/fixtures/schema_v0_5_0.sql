-- The database schema of Nox v0.5.0: its migrations 0001-0011, as the git tag `v0.5.0` has
-- them, without their comments. Each `-- migration NNNN_name` line starts one file. Used by
-- tests/unit/data/test_upgrade_from_0_5_0.py; never change it - v0.5.0 is released.

-- migration 0001_initial
CREATE TABLE IF NOT EXISTS state_checkpoints (
    id          INTEGER PRIMARY KEY,
    version     INTEGER NOT NULL,
    ts          TEXT    NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    json        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_state_checkpoints_ts ON state_checkpoints(ts);
CREATE TABLE IF NOT EXISTS audit_log (
    seq          INTEGER PRIMARY KEY,
    ts           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    tool         TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL,
    target       TEXT NOT NULL DEFAULT '',
    decision     TEXT NOT NULL,
    result       TEXT NOT NULL DEFAULT '',
    task_id      TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    prev_hash    TEXT NOT NULL,
    hash         TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_audit_log_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    started_at   TEXT NOT NULL,
    ended_at     TEXT,
    mode         TEXT NOT NULL,
    privacy_mode TEXT NOT NULL,
    summary      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);
CREATE TABLE IF NOT EXISTS turns (
    id           INTEGER PRIMARY KEY,
    session_id   TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ts           TEXT NOT NULL,
    role         TEXT NOT NULL,
    text         TEXT NOT NULL,
    provider     TEXT NOT NULL DEFAULT '',
    latency_ms   INTEGER,
    retain_until TEXT
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_turns_retain ON turns(retain_until);
CREATE TABLE IF NOT EXISTS memory_items (
    id            INTEGER PRIMARY KEY,
    type          TEXT NOT NULL,
    text          TEXT NOT NULL,
    importance    REAL NOT NULL DEFAULT 0.5,
    source        TEXT NOT NULL DEFAULT '',
    vault_path    TEXT,
    created_at    TEXT NOT NULL,
    last_used_at  TEXT,
    retain_until  TEXT,
    privacy_class TEXT NOT NULL DEFAULT 'normal'
);
CREATE INDEX IF NOT EXISTS idx_memory_items_vault ON memory_items(vault_path);
CREATE INDEX IF NOT EXISTS idx_memory_items_retain ON memory_items(retain_until);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_items_fts USING fts5(
    text, content='memory_items', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memory_items_ai AFTER INSERT ON memory_items BEGIN
    INSERT INTO memory_items_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memory_items_ad AFTER DELETE ON memory_items BEGIN
    INSERT INTO memory_items_fts(memory_items_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memory_items_au AFTER UPDATE OF text ON memory_items BEGIN
    INSERT INTO memory_items_fts(memory_items_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memory_items_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TABLE IF NOT EXISTS vault_index (
    path        TEXT PRIMARY KEY,
    mtime       REAL NOT NULL,
    hash        TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL DEFAULT '',
    tags_json   TEXT NOT NULL DEFAULT '[]',
    indexed_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vault_chunks (
    id    INTEGER PRIMARY KEY,
    path  TEXT NOT NULL REFERENCES vault_index(path) ON DELETE CASCADE,
    ord   INTEGER NOT NULL,
    text  TEXT NOT NULL,
    hash  TEXT NOT NULL,
    UNIQUE(path, ord)
);
CREATE VIRTUAL TABLE IF NOT EXISTS vault_chunks_fts USING fts5(
    text, content='vault_chunks', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS vault_chunks_ai AFTER INSERT ON vault_chunks BEGIN
    INSERT INTO vault_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS vault_chunks_ad AFTER DELETE ON vault_chunks BEGIN
    INSERT INTO vault_chunks_fts(vault_chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS vault_chunks_au AFTER UPDATE OF text ON vault_chunks BEGIN
    INSERT INTO vault_chunks_fts(vault_chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO vault_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TABLE IF NOT EXISTS health_history (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    component TEXT NOT NULL,
    status    TEXT NOT NULL,
    reason    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_health_history_component ON health_history(component, ts);
CREATE TABLE IF NOT EXISTS temporary_grants (
    grant_id    TEXT PRIMARY KEY,
    agent       TEXT NOT NULL DEFAULT '*',
    tool        TEXT NOT NULL DEFAULT '*',
    action_glob TEXT NOT NULL DEFAULT '*',
    target_glob TEXT NOT NULL DEFAULT '*',
    scope       TEXT NOT NULL DEFAULT '',
    max_risk    TEXT NOT NULL DEFAULT 'low',
    expires_at  TEXT NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'user',
    created_at  TEXT NOT NULL,
    revoked_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_temporary_grants_expires ON temporary_grants(expires_at);
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'pending',
    payload_json    TEXT NOT NULL DEFAULT '{}',
    checkpoint_json TEXT,
    error           TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_priority ON tasks(status, priority DESC, created_at);
CREATE TABLE IF NOT EXISTS paired_devices (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    role         TEXT NOT NULL DEFAULT 'remote',
    public_key   TEXT NOT NULL DEFAULT '',
    paired_at    TEXT NOT NULL,
    last_seen_at TEXT
);

-- migration 0002_stream
CREATE TABLE IF NOT EXISTS stream_sessions (
    id                   INTEGER PRIMARY KEY,
    started_at           TEXT    NOT NULL,
    ended_at             TEXT,
    mode                 TEXT    NOT NULL DEFAULT 'live',
    preflight_json       TEXT    NOT NULL DEFAULT '{}',
    peak_viewers         INTEGER NOT NULL DEFAULT 0,
    chat_message_count   INTEGER NOT NULL DEFAULT 0,
    funken_awarded_total REAL    NOT NULL DEFAULT 0,
    summary              TEXT    NOT NULL DEFAULT '',
    ended_reason         TEXT
);
CREATE INDEX IF NOT EXISTS idx_stream_sessions_started ON stream_sessions(started_at);
CREATE TABLE IF NOT EXISTS viewers (
    twitch_user_id TEXT PRIMARY KEY,
    display_name   TEXT NOT NULL DEFAULT '',
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    loyalty_tier   TEXT NOT NULL DEFAULT 'none',
    funken_balance REAL NOT NULL DEFAULT 0,
    opt_out        INTEGER NOT NULL DEFAULT 0,
    retain_until   TEXT
);
CREATE INDEX IF NOT EXISTS idx_viewers_retain ON viewers(retain_until);
CREATE TABLE IF NOT EXISTS viewer_memory (
    id              INTEGER PRIMARY KEY,
    viewer_id       TEXT    NOT NULL REFERENCES viewers(twitch_user_id) ON DELETE CASCADE,
    what            TEXT    NOT NULL,
    source_event_id INTEGER,
    confidence      REAL    NOT NULL DEFAULT 0.5,
    created_at      TEXT    NOT NULL,
    retain_until    TEXT
);
CREATE INDEX IF NOT EXISTS idx_viewer_memory_viewer ON viewer_memory(viewer_id, created_at);
CREATE INDEX IF NOT EXISTS idx_viewer_memory_retain ON viewer_memory(retain_until);
CREATE TABLE IF NOT EXISTS chat_events (
    id           INTEGER PRIMARY KEY,
    session_id   INTEGER REFERENCES stream_sessions(id) ON DELETE CASCADE,
    ts           TEXT    NOT NULL,
    viewer_id    TEXT    REFERENCES viewers(twitch_user_id) ON DELETE SET NULL,
    kind         TEXT    NOT NULL DEFAULT 'message',
    text         TEXT    NOT NULL DEFAULT '',
    priority     INTEGER NOT NULL DEFAULT 0,
    handled_by   TEXT    NOT NULL DEFAULT '',
    decision     TEXT    NOT NULL DEFAULT '',
    retain_until TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_events_session ON chat_events(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_chat_events_viewer ON chat_events(viewer_id, ts);
CREATE INDEX IF NOT EXISTS idx_chat_events_retain ON chat_events(retain_until);
CREATE TABLE IF NOT EXISTS funken_ledger (
    id            INTEGER PRIMARY KEY,
    viewer_id     TEXT    NOT NULL REFERENCES viewers(twitch_user_id) ON DELETE CASCADE,
    delta         REAL    NOT NULL,
    reason        TEXT    NOT NULL DEFAULT '',
    balance_after REAL    NOT NULL,
    ts            TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT 'earn'
);
CREATE INDEX IF NOT EXISTS idx_funken_ledger_viewer ON funken_ledger(viewer_id, ts);
CREATE TABLE IF NOT EXISTS moderation_actions (
    id            INTEGER PRIMARY KEY,
    ts            TEXT    NOT NULL,
    viewer_id     TEXT    REFERENCES viewers(twitch_user_id) ON DELETE SET NULL,
    chat_event_id INTEGER REFERENCES chat_events(id) ON DELETE SET NULL,
    stage         TEXT    NOT NULL,
    hard_list_hit INTEGER NOT NULL DEFAULT 0,
    confirmed_by  TEXT
);
CREATE INDEX IF NOT EXISTS idx_moderation_actions_viewer ON moderation_actions(viewer_id, ts);
CREATE INDEX IF NOT EXISTS idx_moderation_actions_chat_event ON moderation_actions(chat_event_id);
CREATE TABLE IF NOT EXISTS minigame_sessions (
    id                 INTEGER PRIMARY KEY,
    session_id         INTEGER REFERENCES stream_sessions(id) ON DELETE CASCADE,
    game_id            TEXT    NOT NULL,
    started_at         TEXT    NOT NULL,
    ended_at           TEXT,
    participants_json  TEXT    NOT NULL DEFAULT '[]',
    result_json        TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_minigame_sessions_session ON minigame_sessions(session_id);

-- migration 0003_rl
CREATE TABLE IF NOT EXISTS rl_replays (
    id              INTEGER PRIMARY KEY,
    file_path       TEXT    NOT NULL UNIQUE,
    file_hash       TEXT    NOT NULL DEFAULT '',
    parsed_at       TEXT    NOT NULL,
    parser_version  TEXT    NOT NULL DEFAULT '',
    parse_status    TEXT    NOT NULL DEFAULT 'failed',
    header_json     TEXT    NOT NULL DEFAULT '{}',
    matched_match_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_rl_replays_parsed_at ON rl_replays(parsed_at);
CREATE INDEX IF NOT EXISTS idx_rl_replays_status ON rl_replays(parse_status);
CREATE TABLE IF NOT EXISTS rl_matches (
    id               INTEGER PRIMARY KEY,
    started_at       TEXT    NOT NULL,
    ended_at         TEXT,
    score_self       INTEGER,
    score_opponent   INTEGER,
    result           TEXT    NOT NULL DEFAULT 'unknown',
    summary_short    TEXT    NOT NULL DEFAULT '',
    summary_detailed TEXT    NOT NULL DEFAULT '',
    replay_id        INTEGER REFERENCES rl_replays(id) ON DELETE SET NULL,
    ended_reason     TEXT    NOT NULL DEFAULT 'unknown',
    retain_until     TEXT
);
CREATE INDEX IF NOT EXISTS idx_rl_matches_started ON rl_matches(started_at);
CREATE INDEX IF NOT EXISTS idx_rl_matches_retain ON rl_matches(retain_until);
CREATE TABLE IF NOT EXISTS rl_events (
    id           INTEGER PRIMARY KEY,
    match_id     INTEGER REFERENCES rl_matches(id) ON DELETE SET NULL,
    ts           TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    source       TEXT    NOT NULL,
    confidence   REAL    NOT NULL DEFAULT 0.0,
    payload_json TEXT    NOT NULL DEFAULT '{}',
    retain_until TEXT
);
CREATE INDEX IF NOT EXISTS idx_rl_events_match ON rl_events(match_id, ts);
CREATE INDEX IF NOT EXISTS idx_rl_events_retain ON rl_events(retain_until);

-- migration 0004_pm
CREATE TABLE IF NOT EXISTS pm_items (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    status     TEXT NOT NULL,
    priority   TEXT,
    estimate   TEXT,
    epic_id    TEXT,
    project_id TEXT,
    note_path  TEXT NOT NULL,
    note_hash  TEXT NOT NULL,
    created    TEXT,
    updated    TEXT
);
CREATE INDEX IF NOT EXISTS idx_pm_items_kind_status ON pm_items(kind, status);
CREATE INDEX IF NOT EXISTS idx_pm_items_epic ON pm_items(epic_id);
CREATE INDEX IF NOT EXISTS idx_pm_items_project ON pm_items(project_id);

-- migration 0005_memory
CREATE TABLE IF NOT EXISTS vec_map (
    id      INTEGER PRIMARY KEY,
    kind    TEXT NOT NULL CHECK (kind IN ('memory_item', 'vault_chunk')),
    ref_id  INTEGER NOT NULL,
    UNIQUE (kind, ref_id)
);
CREATE TABLE IF NOT EXISTS vault_note_versions (
    id         INTEGER PRIMARY KEY,
    path       TEXT NOT NULL,
    content    TEXT NOT NULL,
    saved_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vault_note_versions_path ON vault_note_versions(path, id DESC);

-- migration 0006_clips
CREATE TABLE IF NOT EXISTS clips (
    id                TEXT    PRIMARY KEY,
    source            TEXT    NOT NULL,
    trigger_kind      TEXT    NOT NULL,
    origin_event_id   TEXT    NOT NULL DEFAULT '',
    session_id        TEXT    NOT NULL DEFAULT '',
    file_path         TEXT    NOT NULL,
    duration_s        REAL    NOT NULL DEFAULT 0,
    created_at        TEXT    NOT NULL,
    thumbnail_path    TEXT,
    tags              TEXT    NOT NULL DEFAULT '[]',
    status            TEXT    NOT NULL DEFAULT 'new',
    parent_clip_id    TEXT    REFERENCES clips(id) ON DELETE SET NULL,
    checksum          TEXT    NOT NULL DEFAULT '',
    notes             TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_clips_status ON clips(status, created_at);
CREATE INDEX IF NOT EXISTS idx_clips_session ON clips(session_id);
CREATE INDEX IF NOT EXISTS idx_clips_checksum ON clips(checksum);
CREATE INDEX IF NOT EXISTS idx_clips_parent ON clips(parent_clip_id);
CREATE TABLE IF NOT EXISTS clip_markers (
    id                TEXT    PRIMARY KEY,
    session_id        TEXT    NOT NULL DEFAULT '',
    timestamp_s       REAL    NOT NULL,
    reason            TEXT    NOT NULL DEFAULT '',
    promoted_clip_id  TEXT    REFERENCES clips(id) ON DELETE SET NULL,
    created_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clip_markers_session ON clip_markers(session_id, timestamp_s);

-- migration 0008_remote
ALTER TABLE paired_devices ADD COLUMN revoked_at TEXT;
ALTER TABLE paired_devices ADD COLUMN revoked_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE paired_devices ADD COLUMN pairing_code_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE paired_devices ADD COLUMN channel TEXT NOT NULL DEFAULT 'telegram';
ALTER TABLE paired_devices ADD COLUMN key_salt TEXT NOT NULL DEFAULT '';
ALTER TABLE paired_devices ADD COLUMN last_update_id INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_paired_devices_channel ON paired_devices(channel, revoked_at);
CREATE TABLE IF NOT EXISTS remote_pairings (
    id          TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL,
    salt        TEXT NOT NULL,
    channel     TEXT NOT NULL DEFAULT 'telegram',
    device_name TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    redeemed_at TEXT,
    device_id   TEXT
);
CREATE INDEX IF NOT EXISTS idx_remote_pairings_expires ON remote_pairings(expires_at);
CREATE TABLE IF NOT EXISTS remote_audit (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    channel    TEXT NOT NULL DEFAULT 'telegram',
    sender_ref TEXT NOT NULL DEFAULT '',
    device_id  TEXT NOT NULL DEFAULT '',
    command    TEXT NOT NULL,
    decision   TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_remote_audit_ts ON remote_audit(ts);

-- migration 0009_vision
CREATE TABLE IF NOT EXISTS rl_vision_frames (
    id           INTEGER PRIMARY KEY,
    match_id     INTEGER REFERENCES rl_matches(id) ON DELETE SET NULL,
    ts           TEXT    NOT NULL,
    entity       TEXT    NOT NULL,
    confidence   REAL    NOT NULL DEFAULT 0.0,
    x            REAL    NOT NULL,
    y            REAL    NOT NULL,
    w            REAL    NOT NULL,
    h            REAL    NOT NULL,
    team         TEXT,
    backend      TEXT    NOT NULL DEFAULT 'none',
    retain_until TEXT
);
CREATE INDEX IF NOT EXISTS idx_rl_vision_frames_match ON rl_vision_frames(match_id, ts);
CREATE INDEX IF NOT EXISTS idx_rl_vision_frames_retain ON rl_vision_frames(retain_until);
CREATE TABLE IF NOT EXISTS rl_vision_analysis (
    id                         INTEGER PRIMARY KEY,
    match_id                   INTEGER REFERENCES rl_matches(id) ON DELETE SET NULL,
    analyzed_at                TEXT    NOT NULL,
    frames_analyzed            INTEGER NOT NULL DEFAULT 0,
    ball_side_ratio            REAL,
    avg_self_car_ball_distance REAL,
    coaching_summary           TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rl_vision_analysis_match ON rl_vision_analysis(match_id);

-- migration 0010_notifications
CREATE TABLE IF NOT EXISTS proactive_notifications (
    id                 TEXT    PRIMARY KEY,
    created_at         TEXT    NOT NULL,
    priority           TEXT    NOT NULL,
    kind               TEXT    NOT NULL,
    title              TEXT    NOT NULL DEFAULT '',
    body               TEXT    NOT NULL DEFAULT '',
    source             TEXT    NOT NULL DEFAULT '',
    channel            TEXT    NOT NULL DEFAULT '',
    spoken             INTEGER NOT NULL DEFAULT 0,
    announced          INTEGER NOT NULL DEFAULT 0,
    suppressed_reason  TEXT    NOT NULL DEFAULT '',
    dismissed_at       TEXT,
    expires_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_proactive_notifications_created ON proactive_notifications(created_at);
CREATE INDEX IF NOT EXISTS idx_proactive_notifications_dismissed ON proactive_notifications(dismissed_at);

-- migration 0011_reminders
CREATE TABLE IF NOT EXISTS reminders (
    id            TEXT    PRIMARY KEY,
    text          TEXT    NOT NULL,
    due_at        TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT '',
    fired_at      TEXT,
    cancelled_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(due_at);
