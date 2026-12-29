-- dvds:requires-foreign-keys-off
-- 0005_text_subtitles.sql：阶段 4 文字节点入场景（scene_nodes.text_json 与 node_kind='text'）、
-- asset_references 增加 source_type='scene_text'、字幕轨聚合表 scene_subtitle_tracks 与 subtitle_cues。
-- 本文件带 dvds:requires-foreign-keys-off 标记：migrator 必须在开启事务前于 autocommit 状态关闭 foreign_keys，
-- 事务内执行全部语句并做提交前 PRAGMA foreign_key_check，提交后恢复原外键状态并复核完整性。
-- 业务 project_meta.schema_version 保持 1。

PRAGMA legacy_alter_table=OFF;

-- 1) scene_nodes 官方 12 步重建（SQLite 3.26+ 在 foreign_keys=OFF + legacy_alter_table=OFF 下不会把新表自引用改写为 _old）
ALTER TABLE scene_nodes RENAME TO scene_nodes_old;

CREATE TABLE scene_nodes (
    node_id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    node_kind TEXT NOT NULL CHECK (node_kind IN ('background_image', 'prop_image', 'character_instance', 'text')),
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
    text_json TEXT,
    UNIQUE (scene_id, node_id),
    CHECK (
        (node_kind = 'character_instance' AND character_id IS NOT NULL AND asset_id IS NULL AND asset_revision IS NULL AND text_json IS NULL)
        OR
        (node_kind IN ('background_image', 'prop_image') AND character_id IS NULL AND asset_id IS NOT NULL AND asset_revision IS NOT NULL AND text_json IS NULL)
        OR
        (node_kind = 'text' AND text_json IS NOT NULL AND character_id IS NULL AND asset_id IS NULL AND asset_revision IS NULL AND base_expression = 'normal')
    ),
    FOREIGN KEY (scene_id, parent_node_id)
        REFERENCES scene_nodes (scene_id, node_id) ON DELETE RESTRICT,
    FOREIGN KEY (asset_id, asset_revision)
        REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);

INSERT INTO scene_nodes (
    node_id, scene_id, node_kind, name, parent_node_id, asset_id, asset_revision, character_id,
    base_expression, base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg,
    anchor_x, anchor_y, lock_aspect_ratio, layer_order, visible, locked, opacity, text_json
)
SELECT
    node_id, scene_id, node_kind, name, parent_node_id, asset_id, asset_revision, character_id,
    base_expression, base_width, base_height, pos_x, pos_y, scale_x, scale_y, rotation_deg,
    anchor_x, anchor_y, lock_aspect_ratio, layer_order, visible, locked, opacity, NULL
FROM scene_nodes_old;

DROP TABLE scene_nodes_old;

CREATE INDEX idx_scene_nodes_scene ON scene_nodes (scene_id);
CREATE INDEX idx_scene_nodes_character ON scene_nodes (character_id);
CREATE INDEX idx_scene_nodes_asset ON scene_nodes (asset_id, asset_revision);

-- 2) asset_references 扩展 source_type='scene_text'（沿用建新表→复制全行→删旧→改名方式）
CREATE TABLE asset_references_v5 (
    source_type TEXT NOT NULL CHECK (source_type IN ('project_font', 'character_component', 'expression_part', 'scene_background', 'scene_prop', 'timeline_audio', 'scene_text')),
    source_id TEXT NOT NULL,
    target_asset_id TEXT NOT NULL,
    target_asset_revision INTEGER NOT NULL CHECK (target_asset_revision >= 1),
    ref_role TEXT NOT NULL CHECK (ref_role IN ('font_file', 'component_image', 'prop_image', 'background_image', 'audio_clip', 'effect_file')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_type, source_id, target_asset_id, target_asset_revision, ref_role),
    FOREIGN KEY (target_asset_id, target_asset_revision) REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);
INSERT INTO asset_references_v5 (source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at)
    SELECT source_type, source_id, target_asset_id, target_asset_revision, ref_role, created_at FROM asset_references;
DROP TABLE asset_references;
ALTER TABLE asset_references_v5 RENAME TO asset_references;
CREATE INDEX idx_ref_target ON asset_references (target_asset_id);
CREATE INDEX idx_ref_source ON asset_references (source_type, source_id);

-- 3) 字幕轨聚合与字幕句表（字幕轨独立 revision；复合外键钉住同场景文字节点行）
CREATE TABLE scene_subtitle_tracks (
    scene_id TEXT PRIMARY KEY REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);

CREATE TABLE subtitle_cues (
    cue_id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL,
    text_node_id TEXT NOT NULL,
    content TEXT NOT NULL CHECK (length(content) >= 1 AND length(content) <= 100000),
    span_mode TEXT NOT NULL CHECK (span_mode IN ('microsecond', 'frame')),
    start_us INTEGER CHECK (start_us IS NULL OR start_us >= 0),
    duration_us INTEGER CHECK (duration_us IS NULL OR duration_us > 0),
    start_frame INTEGER CHECK (start_frame IS NULL OR start_frame >= 0),
    duration_frames INTEGER CHECK (duration_frames IS NULL OR duration_frames > 0),
    anchor_mode TEXT NOT NULL DEFAULT 'absolute' CHECK (anchor_mode IN ('absolute', 'audio_relative')),
    audio_clip_instance_id TEXT,
    offset_us INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    allow_overlap INTEGER NOT NULL DEFAULT 0 CHECK (allow_overlap IN (0, 1)),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (
        (span_mode = 'microsecond' AND start_us IS NOT NULL AND duration_us IS NOT NULL AND start_frame IS NULL AND duration_frames IS NULL)
        OR
        (span_mode = 'frame' AND start_frame IS NOT NULL AND duration_frames IS NOT NULL AND start_us IS NULL AND duration_us IS NULL)
    ),
    CHECK (
        (anchor_mode = 'absolute' AND audio_clip_instance_id IS NULL)
        OR
        (anchor_mode = 'audio_relative' AND audio_clip_instance_id IS NOT NULL AND length(audio_clip_instance_id) > 0)
    ),
    FOREIGN KEY (scene_id, text_node_id)
        REFERENCES scene_nodes (scene_id, node_id) ON DELETE RESTRICT
);
CREATE INDEX idx_subtitle_cues_scene_node ON subtitle_cues (scene_id, text_node_id, start_us);
