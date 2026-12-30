-- 0007_video_export.sql：阶段 7 视频制作（分镜镜头串联与导出任务账本）
-- 纪律：只新增表与索引，绝不修改 0001~0006 已有表结构或既有数据。
-- 分镜与导出任务均存于项目 SQLite（唯一事实源），随项目整库备份/恢复自然原子回退；
-- MP4 二进制与临时混音文件只存文件系统指定输出目录，绝不入库。

CREATE TABLE IF NOT EXISTS video_storyboards (
    storyboard_id TEXT PRIMARY KEY CHECK (storyboard_id = 'default'),
    shots_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS export_jobs (
    export_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')),
    output_path TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_sha256 TEXT,
    file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
    selected_encoder TEXT,
    used_fallback INTEGER NOT NULL DEFAULT 0 CHECK (used_fallback IN (0, 1)),
    decision_reason TEXT NOT NULL DEFAULT '',
    requested_options_json TEXT NOT NULL,
    source_fingerprint_json TEXT NOT NULL,
    total_frames INTEGER NOT NULL DEFAULT 0 CHECK (total_frames >= 0),
    encoded_frames INTEGER NOT NULL DEFAULT 0 CHECK (encoded_frames >= 0),
    video_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (video_duration_us >= 0),
    audio_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (audio_duration_us >= 0),
    container_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (container_duration_us >= 0),
    error_code TEXT,
    error_message TEXT NOT NULL DEFAULT '',
    attempts_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_export_jobs_created ON export_jobs(created_at DESC, export_id DESC);
CREATE INDEX IF NOT EXISTS idx_export_jobs_status ON export_jobs(status);
