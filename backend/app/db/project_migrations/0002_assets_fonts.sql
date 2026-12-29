-- 0002_assets_fonts.sql：阶段 1B 素材索引与项目字体引用表
-- 说明：仅增量新增表与索引，不修改 0001 任何表结构；业务 project_meta.schema_version 保持 1。
CREATE TABLE assets (
    asset_id TEXT PRIMARY KEY,
    asset_type TEXT NOT NULL CHECK (asset_type IN ('image', 'svg', 'audio', 'font', 'effect', 'other')),
    owner_character_id TEXT,
    current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    mime_type TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('user_import', 'system_reference', 'created_internal', 'mock_interface')),
    contains_text INTEGER CHECK (contains_text IS NULL OR contains_text IN (0, 1)),
    tags_json TEXT NOT NULL DEFAULT '[]',
    name TEXT NOT NULL DEFAULT '',
    original_filename TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_assets_sha256 ON assets (sha256);
CREATE INDEX idx_assets_type ON assets (asset_type);

CREATE TABLE asset_revisions (
    asset_id TEXT NOT NULL REFERENCES assets (asset_id) ON DELETE RESTRICT,
    asset_revision INTEGER NOT NULL CHECK (asset_revision >= 1),
    relative_path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    width INTEGER,
    height INTEGER,
    duration_us INTEGER,
    sample_rate INTEGER,
    channels INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (asset_id, asset_revision)
);

CREATE TABLE asset_references (
    source_type TEXT NOT NULL CHECK (source_type IN ('project_font', 'character_component', 'expression_part', 'scene_background', 'timeline_audio')),
    source_id TEXT NOT NULL,
    target_asset_id TEXT NOT NULL,
    target_asset_revision INTEGER NOT NULL CHECK (target_asset_revision >= 1),
    ref_role TEXT NOT NULL CHECK (ref_role IN ('font_file', 'component_image', 'background_image', 'audio_clip', 'effect_file')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_type, source_id, target_asset_id, target_asset_revision, ref_role),
    FOREIGN KEY (target_asset_id, target_asset_revision) REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);
CREATE INDEX idx_ref_target ON asset_references (target_asset_id);
CREATE INDEX idx_ref_source ON asset_references (source_type, source_id);

CREATE TABLE project_fonts (
    font_id TEXT PRIMARY KEY,
    font_asset_id TEXT REFERENCES assets (asset_id) ON DELETE RESTRICT,
    source_type TEXT NOT NULL CHECK (source_type IN ('system', 'project_imported')),
    system_font_key TEXT,
    family_name TEXT NOT NULL,
    subfamily_name TEXT NOT NULL DEFAULT '',
    postscript_name TEXT,
    weight INTEGER NOT NULL DEFAULT 400 CHECK (weight >= 1 AND weight <= 1000),
    italic INTEGER NOT NULL DEFAULT 0 CHECK (italic IN (0, 1)),
    face_index INTEGER NOT NULL DEFAULT 0 CHECK (face_index >= 0),
    is_variable INTEGER NOT NULL DEFAULT 0 CHECK (is_variable IN (0, 1)),
    wght_min REAL,
    wght_max REAL,
    font_version TEXT,
    expected_sha256 TEXT,
    fs_type INTEGER,
    fs_type_flags_json TEXT NOT NULL DEFAULT '[]',
    embedded_license_text TEXT,
    embedded_license_url TEXT,
    user_license_note TEXT NOT NULL DEFAULT '',
    user_reviewed_at TEXT,
    relative_path TEXT,
    original_filename TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_pfont_postscript ON project_fonts (postscript_name);
CREATE INDEX idx_pfont_family ON project_fonts (family_name);
CREATE INDEX idx_pfont_asset ON project_fonts (font_asset_id);
