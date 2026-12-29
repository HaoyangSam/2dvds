-- 0003_characters.sql：阶段 2 角色定义与部件装配表
-- 说明：仅增量新增表与索引，不修改 0001/0002 任何表结构；业务 project_meta.schema_version 保持 1。
CREATE TABLE characters (
    character_id TEXT PRIMARY KEY,
    family_id TEXT NOT NULL,
    lod_label TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    view_key TEXT NOT NULL DEFAULT 'front',
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (family_id, lod_label)
);
CREATE INDEX idx_characters_family ON characters (family_id);
CREATE INDEX idx_characters_updated ON characters (updated_at);

CREATE TABLE character_components (
    component_id TEXT PRIMARY KEY,
    character_id TEXT NOT NULL REFERENCES characters (character_id) ON DELETE RESTRICT,
    part_type TEXT NOT NULL,
    name TEXT NOT NULL,
    parent_component_id TEXT,
    asset_id TEXT NOT NULL,
    asset_revision INTEGER NOT NULL CHECK (asset_revision >= 1),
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
    UNIQUE (character_id, component_id),
    FOREIGN KEY (character_id, parent_component_id)
        REFERENCES character_components (character_id, component_id) ON DELETE RESTRICT,
    FOREIGN KEY (asset_id, asset_revision)
        REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);
CREATE INDEX idx_comp_character ON character_components (character_id);
CREATE INDEX idx_comp_parent ON character_components (parent_component_id);
CREATE INDEX idx_comp_asset ON character_components (asset_id, asset_revision);
