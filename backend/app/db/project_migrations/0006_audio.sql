-- 0006_audio.sql：阶段 5 场景音频轨（独立 revision 聚合）与音频片段实例（整数采样裁剪事实数据），
-- 角色部件新增可空视素标签 viseme（ALTER TABLE 加元数据列，不重建表，老数据为 NULL 行为不变）。
-- 业务 project_meta.schema_version 保持 1，仅数据库迁移版本升至 6。

CREATE TABLE scene_audio_tracks (
    scene_id TEXT PRIMARY KEY REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);

CREATE TABLE scene_audio_clips (
    clip_instance_id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES scenes (scene_id) ON DELETE RESTRICT,
    asset_id TEXT NOT NULL,
    asset_revision INTEGER NOT NULL CHECK (asset_revision >= 1),
    track_lane INTEGER NOT NULL DEFAULT 0 CHECK (track_lane >= 0 AND track_lane <= 15),
    start_us INTEGER NOT NULL CHECK (start_us >= 0),
    duration_us INTEGER NOT NULL CHECK (duration_us > 0),
    source_offset_sample INTEGER NOT NULL DEFAULT 0 CHECK (source_offset_sample >= 0),
    sample_rate INTEGER NOT NULL CHECK (sample_rate > 0),
    sample_count INTEGER NOT NULL CHECK (sample_count > 0),
    volume REAL NOT NULL DEFAULT 1.0 CHECK (volume >= 0.0 AND volume <= 2.0),
    muted INTEGER NOT NULL DEFAULT 0 CHECK (muted IN (0, 1)),
    label TEXT NOT NULL DEFAULT '',
    UNIQUE (scene_id, clip_instance_id),
    FOREIGN KEY (asset_id, asset_revision)
        REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT
);

CREATE INDEX idx_scene_audio_clips_scene_lane_start
    ON scene_audio_clips (scene_id, track_lane, start_us);

ALTER TABLE character_components ADD COLUMN viseme TEXT;
