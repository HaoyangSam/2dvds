-- 0002_system_fonts.sql：系统字体扫描缓存（系统绝对路径只允许存放在应用库此表中，不复制字体文件）
CREATE TABLE system_fonts (
    font_key TEXT PRIMARY KEY,
    family_name TEXT NOT NULL,
    subfamily_name TEXT NOT NULL DEFAULT '',
    postscript_name TEXT,
    full_name TEXT,
    weight INTEGER NOT NULL DEFAULT 400,
    italic INTEGER NOT NULL DEFAULT 0 CHECK (italic IN (0, 1)),
    face_index INTEGER NOT NULL DEFAULT 0 CHECK (face_index >= 0),
    is_variable INTEGER NOT NULL DEFAULT 0 CHECK (is_variable IN (0, 1)),
    wght_min REAL,
    wght_max REAL,
    font_version TEXT,
    fs_type INTEGER,
    fs_type_flags_json TEXT NOT NULL DEFAULT '[]',
    embedded_license_text TEXT,
    embedded_license_url TEXT,
    font_file_path TEXT NOT NULL,
    file_sha256 TEXT,
    file_size INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    supported INTEGER NOT NULL DEFAULT 1 CHECK (supported IN (0, 1)),
    unsupported_reason TEXT,
    scanned_at TEXT NOT NULL
);
CREATE INDEX idx_sysfont_family ON system_fonts (family_name);
CREATE INDEX idx_sysfont_postscript ON system_fonts (postscript_name);
CREATE INDEX idx_sysfont_path ON system_fonts (font_file_path);
CREATE INDEX idx_sysfont_sha ON system_fonts (file_sha256);
