# 数据 Schema 说明（1A-1 ～ 阶段 4）

## 导出与同步保证

- Python 唯一模型定义：`backend/app/schemas/`（全部继承 `BaseSchema`）。
- JSON Schema 导出清单：`app.schemas.build_json_schemas()` 与 `SCHEMA_EXPORTS`（1A-1 为 52 项；1A-2 后 62 项；**1B 全部合约为 108 项**，新增素材索引、项目字体、系统字体、硬件画像/偏好、运行设置、项目预检与健康检查等强类型模型），运行 `backend/scripts/export_schemas.py` 写入 `contracts/schemas/*.json`。
- `pytest` 中的 `test_json_schemas_synced_and_strict` 会比较磁盘文件集合与内容是否与当前模型完全一致，不同步即测试失败。
- 所有实体模型拒绝未知字段（`additionalProperties: false`）、拒绝 `NaN/Infinity`，赋值时也会重新校验。

## 核心模型分组

1. **实体元数据 `EntityMeta`**：`id`（格式 `^[a-z][a-z0-9_]{1,20}_[0-9a-f]{32}$`）、`name`、`schema_version`、`revision`、`created_at`/`updated_at`（必须带时区且 `updated_at >= created_at`）。
2. **几何与变换**：`GeometrySize`（`base_width/base_height`）、`Transform2D`（`x/y/scale_x/scale_y/rotation/anchor_x/anchor_y/lock_aspect_ratio`）、`LayerState`、`DisplaySize`（派生值对象）、`Affine2D`、`HierarchyNode`。
3. **时间跨度**：`TimeSpan` 为 `mode` 判别的 `MicrosecondSpan | FrameSpan`；`SampleSpan`（采样索引区间）；`AudioAnchor`（`absolute | audio_relative`，互斥约束 `audio_clip_instance_id`）；`RationalValue`（强制最简分数且分母 > 0）；`OverlapConflict`（精确分数重叠起止与 `warning_only`）。
4. **项目与色彩**：`ProjectEntity`（主 ID 统一为继承的 `id`，`project_id` 仅为只读 Python property 别名，不重复入库字段；`provenance` 记录另存为来源 `origin_project_id/origin_revision`）。`VideoColorSettings` 将 `working_color_space`（`srgb`）、`output_primaries`（`bt709`）、`output_transfer`（默认 `iec61966-2-1` 即 sRGB 曲线，与 sRGB 原色自洽；亦允许显式 `bt709`）、`output_matrix`（`bt709`）、`pixel_format`（`yuv420p`）独立建模。`ProjectMediaSettings` 分辨率必须为正偶数，音频采样率限 `44100/48000`、声道 `1/2`。
5. **素材与引用**：`AssetEntity`（`type='asset'`，素材种类放 `asset_type`；`sha256` 64 位小写十六进制；`tags` 去重）；`AssetVersion`（不可变版本，相对路径正斜杠且禁止 `..`/盘符/反斜杠）；`ResourceRef`（`project_asset` 必须携带 `asset_id + asset_revision`；`system_reference` 不得绑定项目资产 ID）；`AssetReference`（显式引用来源与用途角色）。
6. **文字与字体**：`TextEntity`（文本框基础尺寸只放在 `geometry`，`TextStyle` 中不再重复定义 `box_width/box_height`，避免两处权威冲突；中文/Emoji 原样存储不规范化破坏）。详见 `text-font-spec.md`。
7. **时间轴事件**：见 `timeline.py` 的 `TimelineEventEntity` 判别联合（`docs/animation-dsl.md` 有说明）。
8. **渲染 IR 纯数据模型**：`RenderSceneSnapshot` 与 `RenderNode`（`kind: background | image | character_part | text | effect`，节点含 `local_matrix`/`world_matrix: Affine2D`、`layer_path`、`asset_ref`、`text: TextRenderPayload | null`、`children` 递归树；`media: ProjectMediaSettings` 内含唯一色彩配置，不重复定义顶层 color）。渲染器仅消费该快照，不连接数据库。

## SQLite 持久化 Schema（1A-2 已落盘并实测）

8 张核心表已由 `0001_core.sql` 创建并通过迁移测试：
1. `schema_migrations`：`version` 主键、`name`、`applied_at`、`checksum_sha256`（每次打开/迁移校验 SQL 文件哈希防篡改）。
2. `project_meta`：单行 `id=1`，`project_id`、`name`、`description`、`schema_version`、`revision`（乐观锁聚合根版本）、`origin_project_id`/`origin_revision`、`created_at`/`updated_at`/`last_opened_at`、`closed_cleanly`。
3. `project_settings`：单行 `id=1`，分辨率/帧率/PAR 各列、色彩五元组独立列、封装/编码器/采样率/声道/音频编码器列、`default_font_id TEXT NULL`。`ProjectMediaSettings` 由此表列组装，不存在第二份可独立修改的 JSON 设置列。
4. `json_snapshots`：`(object_type, object_id)` 唯一，`relative_path`、`schema_version`、`revision`、`content_sha256`、`status`（`pending_export | synced | export_failed`）、`last_error`。
5. `operation_journal`：`command_id` 主键、`operation_type`、`request_fingerprint`（请求载荷 SHA-256）、`result_json`、`revision_after`、`created_at`。
6. `project_sessions`：`session_id`、`client_kind`、`status`（`active | closed | superseded | expired`）、心跳与关闭时间列（1A-3 实现心跳/超时/接管逻辑）。
7. `recovery_snapshots`：`snapshot_id`、`base_revision`、`payload_json`、`status`（`active | superseded_by_save | discarded`）、`resolved_at`。1A-2 已在手动保存同事务中把 active 草稿置为 `superseded_by_save`（1A-3 接入自动保存写入）。
8. `file_operation_journal`：`operation_id`、`status`（`pending | committed | aborted`）、`target_relative_path`、`expected_sha256`、`asset_id` 及时间列（1A-3 测试通用对账，1B 接字体导入）。

### 快照文件格式（`project.json`）

JSON 信封结构为 `{ "_snapshot": { object_type, object_id, schema_version, revision, content_sha256 }, "data": <ProjectEntity JSON> }`。
- `content_sha256` 是 `data` 按 UTF-8、键排序、紧凑分隔符序列化后的 SHA-256。
- 写入采用同目录临时文件 `fsync` + `os.replace` 原子替换。
- 重开项目时若文件缺失、解析失败、版本/SHA 不符或 `json_snapshots` 状态非 `synced`，从 SQLite 重新生成快照并提示 `SNAPSHOT_REPAIRED_FROM_DB`。
- `json_snapshots.content_sha256` 为业务实体规范化序列化哈希（与 `project.json` 原始字节哈希不同，外层有 `_snapshot` 信封）；`status` 三态为 `synced | pending_export | export_failed`，可用 `GET /api/v1/projects/snapshot/status` 与 `POST /api/v1/projects/snapshot/retry` 查询和手动重试，快照失败绝不回滚或覆盖已提交的 SQLite 事实数据。

---

## 阶段 1B 数据库 Schema 与迁移机制（已落盘实测）

### 1. 版本号双轨区分（不可混淆）
- **项目库 DDL 迁移版本**（`schema_migrations` 最大 `version`）：`1`（`0001_core.sql`）→ **`2`**（`0002_assets_fonts.sql`）。由 `app/db/project_migrations/` 目录管理。
- **业务 Schema 版本**（`project_meta.schema_version` / `_snapshot.schema_version`）：**仍为 `1`**（1B 未改变业务聚合根 `ProjectEntity` 结构）。
- 1A 原迁移目录 `app/db/migrations/` 只保留 `0001_core.sql`（保证 1A 原测试 `apply_migrations` 默认返回 1、8 张核心表的断言原样成立）；1B 起 `ProjectService` 使用 `PROJECT_MIGRATIONS_DIR = app/db/project_migrations/`（内含 0001 拷贝与 0002），`schema_migrations.checksum_sha256` 校验 0001 字节与 1A 原文件一致，防止篡改。

### 2. 迁移安全、确认升级、回滚与原子粒度
- **打开 `0001` 旧项目**：默认 `confirm_migration=false` 返回 `409 PROJECT_MIGRATION_REQUIRED`，不修改磁盘任何文件；前端弹窗让用户「取消打开」或「确认升级并打开（先自动备份）」。
- **确认升级流程**：先在项目 `backups/` 目录创建 `pre_migrate` 在线保护备份（切回 `journal_mode=DELETE` 独立文件，含 SHA-256 manifest，实测备份 `max_ver=1`、`integrity_check=ok`）→ 执行迁移 → `PRAGMA integrity_check` 与外键检查 → 写升级前 revision 和快照对账，原 `revision`、`name`、媒体设置与导入字体哈希保持不变，`project.json` 保持 `synced`。
- **SQL 执行原子性粒度（重要设计事实）**：`migrator.py` 不使用 `executescript()`（后者会隐式提交破坏事务回滚），而是将 SQL 文件切分为单条语句，在**单个 `BEGIN IMMEDIATE` 事务**内逐条 `execute`，因此**单个迁移文件内所有语句同生共死**：已注入测试验证在 `0003` 第 1 句建表成功后第 2 句引用不存在表报错时，前一句建出的表被完整回滚、原数据无损，且失败不会留下半打开项目状态。
  - 注意：跨多个迁移文件时，事务边界为**每个 SQL 文件一个事务**；若一次打开有多个待执行文件，后一文件失败不会回滚已提交的前一文件（当前 0001→0002 只有一个待迁移文件，原子性完备；未来若引入多步连续迁移应配合 `pre_migrate` 备份回滚，已记技术债 TD-011）。

### 3. 项目库新增 4 张表与索引（`0002_assets_fonts.sql`）
`project_meta` 等 0001 的 8 张表结构不变，仅新增：

1. **`assets`**（统一素材主表）：`asset_id` 主键、`asset_type`（`image/svg/audio/font/effect/other`）、`owner_character_id`（可空，供后续角色关联）、`current_revision`、`sha256`（64 位 hex）、`byte_size`、`mime_type`、`source`（`user_import/system_reference/created_internal/mock_interface`）、`contains_text`、`tags_json`、`name`、`original_filename`（仅存用户原始文件名 basename）、时间戳。
   - 索引：`idx_assets_sha256`（哈希查重）、`idx_assets_type`（类型分页过滤，1000 行实测查询走索引）。
2. **`asset_revisions`**（不可变资产版本）：复合主键 `(asset_id, asset_revision)`，`relative_path UNIQUE`（正斜杠项目相对路径，如 `assets/fonts/asset_xxx_v1.ttf`），`sha256`、`byte_size`、可空 `width/height/duration_us/sample_rate/channels`、时间戳；外键 `ON DELETE RESTRICT` 保护被引用资产不被误删。
3. **`asset_references`**（跨对象引用账本）：主键 `(source_type, source_id, target_asset_id, target_asset_revision, ref_role)`，`source_type` 限 `project_font/character_component/expression_part/scene_background/timeline_audio`，`ref_role` 限 `font_file/component_image/background_image/audio_clip/effect_file`；外键指向具体 `asset_revisions` 版本。
   - 索引：`idx_ref_target (target_asset_id)` 查某资产被谁引用（删除/替换前返回引用清单）、`idx_ref_source (source_type, source_id)` 查某来源引用了哪些资产；实测均走 `SEARCH ... USING INDEX` 而非 Python 全表循环。
4. **`project_fonts`**（项目字体登记与许可记录）：
   - `source_type='project_imported'`：`font_asset_id` 指向 `assets` 对应字体资产，`relative_path='assets/fonts/<font_asset_id>_v1.<ext>'`。
   - `source_type='system'`：**`font_asset_id=NULL`、`relative_path=NULL`**（系统字体不进 `assets` 表、不复制文件；`expected_sha256` 记录本机扫描到的文件 SHA-256 供跨机 `version_mismatch` 比对，`system_font_key` 关联本机扫描标识）。
   - 字体元数据：`family_name`、`subfamily_name`、`postscript_name`、`weight`、`italic`、`face_index`、`is_variable`、`wght_min/wght_max`、`font_version`、`fs_type`、`fs_type_flags_json`、`embedded_license_text`（name ID 13）、`embedded_license_url`（name ID 14）。
   - 许可核对记录：`user_license_note`（用户自填备注）、`user_reviewed_at`（可空带时区 ISO 时间戳，仅用户勾选确认时写入；**无授权结论布尔字段**）。
   - 索引：`idx_pfont_postscript`、`idx_pfont_family`、`idx_pfont_asset`。

`project_settings.default_font_id`（0001 已预留可空列）与 `asset_references`（`source_type='project_font'` 或默认字体引用关系）在显式设置默认字体时于同一保存事务中更新并递增 `project_meta.revision`。

### 4. 应用级数据库 `DVDS_HOME/app.db`（不存项目业务数据）
- 位置：`DVDS_HOME/app.db`（默认 `%LOCALAPPDATA%\2dvds\app.db`）；首次业务调用才创建，模块导入与 `create_app()` 不建文件；随 `DVDS_HOME` 更换落到新目录。
- 迁移目录：`app/db/app_migrations/`（`0001_app_core.sql` + `0002_system_fonts.sql`，同样复用带 checksum 校验的版本化迁移器）。

| 表 | 来源迁移 | 用途与关键字段 |
|---|---|---|
| `schema_migrations` | `0001_app_core.sql` | 应用库自身迁移版本与 SHA-256 |
| `project_registry` | `0001_app_core.sql` | 最近项目列表：`project_id`、`name`、`root_path UNIQUE`、`last_opened_at`、`last_saved_at`、`last_known_valid`（本机路径记录，换机 `app.db` 不迁移，不影响项目自包含打开） |
| `app_settings` | `0001_app_core.sql` | 键值 JSON 配置：`HardwareAccelerationSettings`（编码器/渲染偏好）与 `AppRuntimeSettings`（`max_font_upload_mb` 默认 50、`autosave_enabled` 默认 true、`autosave_interval_sec` 默认 60、`include_imported_fonts_in_package` 默认 false、`font_preview_cache_budget_mb` 默认 128） |
| `system_fonts` | `0002_system_fonts.sql` | **本机系统字体扫描增量缓存**：`font_key` 主键，字体家族/PostScript/字重/斜体/`face_index`/可变字重/`font_version`/`fs_type` 与内嵌许可文本 URL，以及本机专用的 `font_file_path`（系统绝对路径**只**允许存于此表，不进项目库或 `project.json`）、`file_sha256`、`file_size`、`file_mtime`（按 `size+mtime` 判定缓存命中）、`supported`（`.fon` 为 0）与 `unsupported_reason` |

### 5. 项目目录落盘与文件账本联动
- 导入字体写入流程（`font_service.import_font_upload` 实测代码路径）：许可勾选前置拦截（`confirm_license_reviewed=False` 在创建临时目录前直接抛 `LICENSE_REVIEW_CONFIRMATION_REQUIRED`，零临时文件）→ 接口层 `Content-Length` 预检（预留 128KB multipart 开销）+ 流式分块写 `cache/.incoming/<uuid4>.tmp` 精确限额（超限 413 并删除临时文件）→ 清洗文件名取 basename（拒绝空名，仅支持 `.ttf/.otf/.woff/.woff2`，`.ttc` 返回 422 `FONT_COLLECTION_IMPORT_UNSUPPORTED`）→ magic 与 fontTools 解析校验（伪造/损坏/截断返回 422 `FONT_FILE_INVALID`）→ SHA-256 查重（命中已有 `assets` 资产直接复用 `asset_id` 关联或返回原 `font_id`，`FontImportResult.deduplicated=True`，不重复写盘）→ 新内容走 `file_operation_journal` 写 `pending` → 移动前二次校验临时文件哈希防 TOCTOU 篡改 → `os.replace` 同盘原子移动到 `assets/fonts/<font_asset_id>_v1.<ext>` → 同一事务写入 `assets`、`asset_revisions`、`project_fonts`、`asset_references`（`ref_role='font_file'`）并把账本置 `committed`（失败回滚 DB 并由 `finally` 清理自建 `.tmp` 临时文件）。

---

## 6. 阶段 2 数据库结构（迁移版本 v3，业务 schema_version=1）

- `LATEST_PROJECT_DB_VERSION = 3`；新增迁移文件 `backend/app/db/project_migrations/0003_characters.sql`，只新增表与索引，不改动 0001/0002 表结构。`project.json` 业务 `schema_version` 保持 **1**。
- 数据库文件名由 `backend/app/db/connection.py` 中常量 `DB_FILENAME` 定义（以代码常量为准）。

### `characters` 表
- `character_id` 主键（`chr_<hex>` 形式 ID 前缀按 Schema 约束）、`family_id`、`lod_label`（`UNIQUE(family_id, lod_label)`）、`name`、`description`、`view_key`、`schema_version`、`revision`（角色聚合独立版本号）、`created_at`、`updated_at`。

### `character_components` 表
- `component_id` 主键，`UNIQUE(character_id, component_id)`。
- `character_id REFERENCES characters(character_id) ON DELETE RESTRICT`；复合外键 `(character_id, parent_component_id) REFERENCES character_components(character_id, component_id) ON DELETE RESTRICT`（保证父节点必须属于同一角色）。
- 复合外键 `(asset_id, asset_revision) REFERENCES asset_revisions(asset_id, asset_revision) ON DELETE RESTRICT`：强制部件只能钉住数据库真实存在的不可变素材版本，且被引用版本不能被删。
- 几何与变换字段：`base_width, base_height`（>0 基础几何尺寸）、`pos_x, pos_y`、`scale_x, scale_y`（负值表示镜像）、`rotation_deg`（顺时针角度正）、`anchor_x, anchor_y`（`CHECK` ∈ [0,1]）、`lock_aspect_ratio`（0/1）、`layer_order`、`visible`、`locked`、`opacity`（[0,1]）。

### 角色 JSON 快照契约（`characters/<character_id>.json`）
- 文件结构：`CharacterSnapshotFile`（`_snapshot` 信封字段 `object_type='character'`、`object_id`、`schema_version`、`revision`、`content_sha256` + `data: CharacterDefinition`）。
- `content_sha256` 计算与 `updated_at` 必须同源（后端 `now_dt` 与 `now_dt.isoformat()` 同一时刻生成），保证重算哈希与信封一致。
- `json_snapshots` 行键为角色快照身份，`status ∈ {pending_export, synced, export_failed}`；打开项目时以 SQLite `characters.revision` 与重算哈希为准对账磁盘文件。
- 角色在 `asset_references` 中的引用行：`source_type='character_component'`、`source_id=<component_id>`、`ref_role='component_image'`、`target_asset_id`/`target_asset_revision` 精确指向部件绑定的版本（字段名以 `0001/0002` 建表 DDL 为准）。
- 所有路径字段只存项目相对路径（正斜杠），不存项目绝对路径。


## 7. 阶段 3 数据库结构（迁移版本 v4，业务 `schema_version=1`）

- 迁移文件：`backend/app/db/project_migrations/0004_scenes_motion.sql`；`LATEST_PROJECT_DB_VERSION = 4`；`0001`/`0002`/`0003` 迁移文件内容与哈希保持不变。导出的 JSON Schema 总数为 **163 份**（含阶段 3 场景/时间轴/表情映射/模板 Schema）。

### 五张新表（DDL 要点与代码一致）
1. `scenes`：`scene_id TEXT PRIMARY KEY`、`name`、`description DEFAULT ''`、`width/height INTEGER CHECK (>0 AND %2=0)`、`bg_r/g/b/a`（0..1）、`camera_x, camera_y, camera_zoom (>0), camera_rotation`、`schema_version DEFAULT 1`、`revision CHECK (>=1)`、`created_at, updated_at`；索引 `idx_scenes_updated(updated_at)`。
2. `scene_nodes`：`node_id TEXT PRIMARY KEY`；`scene_id REFERENCES scenes(scene_id) ON DELETE RESTRICT`；`node_kind CHECK IN ('background_image','prop_image','character_instance')`；`parent_node_id`；`asset_id, asset_revision`（可空，非空须 `>=1`）；`character_id REFERENCES characters(character_id) ON DELETE RESTRICT`；`base_expression`（限 8 预设字面量）；`base_width/base_height >0`、`pos_x/pos_y`、`scale_x/scale_y`、`rotation_deg`、`anchor_x/anchor_y ∈ [0,1]`、`lock_aspect_ratio ∈ {0,1}`、`layer_order`、`visible/locked ∈ {0,1}`、`opacity ∈ [0,1]`；约束：
   - `UNIQUE(scene_id, node_id)`；
   - 跨字段 CHECK：`character_instance` 必须 `character_id IS NOT NULL AND asset_id IS NULL AND asset_revision IS NULL`；图片节点反之；
   - 复合外键 `FOREIGN KEY (scene_id, parent_node_id) REFERENCES scene_nodes(scene_id, node_id)`（父节点同场景）；
   - 复合外键 `FOREIGN KEY (asset_id, asset_revision) REFERENCES asset_revisions(asset_id, asset_revision)`（钉住真实不可变版本）。
3. `scene_timelines`：`scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`duration_us INTEGER >= 0`、`events_json TEXT NOT NULL DEFAULT '[]'`（存 `TimelineEventEntity` 列表 JSON，支持 `microsecond` 与 `frame` 混排）、`revision INTEGER >= 1`、`updated_at`。
4. `character_expression_maps`：`character_id TEXT PRIMARY KEY REFERENCES characters(character_id) ON DELETE RESTRICT`、`payload_json TEXT NOT NULL`（存 8 预设 `ExpressionMapping` 列表）、`revision INTEGER >= 1`、`updated_at`。
5. `action_presets`（仅存自定义模板）：`action_id TEXT PRIMARY KEY`、`name`、`description DEFAULT ''`、`duration_us INTEGER > 0`、`events_json TEXT DEFAULT '[]'`（`ActionPresetEvent` 列表）、`schema_version DEFAULT 1`、`revision >= 1`、`created_at, updated_at`。

### `asset_references` 扩展（v3→v4 重建保行）
- `source_type` CHECK 全集：`'project_font', 'character_component', 'expression_part', 'scene_background', 'scene_prop', 'timeline_audio'`。
- `ref_role` CHECK 全集：`'font_file', 'component_image', 'prop_image', 'background_image', 'audio_clip', 'effect_file'`。
- 复合外键 `(target_asset_id, target_asset_revision)` 仍指向 `asset_revisions`，`ON DELETE RESTRICT`；主键 `(source_type, source_id, target_asset_id, target_asset_revision, ref_role)` 天然支持同一图片版本被多个表情或多个来源去重引用。
- 阶段 3 写入映射：
  - 场景背景图：`('scene_background', node_id, asset_id, asset_revision, 'background_image')`
  - 场景道具图：`('scene_prop', node_id, asset_id, asset_revision, 'prop_image')`
  - 表情覆盖换图：`('expression_part', component_id, asset_id, asset_revision, 'component_image')`

### 场景与时间轴 JSON 快照契约
- `scenes/<scene_id>.json`：`_snapshot`（`object_type='scene'`, `object_id=<scene_id>`, `schema_version=1`, `revision`, `content_sha256`, `updated_at` 等）+ `data: SceneDefinition`。
- `scenes/<scene_id>.timeline.json`：`_snapshot`（`object_type='scene_timeline'`, `object_id=<scene_id>`, `schema_version=1`, `revision` 为**时间轴自身** `scene_timelines.revision`, `content_sha256`）+ `data`（`scene_id, duration_us, events`）。
- `json_snapshots` 行按 `(object_type, object_id)` 分别登记两类快照；备份恢复、删除场景隔离、另存副本重导出与打开对账均以 SQLite 中各自 revision 与重算哈希为唯一准绳。所有持久化路径字段为项目相对正斜杠路径。

## 8. 阶段 4 数据库结构与文字/字幕契约（迁移版本 v5，业务 `schema_version=1`）

- 迁移文件：`backend/app/db/project_migrations/0005_text_subtitles.sql`；`LATEST_PROJECT_DB_VERSION = 5`；`0001`–`0004` 迁移文件内容与 SHA-256 保持不变。导出 JSON Schema 总数为 **195 份**（新增 `TextNodeContent`、`TextLayoutSegment/Line/Result`、`TextLayoutBatchRequest`、`TextNodeLayoutItem/BatchResponse`、`TextRenderPreviewRequest`、`TextPreflightRequest/Report` 及子模型、`SubtitleCue`、`SubtitleTrackView`、`SaveSubtitleTrackRequest/Result`、字幕快照信封与状态、`SubtitleShiftRequest/Result`、`AudioAnchorOffsetItem`、`SrtParseRequest/Response`、`SrtParsedCue`、`SrtExportRequest`、`TextTimelineEvent` 参数等，并对被扩展模型重导出）。

### 自引用表 12 步重建与 `asset_references` 扩展
- 首行标记 `-- dvds:requires-foreign-keys-off`：由 `migrator.py` 在事务外（autocommit）关闭 `PRAGMA foreign_keys` 后开启 `BEGIN IMMEDIATE`，执行 `PRAGMA legacy_alter_table=OFF` → `ALTER TABLE scene_nodes RENAME TO scene_nodes_old` → 建新 `scene_nodes` → **显式 24 列清单** `INSERT ... SELECT`（旧行 `text_json` 填 `NULL`）→ `DROP TABLE scene_nodes_old` → 重建 3 个索引。提交前在事务内执行 `PRAGMA foreign_key_check`（非空则抛错回滚），提交后 `finally` 恢复 `PRAGMA foreign_keys=ON` 并核验。
- `scene_nodes` 新列与 CHECK：
  - `text_json TEXT`（存 `TextNodeContent` JSON：`{ text_kind: 'title'|'subtitle'|'label'|'dialogue', content, box_mode: 'fixed'|'auto', style: TextStyle }`）；
  - `node_kind` CHECK 扩为 `('background_image','prop_image','character_instance','text')`；
  - 跨字段 CHECK：`text` 必须 `text_json IS NOT NULL AND character_id IS NULL AND asset_id IS NULL AND asset_revision IS NULL AND base_expression='normal'`；非 text 三类节点必须 `text_json IS NULL` 并沿用原角色/图片互斥规则。自引用外键 `(scene_id, parent_node_id) REFERENCES scene_nodes(scene_id, node_id) ON DELETE RESTRICT` 原样保留。
- `asset_references` 用建新表 `asset_references_v5` → 全行复制 → `DROP` → `RENAME` 方式扩展 `source_type` CHECK 到 7 项（新增 `'scene_text'`），`ref_role` 仍用 `'font_file'`。文字节点对**导入字体**写一行 `('scene_text', <node_id>, <font_asset_id>, <font_asset_revision>, 'font_file')`；系统字体只进 `project_fonts` 与 `font_service` 依赖扫描，不产生指向 `asset_revisions` 的虚构行。保存场景差量更新时同步清理已删/换字体节点的旧 `scene_text` 引用行。

### 字幕两张新表（DDL 要点与 `0005` 一致）
1. `scene_subtitle_tracks`：`scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`updated_at TEXT NOT NULL`。**独立 revision**，与 `scenes.revision`、`scene_timelines.revision` 互不影响。
2. `subtitle_cues`：`cue_id TEXT PRIMARY KEY`、`scene_id`、`text_node_id`、`content TEXT CHECK (length BETWEEN 1 AND 100000)`、`span_mode ∈ {'microsecond','frame'}`、`start_us/duration_us`（微秒可空分支，`start_us>=0, duration_us>0`）与 `start_frame/duration_frames`（帧可空分支）二选一互斥 CHECK、`anchor_mode ∈ {'absolute','audio_relative'} DEFAULT 'absolute'`、`audio_clip_instance_id`（`absolute` 必为 NULL，`audio_relative` 必非空串）、`offset_us INTEGER DEFAULT 0`、`priority INTEGER DEFAULT 0`、`allow_overlap`、`enabled`、`note`、`created_at/updated_at`，复合外键 `(scene_id, text_node_id) REFERENCES scene_nodes(scene_id, node_id) ON DELETE RESTRICT`，索引 `idx_subtitle_cues_scene_node(scene_id, text_node_id, start_us)`。
   - `audio_anchor_starts_us`（`AudioAnchorOffsetItem { clip_id, start_us }` 列表）属于**请求级预览/映射参数**，只存于运行时内存或调用参数，**不入 SQLite 事实表**；项目内跨机/重开后的音频锚点映射当前需由用户在字幕轨页右栏重新输入（见报告与 `tech-debt.md` 边界说明）。

### 字幕 JSON 快照与预检/时间轴 Schema 契约
- `scenes/<scene_id>.subtitles.json`：`_snapshot`（`object_type='scene_subtitle'`, `object_id=<scene_id>`, `schema_version=1`, `revision` 为字幕轨自身 `revision`, `content_sha256` 按规范化 `data` 重算）+ `data: { scene_id, cues: [...] }`（与 `SubtitleTrackSnapshotData` 一致）。`json_snapshots` 按 `(object_type='scene_subtitle', object_id=<scene_id>)` 记 `status`（`synced`/`export_failed`）。
- 文字动画事件 `TextTimelineEvent`：`event_kind='text'`、`target_instance_id` 必须为场景内 `node_kind='text'` 的节点，`params.kind` 为 `typewriter`（`channel='typewriter'`，`start_chars`/`end_chars` 整数，`end_chars=None` 取全文 grapheme 数）或 `subtitle_highlight`（`channel='highlight'`，`from_char`/`to_char`/`color`）。时间轴事件 `anchor.anchor_mode='audio_relative'` 与 `lip_sync` 在时间轴保存接口仍返回 422（音频链路未接入）；字幕句自身的 `anchor_mode='audio_relative'` 是字幕轨特性，独立开放。
- 预检 `TextPreflightReport` 字段固定为：`ready`、`scene_id`、`checked_text_node_count`、`checked_subtitle_cue_count`、`missing_fonts`、`version_mismatch_fonts`（非阻断）、`overflow_items`（仅 `warn`）、`ellipsis_truncated_items`（非阻断）、`unsupported_char_items`（含 `characters` 与 `codepoints` 如 `U+XXXX`）、`unsupported_feature_items`、`unresolved_audio_anchor_cues`（存 cue_id 字符串列表）、`warnings`。
- 新增 Pydantic 模型均继承 `BaseSchema`（`extra='forbid'`、拒绝 NaN/Infinity）；字体许可信息仍只有客观事实与用户核对记录，**无任何授权结论布尔字段**。

## 9. 阶段 5 数据库结构与音频/嘴型契约（迁移版本 v6，业务 `schema_version=1`）

### 版本双轨与迁移文件
- `0006_audio.sql`（无 `requires-foreign-keys-off` 标记，随迁移器 `atomic_batch=True` 单事务原子执行，`foreign_keys=ON`）：迁移后 `schema_migrations` MAX=**6**，`LATEST_PROJECT_DB_VERSION == 6`；`project_meta.schema_version`、`project.json` 的 `schema_version` 仍为 **1**。
- 升级路径：v5 项目经 `open_project`（未确认 `allow_migration=False` 拒绝且不改动磁盘库）确认打开后，自动在 `backups/` 生成 `backup_pre_migrate_*.sqlite3`（`integrity_check='ok'`、备份内 `MAX(version)=5`）再原子迁移至 v6。既有 `scenes`、`scene_timelines`、`subtitle_cues`、`character_components` 行逐行保留，旧部件 `viseme` 全为 `NULL`。

### 新增与变更表（DDL 与 `0006_audio.sql` 一致）
- `scene_audio_tracks`：每场景一条音轨聚合行，字段仅 `scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`updated_at TEXT NOT NULL`；拥有独立 `revision`（首次保存为 1），**不与** `scenes.revision` 或 `scene_timelines.revision` 混用。幂等去重由服务层命令幂等机制（与字幕轨一致）处理，不在本表存 `command_id` 列。
- `scene_audio_clips`：
  - `clip_instance_id TEXT PRIMARY KEY`（格式 `acl_<32hex>`），另有 `UNIQUE (scene_id, clip_instance_id)`；`scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE RESTRICT`；
  - 复合外键 `FOREIGN KEY (asset_id, asset_revision) REFERENCES asset_revisions (asset_id, asset_revision) ON DELETE RESTRICT` 钉住不可变音频版本（保证 `asset_revision=2` 替换后旧片段仍按 revision=1 校验采样范围）；
  - `track_lane INTEGER NOT NULL DEFAULT 0 CHECK (track_lane >= 0 AND track_lane <= 15)`；
  - `start_us INTEGER NOT NULL CHECK (start_us >= 0)`、`source_offset_sample INTEGER NOT NULL DEFAULT 0 CHECK (source_offset_sample >= 0)`、`sample_rate INTEGER NOT NULL CHECK (sample_rate > 0)`、`sample_count INTEGER NOT NULL CHECK (sample_count > 0)`；
  - `duration_us INTEGER NOT NULL CHECK (duration_us > 0)`：服务端按 `half_up(sample_count*1_000_000/sample_rate)` 精确计算后落库（客户端伪造的 `duration_us` 会被重算覆盖），非原始独立事实输入；
  - `volume REAL NOT NULL DEFAULT 1.0 CHECK (volume >= 0.0 AND volume <= 2.0)`、`muted INTEGER NOT NULL DEFAULT 0 CHECK (muted IN (0, 1))`、`label TEXT NOT NULL DEFAULT ''`；
  - 索引：`idx_scene_audio_clips_scene_lane_start (scene_id, track_lane, start_us)`。
- `character_components`：通过 `ALTER TABLE character_components ADD COLUMN viseme TEXT` 增加**可空 TEXT 列**（不重建表、老数据为 `NULL`；SQLite 层未加 `CHECK`，合法 8 视素值域由 Pydantic `VisemeName` 与 `LipSyncParams` Schema 层强约束，非法视素返回 422）。
- `asset_references`：音频片段引用素材写入 `source_type='timeline_audio'`、`ref_role='audio_clip'`，复用既有删除引用保护与备份/另存为闭环。

### JSON 快照契约
- 音频轨快照：`scenes/<scene_id>.audio.json`，对应 `AudioTrackSnapshotFile` / `AudioTrackSnapshotData`，`json_snapshots` 表记录 `object_type='scene_audio'`。`revision` 严格对应 SQLite `scene_audio_tracks.revision`；内容含片段数组与 sha256 对账。JSON 仅为指定 revision 的只读快照/交换格式，SQLite 才是唯一事实源；导出失败回写失败状态与 `last_error`，不丢 SQLite 事务，重试路由 `POST .../audio-track/snapshot-retry` 恢复 `synced`。
- 角色快照 `characters/<character_id>.json` 与 `CharacterDefinition` 的 `components[].viseme` 同步持久化（未设置时为 `null`/`None`）。
- 时间轴事件 `anchor`（`Anchor` 模型）在阶段 5 正式启用 `anchor_mode='audio_relative'` 与 `audio_clip_instance_id: str`（`acl_...`）；`lip_sync` 事件的 `params` 为 `LipSyncParams{kind:'lip_sync', viseme: VisemeName}`。

### 新增 Schema 清单与导出
- 阶段 5 在 `contracts/schemas/` 新增 **17 个** JSON Schema（`AudioClip`、`AudioClipInput`、`AudioTrackView`、`SaveAudioTrackRequest`、`SaveAudioTrackResult`、`AudioTrackSnapshotData`、`AudioTrackSnapshotFile`、`AudioTrackSnapshotStatusResponse`、`AudioMetaView`、`TTSRequest`、`TTSResponse`、`AlignmentRequest`、`AlignmentItem`、`AlignmentResponse`、`AudioAdapterConfig`、`AudioAdapterInfo`、`AudioAdaptersStatusResponse`），并更新 `CharacterComponent`、`CharacterDefinition`、`AssetLibraryItem`、`AssetImportResult`、`ReplaceAssetVersionResult` 等 10 个既有 Schema，导出文件总数从 **195 → 212**。
- `AudioMetaView.duration_num/duration_den` 与 `total_samples`、`sample_rate` 满足精确分数关系 `Fraction(num, den) == Fraction(total_samples*10**6, sample_rate)`（约分后两元组按最简比）；所有 `*_us` 与 `sample_*` 字段为 JSON 整数，Pydantic `extra='forbid'` 且禁止 NaN/Infinity。
- `TTSRequest`：`text` 非空、`sample_rate` 合法正整数集合、`speed` 正范围、`audio_format` 枚举（如 `'wav'`）；`AlignmentResponse.items`（`AlignmentItem`）区间满足 `0 <= start_us < end_us` 且顺序不重叠；`AudioAdapterConfig.enabled` 默认 `False`、`device` 默认 `'cpu'`（枚举支持 `'cpu'|'cuda'|'auto'` 配置但默认不启用模型）。
## 10. 阶段 6 数据与持久化契约（项目 DB 保持 v6、App DB 保持 v2，零 SQL 迁移）

- **项目 SQLite 不升版本**：`LATEST_PROJECT_DB_VERSION` 保持 **6**，业务 `project_meta.schema_version` 仍为 **1**；`0001_core.sql`～`0006_audio.sql` 与 `migrator.py` 零改动，`project_migrations/` 无新增 SQL 文件。应用级 SQLite `DVDS_HOME/app.db` 的 `LATEST_APP_DB_VERSION` 保持 **2**，`app_migrations/` 零改动。
- **导出 JSON Schema 数量**：`SCHEMA_EXPORTS` 由阶段 5 的 212 份扩展至 **242 份**（新增 `ModelPluginInfo`、`ModelAdapterProfile`、`ModelAdapterProfilePublic`、`ModelAdapterProfilePutRequest`、`ModelProfileListResponse`、`ModelConnectionTestResult`、`TextGenerationRequest/Response`、`ImageGenerationRequest/Response`、`DslAnchor`、`DslTimelineItem`、`AnimationDslDocument`、`DslResolvedItemInfo`、`DslCompileResult`、`CompileDslRequest`、`DslPreviewResponse`、`AiGenerationOrigin`、`AiGenerationContextSummary`、`AiNodeRefSummary`、`AiAudioClipRefSummary`、`AiGenerationRecord`、`AiGenerationRecordListResponse`、`AiGenerationVerifyResult`、`ModelGenerationMeta`、`AiTimelineProposalRequest/Response` 等；所有新增模型均继承 `BaseSchema` 且强类型嵌套，不使用自由 `dict[str, Any]` 字段）。外部 DSL 向量 `contracts/vectors/dsl_compiler_vectors.json` 共 27 条。

### 10.1 机器级模型配置与密钥存储位置

- **非密钥 profile 配置**：存于 `DVDS_HOME/app.db` 的既有键值表 `app_settings`（`key = 'model_adapter_profiles'`、`value_json` 为 `{profile_key: ModelAdapterProfile}`、`updated_at`），由 `AppDbService.get_model_adapter_profiles()` / `save_model_adapter_profiles()` 读写；通过 `AppService` 的 `app.db` 连接与事务持久化。首次未写入时纯内存合成默认配置（所有 profile `enabled=False`），不在 import 或启动时强写文件。
- **密钥文件（不含明文）**：API Key 经 Windows DPAPI（`CryptProtectData` / `CryptUnprotectData`，当前用户域，`CRYPTPROTECT_UI_FORBIDDEN`，非 `LOCAL_MACHINE`）加密为字节并 base64 编码，通过 `core/atomic_io` 原子写入 `DVDS_HOME/secrets/model_api_keys.json`：
  `{ "<profile_key>": { "ciphertext_b64": "...", "dpapi": "windows_current_user_v1", "updated_at": "<ISO时间>" } }`。
  - 密钥明文**绝不写入** `app.db`、项目 `project.sqlite3`、任何 JSON 快照、`ModelAdapterProfilePublic`（仅 `has_api_key`、`api_key_source`（`none`/`dpapi_store`/`env_var`）、`api_key_masked` 形如 `****xxxx`）或日志/错误详情。
  - 覆盖分支：`api_key` 传 `None` 保留原密钥，非空字符串覆盖，`""` 或 `clear_api_key=True` 清除；非 Windows 平台收到非空 `api_key` 抛 `MODEL_SECRET_STORE_UNSUPPORTED`（422），绝不退化为明文落盘。
  - 环境变量引用：`api_key_env_var` 仅保存大写环境变量名并记录来源 `env_var`，不回传环境变量值。
- **项目目录结构不变**：阶段 6 不新增项目子目录，不把 Mock 图片落盘（`ImageGenerationResponse.persisted=false`、`image_data_uri` 仅内存 data URI），不复制系统字体。

### 10.2 AI 生成记录存于既有 `operation_journal`（与时间轴保存同事务原子提交）

- **复用表结构**：项目库既有 `operation_journal` 表（`command_id` 主键/唯一约束、`operation_type`、`request_fingerprint`、`result_json`、`revision_before`、`revision_after`、`created_at` 等既有列），阶段 6 以 `operation_type = 'ai_generation_record'` 写入 `AiGenerationRecord` JSON。
  - 合成幂等键：`command_id = 'ai_' + sha256('ai_gen:' + req.command_id)[:32]`（35 字符，满足 `^[A-Za-z0-9_-]{8,128}$`），与用户请求自身的 `req.command_id`（`save_scene_timeline` 幂等账本行）不冲突；主键与索引均沿用原表。
- **事务原子性**：`motion_service.save_scene_timeline` 在单个 `BEGIN IMMEDIATE` 事务内完成：
  1. 既有乐观锁（`base_revision` 不符抛 `409 REVISION_CONFLICT`）、`command_id` 幂等/指纹冲突（不符抛 `409 COMMAND_CONFLICT`）与 `validate_scene_timeline_events`（含 `lip_sync`/`audio_relative`/重叠/目标校验）；
  2. 当且仅当 `req.ai_origin` 非空时，服务端核对 `prompt_sha256 == sha256(prompt_text)`（不符 422 `AI_PROPOSAL_INTEGRITY_MISMATCH`）、`proposal_sha256 == canonical_json_sha256(dsl_document)`、并用当前事务内场景节点、音频锚点起点映射和 `fps_num/fps_den` 重新执行 `compile_animation_dsl(doc, semantic_check=True)`，核对 `ai_origin.candidate_event_ids` 为本次重编译事件 ID 与 `req.events` 事件 ID 的子集（不符 422 `AI_PROPOSAL_EVENT_MISMATCH`，整事务回滚，`scene_timelines` 与快照表均不写）；
  3. 用当前密钥集合 `redact_secrets` 脱敏 `prompt_text` 并重算脱敏后文本哈希（防密钥混入 prompt 落库）；由服务端**从当前事务 DB 重读**生成权威 `context_summary`（`scene_id`、`scene_revision`、`fps_num/fps_den`、`node_refs`（id/kind/name/revision）、`audio_clip_refs`（clip_instance_id/asset_id/asset_revision/start_us）），覆盖客户端自报上下文；
  4. 更新 `scene_timelines` 行与 `json_snapshots` 快照登记行（事务内），插入 `ai_generation_record` journal 行（`revision_after` 为本次时间轴新 revision），**一次 COMMIT 同时生效或一起回滚**。事务提交后的 `scenes/<sid>.timeline.json` 快照导出失败仍沿用原 `committed=true, snapshot_synced=false` + `SNAPSHOT_EXPORT_FAILED` 警告语义（DB 事实已成立，生成记录已持久化）。
- **`AiGenerationRecord` 字段**：`record_id`（`"agr_" + sha256("ai_gen_record:" + req.command_id)[:32]`）、`scene_id`、`origin_kind`（`ai_prompt_dsl`/`manual_dsl`/`mock_text_api`）、`profile_key`、`plugin_name`、`provider`、`model_name`、`mock`、`device_used`、`seed`、`prompt_text`（已脱敏）、`prompt_sha256`、`dsl_document`（强类型 `AnimationDslDocument`）、`proposal_sha256`、`applied_event_ids`（`candidate_event_ids` 校验后写入）、`context_summary`（强类型 `AiGenerationContextSummary`）、`timeline_revision_before`、`timeline_revision`、`command_id`、`created_at`。
- **幂等回放**：同 `command_id` 且指纹一致的重放请求不重复写 `scene_timelines` 也不重复插入 journal 行，直接从 `operation_journal` 读回原 `AiGenerationRecord` 挂到 `SaveSceneTimelineResult.ai_generation_record` 返回。
- **旧路径完全不变**：`ai_origin=None`（普通手动编辑保存）不写任何 `ai_generation_record` 行，行为与阶段 5 一致。
- **查询与核验**：`GET .../ai-generations` 用 `WHERE operation_type='ai_generation_record' AND ...` 按 `created_at DESC, rowid DESC` 分页读取并校验属于当前 `scene_id`（limit 1～200，默认 50）；`POST .../ai-generations/{record_id}/verify` 重算 `proposal_sha256` 核对哈希，并按 `applied_event_ids` 检查当前已保存时间轴 `events` 是否仍包含这些事件且内容一致，返回 `proposal_hash_valid` 与 `events_present_in_saved_timeline`；记录不存在返回 404 `AI_GENERATION_NOT_FOUND`。
- **生命周期行为（实测边界）**：
  - **正常关闭与重新打开**：`operation_journal` 存于 `project.sqlite3` 内，关闭重开完整保留，时间轴 `revision` 与生成记录不变。
  - **手动备份与恢复**：备份为 SQLite 在线整库备份，恢复为整库回写（先生成 `pre_restore` 保护备份），因此恢复备份后时间轴 `events`/`revision` 与 `ai_generation_record` 行一并回退到备份时刻。
  - **另存为（save-as）边界披露**：既有 `backup_service.py` 的 save-as 会执行 `DELETE FROM operation_journal` 以重置命令幂等账本，因此副本中 `ai_generation_record` 记录一并清空（副本 `GET ai-generations` 返回 `total=0`，但时间轴事件本身保留）；源项目的生成记录不受影响（TD-037）。

## 11. 阶段 7 数据库结构与视频导出契约（项目 DB 迁移 v7，App DB 保持 v2）

### 11.1 版本与迁移文件
- 项目数据库 `DB_FILENAME = "project.sqlite3"` 的版本常量 `LATEST_PROJECT_DB_VERSION` 从 `6` 升至 **`7`**（`backend/app/db/migrator.py` 仅改该常量值，保护文件 `0001`～`0006` SQL 一字节未动）。迁移脚本 `0007_video_export.sql` **只新增两张表与两个索引**，绝不修改旧表结构或既有行数据。
- 打开 v3/v5 等旧版项目时，既有的「先自动备份原库 → 逐版本应用迁移 → 失败回滚」机制直接升级到 v7（既有测试与阶段 7 新增 `test_v3_database_open_with_migration_confirm_auto_backups_and_upgrades_to_v7` 实测 `PRAGMA user_version == 7`）。
- 全局机器库 `app.db` 版本仍为 **v2**（`LATEST_APP_DB_VERSION` 不变）：阶段 7 的 FFmpeg 机器路径配置保存于既有 `app_settings` 表的 KV 键 **`machine_ffmpeg_config`**（`FfmpegMachineConfig` JSON），编码器模式/偏好编码器沿用既有硬件设置 KV，不新建 App DB 表。

### 11.2 新增两表 DDL 原文（`0007_video_export.sql`）

```sql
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
```

### 11.3 列含义与约束口径
- **`video_storyboards`**：每个项目库只有一行（`CHECK (storyboard_id = 'default')`）。`shots_json` 为 `StoryboardShot[]` 规范数组（字段 `shot_id`、`scene_id`、`scene_timeline_revision`、`trim_start_us`、`duration_us`、`fade_in_us`、`fade_out_us`、`label`）；`revision` 初始为 `1`，每次非幂等回放保存递增 1；`updated_at` 为 ISO8601 时间戳。保存时服务端钉住当前各场景时间轴的 `revision` 写入每个镜头的 `scene_timeline_revision`（用于历史来源记录与前端提示，不改场景时间轴本身）。
- **`export_jobs`**：导出任务账本。`status` 受 CHECK 约束限定为 `pending`/`running`/`succeeded`/`failed`/`cancelled`；`used_fallback` 为 0/1 整型布尔；`file_sha256`、`file_size_bytes`、`selected_encoder` 在导出成功落盘后填写；`requested_options_json` 存规范化后的 `ExportOptions`（含补齐的 `.mp4` 文件名与输出参数），`source_fingerprint_json` 记录导出时的分镜/场景来源指纹，`attempts_json` 记录编码尝试与回退历史（如非 CPU 编码中途失败回退 `libx264` 的两段记录）。临时 `.part.mp4` 路径不入库——只有核验通过并 `os.replace` 原子落盘后的最终 `output_path` 才作为成功产物路径保存。
- **二进制边界**：实际 MP4、临时混音 WAV、PNG、TTF 等二进制文件一律由文件系统与项目 `assets/` 资源目录管理，不入 SQLite BLOB。

### 11.4 生命周期与 JSON 快照关系
- **手动备份与恢复**：沿用既有整库 SQLite 在线备份/回写机制（`POST /api/v1/projects/backup` 与 `POST /api/v1/projects/restore`）。恢复时先生成恢复前保护备份再整库回写，因此 `video_storyboards`（镜头数组与 `revision`）和 `export_jobs` 账本行（含备份之后新增的导出记录会被删除回滚）随整库回到备份时刻状态（阶段 7 T3 测试与 E2E `I.7` 实测验证，含直接只读 SQLite 查询 `COUNT(*)` 核对）。
- **另存为（save-as）**：既有 save-as 使用 SQLite `src_conn.backup()` 做整库复制，再改写新 `project_meta`（新 `id`、`revision=1`）并清理会话/恢复快照与 `operation_journal`。因此 `video_storyboards` 与 `export_jobs` 记录**一并复制**到副本；但历史 `export_jobs.output_path` 仍指向**原项目导出文件路径**（仅作历史记录展示；对副本执行 `verify` 接口时核验器按该 `output_path` 读真实磁盘文件计算 sha256 与解码，文件不存在或不匹配返回 `sha256_matches=false`/`exists=false` 而不伪造成功，对应 T3 `test_save_as_copies_sqlite_including_storyboard_and_export_jobs`）。
- **JSON 快照契约不扩改**：聚合快照文件契约 `ProjectSnapshotFile` 保持阶段 6 既有结构不扩改（分镜与导出账本不塞入既有 JSON 快照聚合模型，SQLite 为这两类数据的唯一事实源）；分镜保存不触碰 JSON 快照聚合契约，恢复/迁移备份的对应关系由整库 SQLite 文件与既有备份元数据保证。
