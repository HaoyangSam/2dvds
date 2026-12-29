# 文字与字体规范（Schema 契约已在 1A-1 冻结，字体管理与排版在后续阶段）

## 1. 字体与色彩、文本框边界（1A-1 已实现 Schema）

- `FontRef`：`{ font_id, source_type: "system" | "project_imported" }`。
- `FontEntity`：区分 `source_type`；`family_name`、`subfamily_name`、`postscript_name`、`weight`（1–1000）、`italic`、`face_index`（支持 `.ttc` 多字面索引）、`is_variable` 与 `wght_min/wght_max`（可变字体必须提供且 `min <= max`）、`font_version`、`expected_sha256`（版本差异核对用）及 `license`。
- `FontLicenseInfo` 只记录客观事实与用户自行核对状态：`fs_type`、`fs_type_flags`、内嵌许可文本/链接、`user_license_note`、`user_reviewed_at`（必须带时区）。
  **绝不包含**“允许商业使用”“允许分发”等布尔授权结论字段（静态测试强制不存在）。
- `FontDependencyReport`：打开项目或换机迁移时检查依赖，每项状态为 `resolved | missing | version_mismatch`，附 `used_by` 位置列表与明确提示建议。
- **字体缺失禁止静默替换**（铁律）：缺失时向用户报告 `FontDependencyReport`，绝不自动改用其他字体导出。系统字体只记录系统引用（family 名 / 文件引用），**不复制、不打包、不分发**系统字体文件；用户导入字体时须展示字体内部许可信息（如 fsType 提示与 name 表许可文本），由用户确认许可范围。

## 2. 文本样式与排版边界

- `TextStyle`：`font: FontRef`、`font_size_px`、`font_weight`、`italic`、`fill_color: ColorValue`（RGBA 0..1）、`stroke`、`shadow`、`opacity`、`letter_spacing_px`、`line_height_ratio`、`align_horizontal`、`align_vertical`、`wrap`、`overflow_policy`（`warn | ellipsis`）。
- 文本框基础几何尺寸仅由 `TextEntity.geometry`（`GeometrySize.base_width/base_height`）表达，`TextStyle` 中不重复放 `box_width/box_height`；`box_mode` 为 `fixed | auto`。内容 `content` 原样保留（中文、Emoji、换行不做破坏原意的规范化）。
- 尺寸与位置复用统一变换内核：`T(x,y)·R·S·T(-anchor*geometry)`。

## 3. 后续阶段规划（尚未实现，不在 1A 提前开发）

- **1B 字体管理第一版**：仅实现字体扫描（跳过系统老式 `.fon` 位图字体；`.ttc` 支持扫描 face_index 与 CSS family 预览，暂不支持上传导入 `.ttc`）、注册、列表、预览（系统字体 CSS family 引用；导入字体 `@font-face` 本地文件 URL）、选择、缺失/版本差异检测与基础配置管理（含 `project_settings.default_font_id` 可空默认值）。字体上传限制 50MB、分块流式写 `.incoming` 临时文件、`fontTools` 校验后接 `file_operation_journal` 落盘命名 `<font_asset_id>_v1.<ext>`。
- **阶段 4 文字排版与绘制**：完整排版引擎、绘制与文字动画届时独立设计实施，1A/1B 不提前实现。
