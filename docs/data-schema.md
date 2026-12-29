# 数据 Schema 说明（1A-1）

## 导出与同步保证

- Python 唯一模型定义：`backend/app/schemas/`（全部继承 `BaseSchema`）。
- JSON Schema 导出清单：`app.schemas.build_json_schemas()` 与 `SCHEMA_EXPORTS`（52 个条目），运行 `backend/scripts/export_schemas.py` 写入 `contracts/schemas/*.json`。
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

## SQLite 持久化 Schema（1A-2 实施，尚未落盘建表）

遵循“SQLite 为唯一事实源、JSON 为指定 revision 快照”原则：
- 实体元数据与关系进结构化列/表；JSON 快照文件头写入 `_snapshot { object_type, object_id, schema_version, revision, content_sha256 }`，打开项目时以 DB 的 `project_meta.revision` 核对快照版本。
- 跨机器/项目迁移保留 `origin_project_id` 与 `origin_revision`，区分“同一事实演进”与“复制后独立分叉”。
- 任何涉及破坏旧项目的迁移必须先执行 SQLite 在线备份，再在事务内应用迁移并验证 `integrity_check`。
