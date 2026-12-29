-- 0001_core.sql：阶段 1A 基础核心表结构（结构化数据唯一事实源）
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    applied_at TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL
);

CREATE TABLE project_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    origin_project_id TEXT,
    origin_revision INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_opened_at TEXT,
    closed_cleanly INTEGER NOT NULL DEFAULT 1 CHECK (closed_cleanly IN (0, 1))
);

CREATE TABLE project_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    width INTEGER NOT NULL CHECK (width > 0 AND width % 2 = 0),
    height INTEGER NOT NULL CHECK (height > 0 AND height % 2 = 0),
    fps_num INTEGER NOT NULL CHECK (fps_num > 0),
    fps_den INTEGER NOT NULL CHECK (fps_den > 0),
    par_num INTEGER NOT NULL DEFAULT 1 CHECK (par_num > 0),
    par_den INTEGER NOT NULL DEFAULT 1 CHECK (par_den > 0),
    working_color_space TEXT NOT NULL,
    output_primaries TEXT NOT NULL,
    output_transfer TEXT NOT NULL,
    output_matrix TEXT NOT NULL,
    pixel_format TEXT NOT NULL,
    container TEXT NOT NULL,
    video_codec TEXT NOT NULL,
    audio_sample_rate INTEGER NOT NULL CHECK (audio_sample_rate IN (44100, 48000)),
    audio_channels INTEGER NOT NULL CHECK (audio_channels IN (1, 2)),
    audio_codec TEXT NOT NULL,
    default_font_id TEXT NULL
);

CREATE TABLE json_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    object_type TEXT NOT NULL,
    object_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    content_sha256 TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending_export', 'synced', 'export_failed')),
    updated_at TEXT NOT NULL,
    last_error TEXT,
    UNIQUE (object_type, object_id)
);
CREATE INDEX idx_json_snapshots_status ON json_snapshots (status);

CREATE TABLE operation_journal (
    command_id TEXT PRIMARY KEY,
    operation_type TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    result_json TEXT NOT NULL,
    revision_after INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE project_sessions (
    session_id TEXT PRIMARY KEY,
    client_kind TEXT NOT NULL DEFAULT 'api',
    status TEXT NOT NULL CHECK (status IN ('active', 'closed', 'superseded', 'expired')),
    started_at TEXT NOT NULL,
    last_heartbeat_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE INDEX idx_project_sessions_status ON project_sessions (status);

CREATE TABLE recovery_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    base_revision INTEGER NOT NULL CHECK (base_revision >= 1),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded_by_save', 'discarded')),
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX idx_recovery_snapshots_status ON recovery_snapshots (status, created_at);

CREATE TABLE file_operation_journal (
    operation_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending', 'committed', 'aborted')),
    target_relative_path TEXT NOT NULL,
    expected_sha256 TEXT NOT NULL,
    asset_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    committed_at TEXT
);
CREATE INDEX idx_file_operation_journal_status ON file_operation_journal (status);
