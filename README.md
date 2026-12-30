# 2dvds — 二维动画生产软件

仓库根目录：`C:\Users\admin\Documents\2dvds`。Windows 本地运行，技术栈按批准《路线设计》固定：React + TypeScript + Vite + Ant Design + Konva + SVG + GSAP（前端），FastAPI + Pydantic v2 + SQLite（后端）。

## 当前进度

- **阶段 1A-1（纯底层内核与 Schema）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-1.md`。
- **阶段 1A-2（基础持久化与最小 API）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-2.md`。
- **阶段 1A-3（可靠性机制）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-3.md`。
- **阶段 1A-4（前端基础接入与 1A 统一验收）：已完成并通过全部测试与浏览器实测**，详见 `docs/stage-reports/1A-4.md`。
- **阶段 1A 全部完成**；1B（字体扫描/导入预览与正式桌面工作区，**不含角色基础编辑**）已按 T1→T4 顺序开发完成并通过统一门禁与真实 Chrome 全流程验收，详见 `docs/stage-reports/1B.md`。
- **阶段 2（素材库基础 + 角色资产与角色装配）：已完成并通过 A–K 验收与真实 Chrome 全流程实测**，详见 `docs/stage-reports/2.md`。
- **阶段 3（场景资产 + 动作与表情）：已完成并通过 A–K 验收、统一五步门禁与真实 Chrome 21/21 全流程实测**，详见 `docs/stage-reports/3.md`。
- **当前停点**：阶段 4（文字排版渲染、文字动画与字幕轨）已完成并通过统一验收，停下等待用户确认；未提前开发阶段 5（音频业务/TTS/口型/视频编码导出）业务功能。

## 1B 新增实现内容（已本地提交）

- **数据库迁移与双库分离**：项目库迁移目录 `app/db/project_migrations/`（`0001` + `0002_assets_fonts.sql`，DDL 版本 1→2，业务 `schema_version` 仍为 1；迁移前在线 `pre_migrate` 备份、事务原子执行、失败回滚）；应用级数据库 `DVDS_HOME/app.db`（`app/db/app_migrations/0001_app_core.sql` 与 `0002_system_fonts.sql`，记录最近项目注册表、运行/硬件偏好设置与系统字体扫描缓存——系统字体绝对路径仅存在于本机 `app.db`）。1A 原目录 `migrations/0001_core.sql` 保持不变以兼容 1A 断言。
- **统一素材索引与字体后端**：`asset_index_service` 维护 `assets`/`asset_revisions`/`asset_references` 及索引查询（分页走 `idx_assets_type` 等 SQL 索引）；`font_service` + `font_metadata` 支持系统字体注册表+目录扫描（TTF/OTF/TTC `face_index`/可变字体 `fvar`/`fsType`/name 许可文本与 URL、`.fon` 标记不支持、按 `size+mtime` 增量缓存）、流式 `multipart` 上传导入（仅 `.ttf/.otf/.woff/.woff2`，默认 50MB 上限、magic+fontTools 校验、SHA-256 去重、`<font_asset_id>_v1.<ext>` 落盘、`file_operation_journal` 对账）。
- **字体许可与引用保护铁律**：导入必须显式勾选「我已自行核对字体的来源与使用/分发许可条款（本确认仅作操作记录，不代表软件出具授权结论）」（未勾选后端返回 `422 LICENSE_REVIEW_CONFIRMATION_REQUIRED` 且零落盘）；勾选仅写 `user_reviewed_at` 时间戳；缺失检测区分 `resolved/missing/version_mismatch` 绝不静默替换；默认字体引用保护（移除返回 `409 FONT_IN_USE` 与引用清单）；预览接口每次校验 SHA-256 防止文件被外部篡改后悄悄换脸；系统字体只登记身份引用不复制文件。
- **硬件与编码器策略**：`system_service` 只读硬件画像（CPU 逻辑核、内存、显卡/驱动/显存并标记虚拟适配器，不启动 FFmpeg/GPU 程序）；`encoder_policy` 纯函数 `auto` 回退决策（NVENC→QSV→AMF→libx264 + 1 帧自检规则 + `yuv420p/bt709`），明确「编码加速实际应用在第 7 阶段导出」。
- **完整桌面工作区前端**：顶部菜单（文件/编辑/项目/视图/工具设置）、左侧严格 6 项导航（除项目主页外 5 项为 `ModulePlaceholderPage` 标注「未实现 · 计划阶段 X」）、可折叠左右侧栏、底部状态栏；项目主页 4 个 `React.lazy` 子标签（概览设置、备份恢复与自动保存、字体管理、路径健康与硬件配置）；支持自动保存、崩溃恢复三选与关闭三选、409 冲突弹窗与重载预览、Ctrl+S/Ctrl+Z/Ctrl+Y。
- **单端口生产部署与跨机脚本**：`scripts/start_app.ps1` 在 `8000` 端口单进程同时托管 `frontend/dist` 静态资源（SPA fallback，`/api` 未命中返回 JSON 404）与后端接口；`scripts/setup_windows.ps1`（支持 `-DryRun` 与 `-PythonExe`，多途径探测 Python 3.11/3.12）、`dev_backend.ps1`、`dev_frontend.ps1`。详见 `docs/development.md` 中的《Windows 跨机部署指南》。
- **性能优化实测**：字体扫描去掉重复 `Path.resolve()` 并对未缓存字体并发预计算 SHA-256，本机 548 字体文件冷扫描由 5650.73 ms 降至 1935.41 ms，缓存命中二次扫描由 3122.35 ms 降至 709.69 ms。原始数据见 `docs/stage-reports/1B-benchmark-raw.json`。

## 1A-4 新增实现内容

- 前端统一 API 客户端 `frontend/src/api/client.ts`：完整类型定义（`src/api/types.ts`）、`X-Request-ID` 自动注入与透传、`ErrorResponse` 结构化映射为 `ApiClientError`、`warnings` 回调、超时与网络错误区分，封装 1A-2/1A-3 全部 18 个接口方法。
- 前端撤销/重做纯内核 `frontend/src/editor/history.ts` 与 `patch.ts`：不可变字段补丁、精确恢复新增/删除键、逆序反向回放、上限 100 步、`merge_key` 500ms 滑动窗口合并与首尾折叠、净零变化剔除、新编辑清空 redo、`clear()` 双栈清空不改外部数据。
- 最小 Ant Design 联调页（`src/App.tsx`，明确标注非最终桌面 UI）+ Vite `/api` 代理（默认转发至 `http://127.0.0.1:8765`）。
- 一键验收脚本 `scripts/run_tests.ps1` 升级为 5 步门禁（Schema 导出、后端 pytest、前端类型检查、前端 Node 测试、Vite 生产构建）。

## 1A-2 新增实现内容

- `AppConfig`（`DVDS_HOME` 可覆盖）、脱敏 JSON 日志（`request_id` 贯穿）、Windows 保留名/尾随点空格检查与 junction `resolve()` 越界防护。
- SQLite 连接（`WAL + synchronous=FULL + foreign_keys=ON + busy_timeout=5000`）、版本化迁移器（SHA-256 防篡改 + 高版本数据库拒绝降级打开）、`0001_core.sql` 建立 8 张核心表。
- `ProjectService`：新建（拒绝覆盖非空目录）、打开、读取、保存（`project_meta.revision` 乐观锁 + `command_id` 幂等去重与 `COMMAND_CONFLICT` 防护）、正常关闭。
- JSON 快照：`project.json` 带 `_snapshot` 头原子写入；快照写失败保留 DB 提交并返回 `SNAPSHOT_EXPORT_FAILED` 警告，重开或幂等重放时从 DB 自动修复；手工篡改 `project.json` 不会反噬数据库。
- 最小 FastAPI：`/api/v1/health` 与 `/api/v1/projects*` CRUD 路由，统一 `ErrorResponse` 错误契约与 `X-Request-ID`。共 62 份 JSON Schema。

## 1A-1 已实现内容

- 纯时间内核（Python `Fraction` / 前端 `BigInt` 精确分数）：整数微秒、整数帧号、整数采样索引分轨存储；半开区间重叠；`1/fps_num` 微秒整数精确刻度加速重叠检测。
- 纯变换内核：Konva `offset` 锚点语义、统一变换组合顺序、父子世界矩阵、跨父级矩阵级无损重挂载、循环与缺失父级检测、显示尺寸到 `scale_x/scale_y` 换算。
- 插件注册内核：类别隔离、接口主版本校验、强类型 `BaseSchema` 参数模型绑定。
- 严格核心 JSON Schema：52 份已导出至 `contracts/schemas/`，含判别联合时间轴事件与默认关闭的外部模型开关契约。
- 前后端共享黄金测试向量：`contracts/vectors/`。

## 单端口快速运行（阶段 1B 正式工作区）

首次或更新代码后执行 `frontend` 下的 `npm run build`，然后在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_app.ps1
```

默认监听 `http://127.0.0.1:8000/`，单进程同时服务前端页面与 `/api`。跨机首次配置见 `docs/development.md` 中《Windows 跨机部署指南》。

## 快速运行测试

环境准备（已完成时跳过）：

```powershell
cd C:\Users\admin\Documents\2dvds\backend
python -m venv .venv   # 本机使用 Python 3.11.18
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
cd ..\frontend
npm ci
```

一键验收（兼容 Windows PowerShell 5.1 与 PowerShell 7，文件已保存为带 BOM 的 UTF-8）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_tests.ps1
```

## 硬约束

- 外部模型/AI/TTS/对齐接口默认 `enabled=False`，未启用时抛 `MODEL_NOT_ENABLED`；不下载模型权重、不装 Torch/CUDA/ONNX、不调用真实外部 API。
- 所有持久化核心 Schema 继承 `BaseSchema`（`extra='forbid'`、`allow_inf_nan=False`、`validate_assignment=True`），禁止 `dict[str, Any]` 字段与自由 `dict` 参数模型。
- SQLite（1A-2 起）是结构化数据唯一事实源；JSON 为指定 revision 的快照/交换格式。字体缺失禁止静默替换，系统字体只引用不复制。
- Git 仅本地提交，无远程仓库、不 push。

---

## 阶段 2（已交付：素材库基础 + 角色资产与角色装配）

- 左侧工作区导航开放 **项目主页 / 角色资产 / 素材库** 三个真实页面；**场景资产、动作与表情** 仍诚实标注「未实现 · 计划阶段 3」，**视频制作** 标注「未实现 · 计划阶段 5」。导航模型为 `WORKSPACE_NAV_ITEMS`（`frontend/src/workspace/navConfig.ts`）。
- **素材库**：仅支持光栅图片 `.png / .jpg / .jpeg / .webp` 上传（Pillow 13.0.0 解码 + `verify()` 真实性校验），文件落盘于项目相对路径 `assets/images/<asset_id>_v<asset_revision>.<ext>`。SHA-256 去重、不可变历史版本替换、标签/`contains_text` 编辑、引用查询、被引用保护（409 `ASSET_IN_USE`）、缺失/篡改完整性检查、ETag/304 预览内容接口。被引用部件固定绑定指定 `(asset_id, asset_revision)`，只有用户显式点击「升级到最新素材版本」并保存角色才会改变绑定。
- **角色资产与装配**：`0003_characters.sql` 将项目 SQLite 迁移版本升至 **v3**（业务 `schema_version` 仍为 **1**）。角色定义支持父子部件树、固定版本素材绑定、非中心锚点、旋转缩放、负 `scale_x` 镜像、`lock_aspect_ratio` 宽高比联动、层序/可见/锁定/不透明度；显示宽高修改只换算为 `scale_x/scale_y`，永不修改 `base_width/base_height`。
- **LOD 共享身份**：`family_id` 标识同一角色家族，`UNIQUE(family_id, lod_label)` 约束不同精细度版本；支持派生 LOD 生成全新 `character_id` 与独立部件 ID、`revision=1`。
- **SQLite 唯一事实源 + 角色 JSON 快照**：每次角色保存递增角色自身 `revision`（不动项目 `project_meta.revision`），提交后原子导出 `characters/<character_id>.json`（带 `_snapshot` 信封）。快照写失败不影响已提交 DB 事实，返回 `snapshot_synced=false` 与 `SNAPSHOT_EXPORT_FAILED` 警告，可手动重试或由打开项目时 `reconcile_character_snapshots` 自动对账修复（绝不用 JSON 反向覆盖 DB）。
- **作用域撤销**：`HistoryScopeManager` 按 `character_assembly:<character_id>` 为每个角色维护独立 `HistoryStack`（100 步上限、500ms 合并窗口），与项目设置栈完全隔离；关闭/切换/另存/恢复备份/载入恢复草稿后清空全部历史栈。未保存角色内存草稿**不做跨进程崩溃恢复**（见 `docs/tech-debt.md` TD-013）。
- **新增固定依赖**：后端 `pillow==13.0.0`，前端 `konva==10.14.0`（原生 Konva + React ref/effect 封装，未引入 `react-konva`）。
- 阶段 2 验收报告与原始证据：`docs/stage-reports/2.md`、`2-benchmark-raw.json`、`2-e2e-raw.json` 与 `docs/stage-reports/screenshots-2/`。


## 阶段 3（已交付：场景资产 + 动作与表情）

- **导航与真实页面**：左侧导航严格保持 `项目主页 / 角色资产 / 场景资产 / 动作与表情 / 视频制作 / 素材库` 6 项顺序；前五项均为真实页面（无「未实现」占位），仅「视频制作」诚实显示「未实现 · 计划阶段 5」且只有返回主页按钮。`LEFT_NAV_ITEMS` 与 `workspaceModel.test.ts` 保持零改动。
- **数据库迁移 v4（业务 `schema_version=1`）**：新增 `0004_scenes_motion.sql` 建立 `scenes`、`scene_nodes`、`scene_timelines`、`character_expression_maps`、`action_presets` 五张表；同事务建新表复制全行重建 `asset_references` 扩展 CHECK（不丢行），扩展 `source_type`（含 `scene_background`/`scene_prop`/`expression_part`）与 `ref_role`（含 `background_image`/`prop_image`）。v1/v2/v3 旧库未确认只读预检不写库，确认后 `pre_migrate` 保护备份并 `atomic_batch=True` 原子升级；v3 备份恢复到 v4 项目自动迁移补空表。
- **场景模型与坐标/变换**：新建场景默认尺寸取项目 `width/height`（奇数/非正尺寸拒绝），三类节点 `background_image`、`prop_image`、`character_instance` 严格跨字段校验与数据库复合外键；支持场景父子层级（防自环/多级环/缺父/跨场景父）、相机（`camera_x/y/zoom/rotation` 观察点语义，`M_view = T(W/2,H/2)·S(zoom)·R(-rot)·T(-cam.x,-cam.y)`）。节点显示宽高只换算 `scale_x/scale_y`（负缩放保留镜像符号，`lock_aspect_ratio` 显式控制联动），永不改 `base_width/base_height`。
- **素材不可变版本钉住与引用保护**：场景背景/道具钉住 `(asset_id, asset_revision)`；素材替换出 v2 后场景仍绑 v1 并提示「有新版本」，显式点升级并保存才改绑 v2 并同步 `asset_references`。引用标签精确显示 `场景「场景名」背景/道具节点「节点名」`；被场景引用素材删除返回 `409 ASSET_IN_USE`，移除登记绝不物理删除磁盘文件；场景引用图移走/篡改在完整性报告报 `missing_file`/`sha256_mismatch`；旧版本 `/content?asset_revision=1` 支持 ETag/304 与字节 SHA-256 校验。
- **角色与节点引用保护**：被场景角色实例引用的角色禁止删除（`409 CHARACTER_IN_USE`，弹窗列出引用场景名/ID/实例数）。删除被时间轴引用的场景节点先提示 `409 SCENE_NODE_REFERENCED_BY_TIMELINE` 及事件 ID 列表，用户确认后传 `remove_orphan_timeline_events=True` 在同一事务内清理事件并令场景与时间轴 `revision` 各 `+1`、两份 JSON 同步落盘。
- **角色表情映射（8 预设）**：仅允许 `normal/happy/sad/angry/surprised/hesitant/afraid/embarrassed` 8 种字面量；支持换部件图（钉版本）、位移/旋转/缩放/不透明度覆盖；独立 `revision` 乐观锁与幂等（不改角色 `revision`）。纯函数 `apply_expression_overrides` 不可变合并；换图版本写入 `asset_references`（`source_type='expression_part'`, `ref_role='component_image'`，按主键去重），移除覆盖时精确回收不再被任何表情引用的行，绝不动 `character_component` 行。
- **场景时间轴与动作模板**：支持 `motion`/`expression`/`camera`（`camera_pan`/`camera_zoom`/`camera_shake` 固定 seed）事件，`microsecond` 与 `frame` 两种 `TimeSpan` 混合存储并按项目 `fps_num/fps_den` 用精确 `Fraction` 判半开区间重叠（29.97fps NTSC 边界不误判）。同 `(target_instance_id, channel)` 硬冲突返回 `409 TIMELINE_OVERLAP_CONFLICT` 并列完整事件对 ID、DB 零写入；双方 `allow_overlap=True` 返回 `TIMELINE_OVERLAP_WARNING` 软提示。`lip_sync` 与 `audio_relative` 本阶段明确拒绝（`TIMELINE_EVENT_KIND_UNSUPPORTED`/422）。内置 ≥6 个只读模板，支持自定义模板 CRUD（时长边界/乐观锁/幂等校验）、按游标铺入与「片段存为模板」（起点归零、时长不变）。
- **确定性求值与同源场景 IR**：`evaluate_timeline_at` 与 `compile_scene_ir` 纯函数输出确定性规范化 JSON（两次 SHA-256 一致、不改入参），motion 支持 `linear`/`ease_in_out`/`ease_out`、状态延续与 `(priority 降序, start 降序, id 升序)` 裁决；表情区间生效、区间外回退 `base_expression`；场景 IR 首节点为 `background` 底色，部件节点 `kind='character_part'`、ID `<node_id>:<component_id>` 避免多实例冲突，矩阵链含相机矩阵与父子/实例/部件局部矩阵。10 条 `timeline_eval_vectors.json` + 3 条 `scene_eval_vectors.json` 在 Python pytest 与前端 Node 双端通过（容差 `<1e-6`）。
- **独立 JSON 快照、对账恢复与生命周期集成**：场景 `scenes/<scene_id>.json` 与时间轴 `scenes/<scene_id>.timeline.json` 带 `_snapshot` 信封（`object_type='scene'/'scene_timeline'`）与各自独立 `revision`，写入 `json_snapshots`；磁盘写失败不阻塞 DB 提交（200 + `snapshot_synced=false` + `SNAPSHOT_EXPORT_FAILED`）并支持 `snapshot-retry`。正常关闭后篡改这两类 JSON，重开自动从 SQLite 重建并弹窗提示 `SCENE_SNAPSHOT_REPAIRED`（DB 不回退，用户自放的普通 JSON 绝不触碰）。手动备份/恢复（含 `pre_restore` 保护备份与幽灵双 JSON 隔离）与「文件 → 另存为…」（新 `project_id`、`origin_project_id` 指向原项目、全部不可变图片版本 SHA-256 一致、副本 JSON 由副本 DB 全新导出）均已在后端与真实浏览器实测。
- **前端实时预览与六作用域撤销**：场景页与动作表情页共用 Konva `ScenePreviewKonva` 预览（图片 Blob LRU 缓存 32MB/256 条，预览不污染草稿 dirty）。支持播放/暂停/停止、游标拖动、`+1帧` 精确 half_even 步进（30fps 连续两帧游标 `33333`、`66667` µs，不卡首帧）。新增 `scene_assembly:`、`scene_timeline:`、`expression_map:`、`action_preset:` 四个独立撤销作用域，与项目设置、角色装配栈互不串栈；关闭/恢复/另存清空全部栈。
- **验收证据与文档**：统一五步门禁全过（Schema 163 份、pytest **131 passed**、Node **49 pass / 0 fail**、`tsc` 0 错误、`vite build` 成功）；真实 Chrome 单端口 8000 CDP E2E **21/21 PASS**（0 未捕获异常、0 `console.error`）；可复现基准 `backend/scripts/benchmark_stage3.py` 自清理临时目录并落盘 `docs/stage-reports/3-benchmark-raw.json`。完整报告：`docs/stage-reports/3.md`、`3-e2e-raw.json`、`docs/stage-reports/screenshots-3/`。

## 阶段 4（已交付：文字排版渲染 + 文字动画 + 字幕轨）

- **数据库迁移 v5（业务 `schema_version=1`）**：新增 `0005_text_subtitles.sql`，首行 `-- dvds:requires-foreign-keys-off` 由 `migrator.py` 在事务外关闭 FK、事务内 12 步重建 `scene_nodes`（增加 `text_json` 列与 `node_kind='text'` 跨字段 CHECK）并在提交前跑 `foreign_key_check`、`finally` 恢复 `foreign_keys=1`；新建 `scene_subtitle_tracks` 与 `subtitle_cues`（引用 `scene_nodes` 复合 FK `ON DELETE RESTRICT`）；`asset_references.source_type` 增加 `'scene_text'`。`0001`–`0004` SQL 零字节改动。
- **文字 Schema 与纯内核**：`SceneNode` 新增 `node_kind='text'` 与 `text: TextNodeContent`（4 种 `text_kind`：`title/subtitle/label/dialogue`）；`TextEntity`/`TextStyle` 原字段保持不变。`text_graphemes.py`（UAX #29 规则子集 grapheme 切分，保护组合音符/ZWJ/VS16/国旗对）、`text_layout.py`（换行、对齐、行高、letter_spacing、auto/fixed 盒、warn/ellipsis 溢出与保底 `'…'`）、`subtitle_srt.py`（UTF-8 BOM/CRLF/多行 SRT 解析序列化）、`subtitle_eval.py`（精确 `Fraction` 锚定/半开重叠/优先级裁决）、`timeline_eval.py`（`typewriter`/`highlight` 求值）与 `renderers/text_render.py`（Pillow FreeType RGBA 光栅）均为纯函数，不修改入参。共享向量 `grapheme_vectors.json`（14 条）与 `text_layout_vectors.json`（12 条）Python/TS 双端逐字段通过。导出 Schema 共 **195 份**。
- **Text Renderer 服务与铁律**：`text_render_service.py` 支持 TTF/OTF/WOFF/WOFF2、系统 `.ttc` `face_index` 与可变字体 `wght` 轴；有界 LRU 缓存（字体元数据/SHA/字宽测量）以 `(path, sha256, face_index)` 为键。字体缺失绝不拿默认字体顶替：batch layout 该项 `ok=false, font_status='missing', layout=None`（同批其他节点照常返回），PNG 样张 `POST .../text-render/preview-png` 返回 `409 TEXT_FONT_MISSING`。`version_mismatch`（SHA 不符）仍按真实文件排版并附 `FONT_VERSION_MISMATCH` 非阻断警告；字重与静态字面不符附 `FONT_FACE_STYLE_DIFFERS` 非阻断警告（不伪造合成粗体）。不支持竖排与复杂连写塑形（阿拉伯等特征列入 `unsupported_features` 并阻断预检）。
- **字幕轨与持久化/快照/保护**：字幕轨挂在场景下，独立 `revision` 乐观锁、幂等 `command_id`（`409 REVISION_CONFLICT` / `409 COMMAND_CONFLICT`），保存不影响 `scenes.revision` 与时间轴 `revision`。同字幕节点硬重叠返回 `409 SUBTITLE_OVERLAP_CONFLICT` 附冲突 cue ID 且 DB/磁盘零改动；双方 `allow_overlap=True` 返回 `SUBTITLE_OVERLAP_WARNING` 软警告；非字幕/不存在目标 `422 SUBTITLE_TARGET_NOT_SUBTITLE`。`anchor_mode='audio_relative'` 未给 `audio_anchor_starts_us` 时绝不按 t=0 激活（预览不激活、预检阻断；负起点报 `AUDIO_ANCHOR_UNRESOLVED`）。字幕 JSON 快照 `scenes/<sid>.subtitles.json`（`object_type='scene_subtitle'`）写失败不丢 DB（200 + `snapshot_synced=false`），`snapshot-retry` 不增 revision，对账自动修复篡改/幽灵文件并隔离进 `backups/orphan_quarantine/`，不碰用户普通 JSON。
- **shift 联动、SRT 与生命周期**：`POST .../subtitles/shift` 单事务平移字幕 `start_us`（或 `offset_us`）及受影响字幕节点上 `motion`/`text` 事件起点，遇负起点或 `frame` span 事件整体回滚 422；SRT 解析接口绝不写库，导出按已保存轨仅含 `enabled=true` 句（整毫秒精确往返、非整毫秒半向上取整到毫秒）。删除被字幕引用文字节点返回 `409 SCENE_NODE_REFERENCED_BY_SUBTITLE`（可确认 `remove_orphan_subtitle_cues=True` 联动清理），被引用字体受 `409 FONT_IN_USE` / `409 ASSET_IN_USE` 保护；`missing-check` `used_by` 覆盖文字节点引用。手动备份/恢复（含 `pre_restore`、恢复后撤销栈清空）与另存为（新 `project_id`、`origin_project_id`、字体二进制 SHA 一致）均实测通过。
- **前端工作区集成**：场景页支持 4 种 `text_kind` 创建、全字段属性面板（含 `text-kind-prop-select`）、显示宽只换算 `scale_x`（锁比例联动 `scale_y`）不改 `base_width`、字体缺失/溢出/省略/不支持字符 Alert、后端真实字体样张 Modal；无登记字体时明确弹窗引导且不盲建。`ScenePreviewKonva` 内 120ms 防抖批量 layout 并按 `seg` 分段 `Konva.Text` 绘制（导入字体受控 `@font-face`、系统字体 CSS family 引用），缺字只画红虚线框与固定警示标签而不画原正文；文字节点默认落点修正到相机观察点附近（`base_width=0.6W`），默认字幕节点落在相机下方（`base_width=0.7W`）。「动作与表情 → 场景时间轴」支持 `text` 类型 `typewriter`/`highlight` 事件与文字 `motion` 事件；第 4 子标签「字幕轨」（`SubtitleTrackTab`）支持游标/±帧预览、增删改、独立撤销栈 `subtitle_track:<scene_id>`（第 7 作用域）、乐观锁 409 弹窗、硬重叠弹窗、shift 弹窗、SRT 导入草稿/导出下载与导出前预检报告 Modal。左导航仍严格 6 项，「视频制作」仍为「未实现 · 计划阶段 5」占位。
- **验收证据与文档**：五步门禁在最终代码上退出码 0（Schema **195** 份、pytest **161 passed**（2 warnings）、Node **60 pass / 0 fail**、`tsc` 0 错误、`vite build` 成功）；真实 Chrome 单端口 8000 CDP E2E **34/34 PASS**（0 未捕获异常、0 `console.error`），覆盖 J.1、J.2 全部 10 子弹、J.3 三选守卫、另存副本核对以及角色实例与文字混排、占位页返回、斜体保存、文字 motion 时间轴与播放/暂停/停止、字幕本地撤销重做、三选放弃与关开清栈补充步骤；纯 CPU 基准落盘 `4-benchmark-raw.json`（`temp_root_removed=true`）。完整报告：`docs/stage-reports/4.md`、`4-e2e-raw.json`、`docs/stage-reports/screenshots-4/`（31 张截图）。

## 阶段 5（已交付待验收：音频与时间轴）

- **范围**：DB v6（`0006_audio.sql`，业务 `schema_version` 仍为 1）、WAV/MP3 音频导入与元数据、音频内容流 ETag/304 与 HTTP Range（206/416）、独立 `revision` 与快照的音轨编辑、时间轴/字幕 `audio_relative` 锚点与删除引用保护（`AUDIO_CLIP_IN_USE` / `unanchor_to_absolute`）、8 视素 `lip_sync` 与角色部件 `viseme` 标记 IR 显隐、默认禁用 TTS/强制对齐适配器契约（503 `MODEL_FEATURE_NOT_CONFIGURED`）、有声同步合成预览（Web Audio `AudioContext` 共享时钟驱动声音、画面 IR、嘴型与字幕）。
- **边界与诚实口径**：「视频制作」模块仍为未实现占位（左导航严格 6 项）；TTS/对齐仅提供禁用接口契约（`device=cpu`），不下载模型、不联网、不启动外部音频进程；MP3 后端元数据/时长采用纯 Python 帧头/Xing/VBRI/逐帧扫描，MP3 波形与播放由浏览器 Web Audio `decodeAudioData` 解码。阶段 7 的 AAC/MP4 编码混流与字幕烧录需另配完整 FFmpeg（本机 Trae 自带 `--disable-everything` 精简 ffmpeg 不可用）。性能全部纯 CPU 实测，不虚报独显加速。
- **验收证据**：统一五步门禁 Schema **212** 份、pytest **196 passed**（0 skip/xfail）、Node `test:core` **74 pass / 0 fail**、`tsc --noEmit` 0 错误、`vite build` 成功；真实 Chrome 单端口 CDP E2E **19/19 PASS**（`uncaughtExceptionsCount=0`、`consoleErrorsCount=0`，15 张截图）；性能基准 `docs/stage-reports/5-benchmark-raw.json`（纯 CPU，`temp_root_removed=true`）。
- 完整报告与数据：`docs/stage-reports/5.md`、`docs/stage-reports/5-e2e-raw.json`、`docs/stage-reports/screenshots-5/`（15 张截图），锁定方案 `docs/stage5-plan.md`（`df2ad15`）。

## 阶段 6（通用 AI/模型适配接口层与外部剧本 Animation DSL）

- **范围与边界**：只做通用适配器接口 + 强类型契约 + `PluginRegistry`（`category="ai_adapter"`）注册 + Windows DPAPI 密钥安全 + 确定性 Mock + 外部模型禁用守卫。**不接入任何真实外部网络 API、不发 HTTP 推理请求、不下载模型权重、不使用真实密钥发起调用**。Mock 输出强制 `mock=true` 并标注「Mock 模拟，未调用真实模型」；外部禁用桩（DeepSeek/OpenAI 兼容/Kimi/Gemini/SDXL/FLUX）即使 `enabled=true` 且填了 `base_url` 与密钥也一律抛 503 `MODEL_FEATURE_NOT_CONFIGURED`。
- **机器级配置与密钥安全**：非密钥 profile 存 `DVDS_HOME/app.db` 的 `app_settings(key='model_adapter_profiles')`（`LATEST_APP_DB_VERSION` 仍为 **2**，默认全部 `enabled=false`）；API Key 用 Windows DPAPI（当前用户域，`CRYPTPROTECT_UI_FORBIDDEN`）加密后原子写入 `DVDS_HOME/secrets/model_api_keys.json`，密码框永不回填、响应只给 `has_api_key/api_key_masked/api_key_source`，日志与错误详情经 `redact_secrets` 脱敏。设备支持 `cpu/cuda/auto` 与 `vram_budget_mb`，显存预算不足按 `allow_cpu_fallback` 明确回退 CPU（`device_fallback=true`）或报 422 `MODEL_DEVICE_UNAVAILABLE`；Mock 实际计算恒为 `device_used='cpu'`。
- **外部剧本 Animation DSL 编译内核**：`schemas/dsl.py` + `core/dsl_compiler.py`（Python 纯函数）与 `frontend/src/modules/motion/dslCompiler.ts`（BigInt 精确分数 + 纯 TS 同步 SHA-256 同构实现），支持秒十进制字符串（非整微秒默认 422 `TIME_PRECISION_OVERFLOW`，显式 `rounding` 或 `align_to='frame'` 才转换）、整数帧 `FrameSpan`、`audio_relative` 秒/微秒偏移、节点 `node_id` 或 `name` 目标解析（同名歧义 422 `DSL_TARGET_AMBIGUOUS`）与确定性 `evt_<sha256>` 事件 ID。共享向量 `contracts/vectors/dsl_compiler_vectors.json`（27 条）Python/Node 双向一致。
- **AI 提案 → 审阅预检 → 本地可撤销草稿 → 手动保存原子落生成记录**：时间轴 AI 弹窗（`TimelineTab` 内，保持动作与表情 5 子标签不变）显式点击启用 `text.mock_dsl` 后生成纯内存候选提案（未启用报 503 `MODEL_NOT_ENABLED`，无法解析报 422 `AI_DSL_UNPARSEABLE` 不编造事件）；「应用到本地草稿」仅改前端 draft 并写入 `scene_timeline` 撤销栈（Ctrl+Z/Ctrl+Y 可撤销重做，不写库）；用户手动「保存时间轴」携带 `ai_origin` 时，后端在同一 `BEGIN IMMEDIATE` 事务内校验 prompt/proposal 哈希与候选事件重编译对账、以当前 DB 权威填充 `context_summary`、推进 `scene_timelines.revision` 并向既有 `operation_journal` 写入 `operation_type='ai_generation_record'` 行（项目 DB 版本保持 **v6**，无 SQL 迁移；`ai_origin=None` 旧路径行为完全不变）。
- **前端入口与导航纪律**：顶部「工具/设置 → 外部模型/AI 工具配置（模型与 AI 适配器）」进入 `ModelAdaptersTab`（无项目与有项目均可配置）；左导航仍严格 6 项（`navConfig.ts` 零改动），「视频制作」仍为占位；动作与表情仍为原 5 个子标签；TTS/强制对齐沿用阶段 5 只读禁用接口（`enabled=false`、503）。
- **关键边界披露**：既有「另存为（save-as）」会清空 `operation_journal`（`DELETE FROM operation_journal`），故 AI 生成记录随命令账本在另存为副本中清空，源项目不受影响；手动备份/恢复为整库 SQLite 备份，生成记录随备份正确回滚。详见 `docs/data-schema.md`、`docs/api.md` 与 `docs/stage-reports/6.md`。

## 阶段 7（已交付待验收：视频制作——分镜串联、整片总时间轴与真实 FFmpeg 导出）

- **范围与入口**：项目 DB 迁移至 **v7**（新增 `0007_video_export.sql` 的 `video_storyboards` 与 `export_jobs` 两表；`app.db` 仍为 v2，FFmpeg 路径配置存 `app.db` KV `machine_ffmpeg_config`）。左导航仍严格 6 项且第 5 项「视频制作」由占位升级为真实 `VideoProductionPage`，含 4 个子标签：**分镜镜头串联**、**整片总时间轴与预览**、**FFmpeg 与编码器自检**、**导出任务与历史**（无项目时也可打开 FFmpeg 子面板配置与自检）。
- **分镜与整片时间轴**：镜头（场景 + `trim_start_us` + `duration_us` + 淡入淡出）在本地草稿编辑，支持上下移、删除、轻量撤销/重做与脏标记；保存时服务端校验区间不超过场景可用时长并钉住 `scene_timeline_revision`（乐观锁 `base_revision` 冲突返回 409 `STORYBOARD_REVISION_CONFLICT`，同 `command_id` 幂等回放）。整片总时间轴按半开区间串联，主游标 `time_us` 与镜头局部 `local_time_us` 精确映射，复用 `ScenePreviewKonva` 预览当前镜头局部帧。
- **FFmpeg 与编码器**：FFmpeg 路径支持 3 种配置方式——①「FFmpeg 与编码器自检」界面粘贴路径并保存（写入 `app.db`）；②环境变量 `DVDS_FFMPEG_PATH`；③系统 `PATH` 中的 `ffmpeg`；另支持候选接口按 `app_settings` / `DVDS_FFMPEG_PATH` / `PATH` / 用户指定 `dir` 列出候选（只查不存不执行）。自检真实运行 `ffmpeg -version`、编码器/解码器列表与 4 种编码器（`libx264` / `h264_nvenc` / `h264_qsv` / `h264_amf`）1 帧试编码自检，决策顺序 `nvenc → qsv → amf → libx264`（按自检通过判定，不按显卡名盲信）；非 CPU 编码中途失败明确回退 `libx264` 并记录 `used_fallback=true` 与 `attempts`。**外部 FFmpeg（gyan GPLv3 essentials 等）只引用本机路径，绝不复制、打包或分发其二进制；不自动联网下载 FFmpeg**。无 `ffprobe` 时用纯 Python MP4 box 解析 + `ffmpeg -f null -` 全片解码双自检。
- **预检、导出与字体纪律**：导出预检（`POST .../export/preflight`）只读零写库，业务不通过也返回 HTTP 200 且 `can_export=false` 并列出 `issues`（项目源目录内/盘符根禁止输出 `EXPORT_DIR_FORBIDDEN`、宽高奇数/超限 `EXPORT_DIMENSIONS_INVALID`、字幕/文字缺项目字体 `EXPORT_FONT_MISSING`、同名已存在且未允许覆盖 `EXPORT_OUTPUT_EXISTS`、MP3 解码器缺失、AAC 缺失、磁盘空间/可写性等）。正式导出 `POST .../exports` 预检不过返回 422 `EXPORT_PREFLIGHT_FAILED`；串行单渲染 worker 逐帧求值并光栅化为 RGBA，经有界 `Queue(maxsize=max(1,min(frame_buffer_count,8)))` 背压送入 FFmpeg stdin（不落 PNG 序列），音频 WAV 纯 Python 解码、MP3 经 FFmpeg 解码统一 PCM 混音限幅后编码 AAC 192k；先写 `.part.mp4` 临时文件，全片解码与 box 核验通过后 `os.replace` 原子落盘并写 `export_jobs` 账本。字幕/文字**只使用项目内已导入字体**光栅烧录（不静默替换系统字体，兼顾字体授权与跨机渲染一致性）；导出进行中关闭项目被 409 `EXPORT_JOB_RUNNING` 拒绝，取消任务清理临时 `.part.mp4` 与临时混音 WAV。
- **纯 CPU 性能实测（优化前后像素 SHA256 完全一致）**：1080p 光栅 mean **76.58 ms**（p95 79.535 ms，优化前 mean 559.716 ms）；960×540、libx264、24fps 48 帧导出 wall **6.798 s**（7.06 fps，优化前 38.795 s），音/视频/容器时长精确 `2000000` μs；30s 4 轨 48kHz 混音 mean **1898.251 ms**（优化前 10487.387 ms）。20 次重复渲染 RGBA SHA256 恒为 `c3e70fb31f32002fd726a39a9c36c27fafe3e6dbf472436be451653abcf033fb`。所有指标纯 CPU 实测，不虚报独显编码加速（本机 `auto` 自检记录另附于基准 JSON，其中 `h264_qsv` 自检通过）。
- **复现命令与报告**：
  - 五步门禁：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_tests.ps1`
  - 基准：`.\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage7.py`
  - 真实 Chrome E2E：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_stage7_e2e.ps1`（可用 `DVDS_TEST_FFMPEG_PATH` 指定含 `libx264` 的 FFmpeg）
  - 报告与证据：`docs/stage-reports/7.md`、`7-benchmark-raw.json`、`7-e2e-raw.json`、`screenshots-7/`，锁定方案 `docs/stage7-plan.md`。
