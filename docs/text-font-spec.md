# 文字与字体规范（Schema 契约在 1A-1 冻结；字体管理 1B 交付；文字排版/文字动画/字幕轨阶段 4 已交付）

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

## 3. 字体管理实现进度与后续边界

- **1B 字体管理第一版（已实现并通过测试与真实浏览器验收）**：完成字体扫描（跳过系统 `.fon` 标记不支持；`.ttc` 支持扫描 `face_index` 与 CSS family 预览，暂不支持上传导入 `.ttc` 并返回明确 422 提示）、系统字体身份登记与项目字体导入注册、分页与家族搜索、预览（系统字体 CSS family 本地引用；导入字体受控 `@font-face` URL，服务端响应前核对磁盘 SHA-256 防篡改换脸）、设为默认字体（写 `project_settings.default_font_id` 并纳入乐观锁与引用保护）、缺失/版本差异三类检测（`resolved/missing/version_mismatch`）与基础配置管理。字体上传上限默认 50MB（可在运行设置调整），分块流式写 `cache/.incoming/` 临时文件、magic+fontTools 校验后接 `file_operation_journal` 落盘为 `assets/fonts/<font_asset_id>_v1.<ext>`。导入必须先勾选核对声明（未勾选 422 零落盘）。
- **阶段 4 文字排版、绘制、文字动画与字幕轨（已交付并通过统一验收，详见 `docs/stage-reports/4.md`）**：
  - **Schema 与场景文字节点**：`TextEntity`/`TextStyle` 在 1A-1 原字段名、类型与约束基础上未改名/删除；`SceneNode` 增加 `node_kind='text'` 与 `text: TextNodeContent`（`text_kind ∈ {title, subtitle, label, dialogue}`、`content` 原样保留换行、`box_mode ∈ {fixed, auto}`、`style: TextStyle`）。非 text 节点携带 `text` 或 text 节点携带 `asset_id`/`character_id`/`base_expression != 'normal'` 均被 Schema 与 SQLite CHECK 双重 422/拒绝。显示宽度修改只换算 `scale_x`（`lock_aspect_ratio=True` 时联动 `scale_y`），`geometry.base_width/base_height` 永不被改写。
  - **排版引擎（纯内核 + FreeType 测量）**：`core/text_layout.py` 支持中文/英文/数字/中英文标点混排、显式 `\n`/`\r\n` 分行、按 grapheme 自动换行、字间距 `letter_spacing_px`、行高 `font_size_px * line_height_ratio`、左/中/右水平对齐与上/中/下垂直对齐（超宽负偏移如实输出不夹 0）、`box_mode='fixed'|'auto'`（auto 计算 `layout_width/layout_height` 不改 `geometry`）。`warn` 溢出保留全文并给出 `overflowed=true` 与 `overflow_px_x/y`；`ellipsis` 按 `max_lines` 截断末行为 `base_width` 内最长前缀 + `'…'`，输出 `truncated=true` 与实际截断 grapheme 数（极端窄框连省略号都放不下时保底 `'…'`）。
  - **Grapheme 保护与不冒充塑形**：`text_graphemes.py` 与 TS 端同源，保护组合音符（如 `e+U+0301`）、ZWJ 家庭/职业 Emoji、Emoji 肤色修饰符、VS16、国旗区域指示符对、CRLF（14 组共享向量 Python/Node 双端一致）。cmap 缺字写入 `unsupported_characters`（`\n`、ZWJ、VS16 不误报）；阿拉伯等复杂连写脚本特征列入 `unsupported_features` 并在预检阻断。
  - **明确不支持的排版能力（不虚标）**：**不支持竖排文字（vertical writing mode）**；**不做 HarfBuzz 级复杂连写塑形**（阿拉伯字母连写变形、印度系复杂合字等不保证字形正确，故检测后阻断而非输出错误字形）；**不伪造合成粗体**——请求 `font_weight` 与绑定静态字面不符时附 `FONT_FACE_STYLE_DIFFERS` 警告并按真实字面字重渲染（可变字体则按 `wght` 轴值设置 FreeType 变体）。
  - **光栅渲染与缓存**：后端 `renderers/text_render.py` + `text_render_service.py` 用 Pillow FreeType 生成 RGBA PNG 样张（支持填充 RGBA、描边宽度/颜色、阴影偏移/模糊、`style.opacity`、分段高亮色；`style.italic=True` 在 Pillow 样张中使用 0.26 系数合成右倾斜切并自动外扩防裁切边距——合成 TTF/非斜体字面无原生斜体轮廓时后端不会静默忽略 italic，前端 Konva 则同时用浏览器 `fontStyle=italic` 渲染；`italic=False` 默认路径画布尺寸与原公式完全一致；外扩描边/阴影边距不裁切，同输入字节确定一致）。LRU 缓存绑定 `(path, file_sha256, face_index)`。`.woff2` 可直接加载；`.ttc` 通过系统字体扫描引用 `face_index` 加载（上传导入 `.ttc` 按 1B 边界仍拒绝）。**不做字体文件烘焙/图集（glyph atlas）**，前端画布直接按后端 layout 行/段偏移用 Konva `Text` 绘制。
  - **缺字体铁律（无任何例外）**：字体文件移走/丢失时 batch layout 该项 `layout=None`（即使设了项目默认字体也不顶替，同批其他节点正常排版）；样张接口返回 `409 TEXT_FONT_MISSING`；前端画布只画红虚线警示框与固定提示 `⚠ 字体缺失（未静默替换）` 而不画原正文，属性面板显示缺字体 Alert 并提供去字体面板/显式换字体入口；预检 `missing_fonts` 非空 `ready=false`。
  - **版本差异诚实提示**：文件 SHA 与登记 `expected_sha256` 不符时 `font_status='version_mismatch'`、附 `FONT_VERSION_MISMATCH` 警告但按真实当前文件排版（预检中非阻断）；E2E 实测改字节后重排并提示。
  - **文字动画与字幕**：时间轴 `text` 事件支持 `typewriter`（channel `typewriter`）与 `subtitle_highlight`（channel `highlight`），文字节点同时支持 `motion` 的 `position/scale/opacity` 淡入平移缩放；字幕轨独立 revision、硬/软重叠裁决、`absolute` 与 `audio_relative`（需给锚点起点映射，未给绝不按 0 激活）锚定、`shift` 联动平移与 SRT 导入导出（导出只含已保存轨 `enabled=true` 的句）均已实现。详见 `docs/api.md`、`docs/animation-dsl.md` 与 `docs/data-schema.md` 第 8 节。
