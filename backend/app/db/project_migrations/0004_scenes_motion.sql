-- 0004_scenes_motion.sql：阶段 3 场景定义、场景时间轴、表情映射与动作模板表
-- 说明：增量新增业务表；asset_references 在同一迁移事务内通过建新表→复制全行→改名方式扩展 CHECK；
-- 不使用 executescript，不执行隐式 COMMIT；业务 project_meta.schema_version 保持 1。

CREATE TABLE scenes (
    scene_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    width INTEGER NOT NULL CHECK (width > 0 AND width % 2 = 0),
    height INTEGER NOT NULL CHECK (height > 0 AND height % 2 = 0),
    bg_r REAL NOT NULL DEFAULT 0.11 CHECK (bg_r >= 0 AND bg_r <= 1),
    bg_g REAL NOT NULL DEFAULT 0.13 CHECK (bg_g >= 0 AND bg_g <= 1),
    bg_b REAL NOT NULL DEFAULT 0.17 CHECK (bg_b >= 0 AND bg_b <= 1),
    bg_a REAL NOT NULL DEFAULT 1.0 CHECK (bg_a >= 0 AND bg_a <= 1),
    camera_x REAL NOT NULL DEFAULT 0,
    camera_y REAL NOT NULL DEFAULT 0,
    camera_zoom REAL NOT NULL DEFAULT 1 CHECK (camera_zoom > 0),
    camera_rotation REAL NOT NULL DEFAULT 0,
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_scenes_updated ON scenes (updated_at);

CREATE TABLE scene_nodes (
    node_id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    node_kind TEXT NOT NULL CHECK (node_kind IN ('background_image', 'prop_image', 'character_instance')),
    name TEXT NOT NULL,
    parent_node_id TEXT,
    asset_id TEXT,
    asset_revision INTEGER CHECK (asset_revision IS NULL OR asset_revision >= 1),
    character_id TEXT REFERENCES characters (character_id) ON DELETE RESTRICT,
    base_expression TEXT NOT NULL DEFAULT 'normal' CHECK (base_expression IN ('normal', 'happy', 'sad', 'angry', 'surprised', 'hesitant', 'afraid', 'embarrassed')),
    base_width REAL NOT NULL CHECK (base_width > 0),
    base_height REAL NOT NULL CHECK (base_height > 0),
    pos_x REAL NOT NULL DEFAULT 0,
    pos_y REAL NOT NULL DEFAULT 0,
    scale_x REAL NOT NULL DEFAULT 1,
    scale_y REAL NOT NULL DEFAULT 1,
    rotation_deg REAL NOT NULL DEFAULT 0,
    anchor_x REAL NOT NULL DEFAULT 0.5 CHECK (anchor_x >= 0 AND anchor_x <= 1),
    anchor_y REAL NOT NULL DEFAULT 0.5 CHECK (anchor_y >= 0 AND anchor_y <= 1),
    lock_aspect_ratio INTEGER NOT NULL DEFAULT 0 CHECK (lock_aspect_ratio IN (0, 1)),
    layer_order INTEGER NOT NULL DEFAULT 0,
    visible INTEGER NOT NULL DEFAULT 1 CHECK (visible IN (0, 1)),
    locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
    opacity REAL NOT NULL DEFAULT 1.0 CHECK (opacity >= 0 AND opacity <= 1),
    UNIQUE (scene_id, node_id),
    CHECK (
        (node_kind = 'character_instance' AND character_id IS NOT NULL AND asset_id IS NULL AND asset_revision IS NULL)
        OR
        (node_kind IN ('background_image', 'prop_image') AND character_id IS NULL AND asset_id IS NOT NULL AND asset_revision IS NOT NULL)
    ),
    FOREIGN KEY (scene_id, parent_node_id)
        REFERENCES scene_nodes (scene_id, node_id) ON DELETE RESTRICT,
    FOREIGN KEY (asset_id, asset_revision)
        REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);
CREATE INDEX idx_scene_nodes_scene ON scene_nodes (scene_id);
CREATE INDEX idx_scene_nodes_character ON scene_nodes (character_id);
CREATE INDEX idx_scene_nodes_asset ON scene_nodes (asset_id, asset_revision);

CREATE TABLE scene_timelines (
    scene_id TEXT PRIMARY KEY REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    duration_us INTEGER NOT NULL DEFAULT 0 CHECK (duration_us >= 0),
    events_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);

CREATE TABLE character_expression_maps (
    character_id TEXT PRIMARY KEY REFERENCES characters (character_id) ON DELETE RESTRICT,
    payload_json TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);

CREATE TABLE action_presets (
    action_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    duration_us INTEGER NOT NULL CHECK (duration_us > 0),
    events_json TEXT NOT NULL DEFAULT '[]',
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE asset_references_v4 (
    source_type TEXT NOT NULL CHECK (source_type IN ('project_font', 'character_component', 'expression_part', 'scene_background', 'scene_prop', 'timeline_audio')),
    source_id TEXT NOT NULL,
    target_asset_id TEXT NOT NULL,
    target_asset_revision INTEGER NOT NULL CHECK (target_asset_revision >= 1),
    ref_role TEXT NOT NULL CHECK (ref_role IN ('font_file', 'component_image', 'prop_image', 'background_image', 'audio_clip', 'effect_file')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_type, source_id, target_asset_id, target_asset_revision, ref_role),
    FOREIGN KEY (target_asset_id, target_asset_revision) REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);
INSERT INTO asset_references_v4 (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at)
    SELECT source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at FROM asset_references;
DROP TABLE asset_references;
ALTER TABLE asset_references_v4 RENAME TO asset_references;
CREATE INDEX idx_ref_target ON asset_references (target_asset_id);
CREATE INDEX idx_ref_source ON asset_references (source_type, source_id);
