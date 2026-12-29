# 数据 Schema 说明（1A-1）

## 导出与同步保证

- Python 唯一模型定义：`backend/app/schemas/`（全部继承 `BaseSchema`）。
- JSON Schema 导出清单：`app.schemas.build_json_schemas()` 与 `SCHEMA_EXPORTS`（1A-1 为 52 项；1A-2 加入持久化与服务层契约后共 62 项），运行 `backend/scripts/export_schemas.py` 写入 `contracts/schemas/*.json`。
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
