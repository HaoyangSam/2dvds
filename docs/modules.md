# 模块与目录结构（截至阶段 1B）

## 当前目录树（1B 实际落盘结构）

```
2dvds/
├── .gitattributes / .gitignore / README.md
├── backend/
│   ├── requirements.txt / requirements-lock.txt / pytest.ini
│   ├── app/
│   │   ├── main.py                        # create_app 工厂、41 个 API 路由（含 2 个 include_router）、统一 DomainError 映射、dist 静态与 SPA fallback（导入零副作用）
│   │   ├── core/                          # errors / timebase / transform / config / paths / logging / atomic_io（1A 纯底层）
│   │   ├── api/v1/
│   │   │   ├── fonts.py                   # 12 个字体管理/系统字体扫描/导入/预览/许可 PATCH 接口
│   │   │   └── system.py                  # 7 个硬件画像、运行设置、最近项目、项目健康检查接口
│   │   ├── db/
│   │   │   ├── connection.py              # WAL/FULL 连接与 BEGIN IMMEDIATE 事务
│   │   │   ├── migrator.py                # 语句切分 + 单文件事务迁移器（非 executescript）
│   │   │   ├── migrations/0001_core.sql   # 冻结的 1A 迁移目录（仅 0001）
│   │   │   ├── project_migrations/        # 1B 项目库迁移目录（0001_core.sql + 0002_assets_fonts.sql）
│   │   │   └── app_migrations/            # app.db 迁移目录（0001_app_core.sql + 0002_system_fonts.sql）
│   │   ├── repositories/asset_repo.py     # assets / asset_revisions / asset_references SQL 查询与索引操作
│   │   ├── schemas/                       # 全部继承 BaseSchema（当前共 108 份 JSON Schema 导出）
│   │   ├── services/
│   │   │   ├── project_service.py         # 项目 CRUD/保存/乐观锁/旧版 0001 确认升级（allow_migration）与打开对账
│   │   │   ├── snapshot_service.py        # project.json 信封导出、快照状态查询与重试修复
│   │   │   ├── backup_service.py          # 在线备份、恢复确认与 pre_restore/pre_migrate 保护备份
│   │   │   ├── recovery_service.py        # 自动保存草稿、恢复分档、差异预览合并与放弃/导出
│   │   │   ├── file_journal_service.py    # file_operation_journal 孤儿扫描与隔离/恢复对账
│   │   │   ├── app_db_service.py          # DVDS_HOME/app.db 初始化、最近项目、系统设置与硬件偏好读写
│   │   │   ├── asset_index_service.py     # 统一素材索引业务接口（写入、引用方查询）
│   │   │   ├── font_metadata.py           # fontTools 元数据解析（TTF/OTF/TTC face/fvar/fsType/name 许可）
│   │   │   ├── font_service.py            # 系统字体扫描缓存、流式导入去重、缺失检测、默认字体、预览哈希校验
│   │   │   ├── system_service.py          # 只读硬件画像（注册表/ctypes/CIM 超时读取，不跑 FFmpeg）
│   │   │   ├── encoder_policy.py          # 编码器 auto 回退与自检规则纯函数
│   │   │   └── health_check_service.py    # 项目目录/权限/DB/快照/账本/磁盘 6 项健康检查
│   │   ├── plugins/registry.py / renderers/ / adapters/   # 1A 插件内核、渲染 IR 与默认关闭外部模型接口
│   ├── scripts/
│   │   ├── export_schemas.py / generate_vectors.py / benchmark_kernels.py
│   │   └── benchmark_1b.py                # 1B 性能与安全基准（字体扫描、1000 条索引、并发健康检查、进程清理）
│   └── tests/                             # 13 个测试文件（10 个 1A 原测试零改动 + 3 个 1B 新测试文件），共 71 项 pytest
├── frontend/
│   ├── package.json / tsconfig.json / vite.config.ts / index.html
│   ├── scripts/run-core-tests.mjs         # Node 内置 node:test 运行纯内核与导航/许可契约测试（共 29 项）
│   └── src/
│       ├── App.tsx                        # 1B 桌面工作区：顶部菜单、6 项左导航、左右可折叠侧栏、状态栏、项目会话与恢复/关闭/409 弹窗
│       ├── api/client.ts / types.ts       # 统一 API 客户端（X-Request-ID、ApiClientError、字体 multipart 上传等）
│       ├── core/ / editor/                # 时间/变换纯内核 + patch.ts / history.ts（500ms merge_key 合并撤销栈）
│       ├── workspace/                     # navConfig.ts（6 项导航常量）、draftModel.ts（草稿比较与偶数尺寸校验）、workspaceModel.test.ts
│       └── modules/
│           ├── project/OverviewSettingsTab.tsx   # 概览与媒体规格强类型表单（React.lazy）
│           ├── project/BackupAutosaveTab.tsx     # 快照状态卡/手动备份恢复/自动保存设置（React.lazy）
│           ├── system/HealthHardwareTab.tsx      # 路径健康 6 项 + 硬件画像 + 机器级加速偏好（React.lazy）
│           ├── font/FontPanel.tsx                # 项目字体列表/系统扫描/预览/缺失显式替换/详情抽屉（React.lazy）
│           ├── font/FontImportModal.tsx          # 许可勾选前置门禁 + AntD multipart Upload 导入弹窗
│           ├── font/licenseText.ts               # 锁定勾选文案与 fsType 免责声明常量
│           └── placeholder/ModulePlaceholderPage.tsx # 5 个未实现模块诚实占位页（未实现 · 计划阶段 X）
├── contracts/
│   ├── schemas/                           # 108 份 JSON Schema
│   └── vectors/                           # 前后端共享黄金测试向量
├── docs/                                  # 设计文档、跨机部署指南（development.md）、技术债务与阶段报告
└── scripts/                               # 全部 UTF-8 BOM + CRLF，兼容 Windows PowerShell 5.1 与 pwsh 7
    ├── run_tests.ps1                      # 5 步统一回归门禁（Schema、pytest、tsc、Node test、vite build）
    ├── start_app.ps1                      # 单端口 8000 启动（参数 -HostAddress/-Port/-DvdsHome/-NoBuildCheck）
    ├── setup_windows.ps1                  # 跨机一键环境配置（-DryRun 零副作用、-PythonExe 指定解释器）
    ├── dev_backend.ps1 / dev_frontend.ps1 # 开发模式后端（8765）与前端 Vite（5173）启动脚本
```

## 未提前创建的后续阶段业务目录说明
- 角色部件素材子目录 `characters/parts/`、字体目录 `assets/fonts/`、`scenes/` 与 `cache/.incoming/` 在**新建/迁移打开项目时**由 `ProjectService` 创建（不预建无意义深层目录）。
- `assets/images`、`assets/svg`、`assets/audio`、`assets/effects` 等业务目录留待对应阶段按需创建，避免为每种素材提前生成深层空目录树。

---

## 阶段 2 新增模块索引

### 后端
- `backend/app/db/project_migrations/0003_characters.sql`：`characters`、`character_components` 表与外键/索引；`backend/app/db/migrator.py` 支持 `atomic_batch`。
- `backend/app/schemas/character.py`：`CharacterComponent`、`CharacterDefinition`、`SaveCharacterRequest`、`SaveCharacterResult`、`CharacterSnapshotFile`、LOD 派生与快照状态 Schema。
- `backend/app/schemas/asset_library.py`：素材分页项、版本项、引用项、完整性报告、替换/更新/移除响应 Schema。
- `backend/app/renderers/character_ir.py`：部件树校验 `validate_component_tree`、层序 `component_draw_order`、纯函数 IR 编译 `compile_character_ir`（输出 1A `RenderSceneSnapshot`，`RenderNode.kind='character_part'`）。
- `backend/app/repositories/asset_repo.py`、`character_repo.py`：SQL 访问层（SQL 参数绑定、引用计数与版本行读写）。
- `backend/app/services/asset_service.py`：Pillow 解码校验、SHA-256 去重、不可变版本替换、引用保护、完整性检查、ETag 内容读取。
- `backend/app/services/character_service.py`：角色 CRUD/保存（乐观锁、幂等、引用同步）、LOD 派生、删除与 `asset_references` 清理。
- `backend/app/services/character_snapshot_service.py`：角色 JSON 快照原子导出、`snapshot-retry` 与打开对账 `reconcile_character_snapshots`。
- `backend/app/api/v1/assets.py`、`characters.py`：REST 路由。
- `backend/scripts/benchmark_stage2.py`：阶段 2 可复现性能基准脚本（自动清理临时 `DVDS_HOME` 与项目库）。

### 前端
- `frontend/src/workspace/navConfig.ts`：新增 `WORKSPACE_NAV_ITEMS`（保留 1B `LEFT_NAV_ITEMS` 不动以满足标准 A 零改动测试）。
- `frontend/src/editor/scopeHistory.ts`：`HistoryScopeManager` 多作用域撤销栈容器。
- `frontend/src/modules/character/characterDraftModel.ts`：角色草稿纯函数操作（添加/删除/移动部件、显示尺寸换算 `scale`、镜像、锁定比例、钉住版本升级），只改本地草稿不动 `base_width/base_height`。
- `frontend/src/modules/library/previewCache.ts` + `useAssetPreviewBlob.ts`：以 `(asset_id, asset_revision)` 内容版本为键的模块级 LRU `Blob` 缓存（默认 `32MB / 256` 条，超预算或超条数自动淘汰；各 React 实例独立 `URL.createObjectURL` 并在卸载时 `revokeObjectURL`）。
- `frontend/src/modules/library/AssetLibraryPage.tsx`：上传、搜索分页、替换新版本、历史版本、引用弹窗、移除登记、完整性检查。
- `frontend/src/modules/character/CharacterAssemblyPage.tsx`（默认导出）：角色列表/新建/派生 LOD/删除、Konva `Stage/Layer/Group/Image/Transformer` 画布、部件树与属性面板、素材版本钉住与升级、快照状态与重试、未保存切换三选守卫、409 冲突弹窗，暴露 `CharacterEditorHandle` 供全局快捷键分发。

### 目录落盘规则说明
- 1B 遗留的根级空目录 `characters/parts/` 与 `assets/fonts/` 保持原样不删；阶段 2 **不**在 `characters/parts/` 或 `assets/characters/parts/` 存图片二进制，避免与角色 JSON 快照混放或创建多余空目录。所有光栅素材图片统一落 `assets/images/<asset_id>_v<rev>.<ext>`。


## 阶段 3 新增模块索引

### 后端
- 数据库与迁移：`backend/app/db/project_migrations/0004_scenes_motion.sql`（`migrator.py` `LATEST_PROJECT_DB_VERSION=4`，0001–0003 文件 SHA-256 未动）。
- Schema：`schemas/scene.py`（`SceneDefinition`、`SceneNode`、`CameraState`、保存/视图请求响应、JSON 快照信封）、`schemas/motion.py`（时间轴保存视图、表情映射与覆盖、内置/自定义 `ActionPreset` 与 `ActionPresetEvent`）；`schemas/asset.py` 扩展 `source_type`/`ref_role` 字面量。
- 纯内核：`core/timeline_eval.py`（`evaluate_timeline_at`、`validate_scene_timeline_events`、`apply_expression_overrides`）、`core/action_presets.py`（内置 ≥6 模板、`instantiate_action_preset`、`preset_from_timeline_events` 片段存模板）、`renderers/scene_ir.py`（`compile_scene_ir`）；1A 时间分数与变换矩阵内核复用不改。
- 仓储与服务：`repositories/scene_repo.py`（五表 SQL 读写与 `asset_references` 同步）、`services/scene_service.py`、`services/scene_snapshot_service.py`（双快照导出、重试、对账、隔离）、`services/motion_service.py`（时间轴、表情映射、动作模板 CRUD）；`project_service.py` / `backup_service.py` 接入场景对账、备份恢复 v3→v4 迁移与幽灵双 JSON 隔离、另存副本场景快照重导出。
- API 路由：`api/v1/scenes.py`（12 个端点）与 `api/v1/motion.py`（9 个端点），注册于 `app/main.py`。
- 测试：`tests/test_stage3_t1_core.py`（11 项迁移/Schema/纯函数/共享向量测试）、`tests/test_stage3_scenes.py`（8 项场景全链路测试）、`tests/test_stage3_motion.py`（7 项表情/时间轴/模板/全生命周期测试）、`tests/test_stage3_acceptance_supplement.py`（5 项 T5 细分子项补充验收：D.3 标签与移除保留磁盘、D.4 场景引用图缺失/篡改、E.5 双 JSON 隔离与 DB 清理、H.1 shake 种子与规范化 SHA-256、I.1 多 LOD+五表精确恢复+双幽灵 JSON 隔离）；基准脚本 `backend/scripts/benchmark_stage3.py`。
- 契约共享向量：`contracts/vectors/timeline_eval_vectors.json`（10 条）、`contracts/vectors/scene_eval_vectors.json`（3 条）；导出 Schema 共 **163 份**。

### 前端
- 类型与客户端：`api/types.ts`、`api/client.ts` 新增阶段 3 类型与场景/时间轴/表情映射/模板 API 封装及快照对账字段。
- 纯模型与草稿：`modules/motion/sceneEvalModel.ts`（TS 端时间轴求值、场景 IR 编译、矩阵与确定性 shake）、`modules/motion/stage3DraftModel.ts`（场景草稿增删/重设父/显示尺寸换算/显式升级素材版本、时间轴草稿增删改与片段存模板、模板铺入、表情映射草稿校验合并、显式舍入帧号换算等游标纯函数）；`editor/scopeHistory.ts` 新增 4 个作用域 key 构造函数。
- 页面与画布：`modules/scene/ScenePreviewKonva.tsx`（共享 Konva 预览组件）、`modules/scene/SceneAssemblyPage.tsx`（场景列表/新建/删除、画布拖拽、节点树与属性面板、父子/相机/显示宽高/镜像锁比例编辑、素材版本钉住与升级、快照重试、时间轴引用节点删除确认、编辑器 handle 快捷键集成）、`modules/motion/MotionExpressionPage.tsx`（`角色表情映射` 与 `场景时间轴` 两个子标签：8 预设表情覆盖编辑与预览；时间轴轨道列表/游标/播放暂停停止/±帧步进/事件属性编辑/模板铺入/片段存模板/409 硬重叠与 409 乐观锁冲突弹窗）。
- 生命周期与导航：`App.tsx` 接入 6 项 `WORKSPACE_NAV_ITEMS` 中 5 个真实页路由、未保存切换/关闭三选守卫、快捷键分发、六作用域清栈、`open-snapshot-repair-notice` 快照修复提示弹窗；`modules/character/CharacterAssemblyPage.tsx` 增加 `CHARACTER_IN_USE` 引用场景详情弹窗（`char-in-use-error`）；`workspace/navConfig.ts` 将 `scenes`、`motions` 标为已实现并保留 `LEFT_NAV_ITEMS` 不动。

### 验收脚本
- `scripts/run_stage3_e2e.ps1` + `scripts/stage3_e2e_cdp.mjs`：一键创建临时 `DVDS_HOME` 与 PIL 测试图，在 8000 单端口起生产服务并启真实 Chrome（9333 CDP），执行 21 步全流程浏览器验收，落盘 `docs/stage-reports/3-e2e-raw.json` 与 `docs/stage-reports/screenshots-3/*.png`，结束后关闭服务与浏览器、删除临时目录（失败时保留 progress JSON 供诊断并删除失败截图残留）。

## 阶段 4 新增模块索引

### 后端
- 迁移：`backend/app/db/project_migrations/0005_text_subtitles.sql`（首行 `-- dvds:requires-foreign-keys-off`）；`backend/app/db/migrator.py` 支持标记迁移的事务外 FK 开关、事务内 `foreign_key_check` 与 `finally` 恢复，`LATEST_PROJECT_DB_VERSION = 5`。
- Schema：`schemas/text.py`（`TextNodeContent`、排版结果、`TextLayoutBatchRequest`/`TextNodeLayoutBatchResponse`、`TextRenderPreviewRequest` 等，`TextEntity`/`TextStyle` 原字段不变）；`schemas/text_api.py`（`TextPreflightRequest`/`TextPreflightReport` 等预检模型）；`schemas/subtitle.py`（`SubtitleCue`、`SubtitleTrackView`、`SaveSubtitleTrackRequest/Result`、`SubtitleTrackSnapshotData/File`、`SubtitleTrackSnapshotStatusResponse`、`SubtitleShiftRequest/Result`、`AudioAnchorOffsetItem`、`SrtExportRequest`、`SrtParseRequest`、`SrtParseResponse`、`SrtParsedCue`）；`schemas/scene.py`（`SceneNodeKind` 增 `'text'`、`SceneNode.text`、`SaveSceneRequest.remove_orphan_subtitle_cues`、`SaveSceneResult.removed_subtitle_cue_count`）；`schemas/timeline.py`（`typewriter`/`highlight` 文字事件参数与 `TextTimelineEvent`）；`schemas/motion.py` 放开 `'text'` 事件列表与预览透传字段。导出 Schema 共 **195 份**。
- 纯内核与光栅：`core/text_graphemes.py`、`core/text_layout.py`、`renderers/text_render.py`、`core/subtitle_srt.py`、`core/subtitle_eval.py`、`core/timeline_eval.py`（扩 `text`）、`renderers/ir.py`（`TextRenderPayload`）与 `renderers/scene_ir.py`（文字节点 IR、字幕激活与文字动画求值）。共享向量 `contracts/vectors/grapheme_vectors.json`（14 条）与 `text_layout_vectors.json`（12 条）。
- 仓储与服务：`repositories/scene_repo.py`（`text_json` 读写、差量节点 upsert/删除、`scene_text` 字体引用）；`services/subtitle_service.py`（字幕轨 CRUD/乐观锁/幂等/重叠/shift/SRT/快照/对账辅助）；`services/text_render_service.py`（字体解析与 SHA 核对、可变轴、LRU 缓存、batch layout、Pillow PNG 样张（含 `italic` 0.26 合成右倾斜切）、导出前预检）；`services/scene_service.py`、`services/scene_snapshot_service.py`、`services/font_service.py`、`services/asset_index_service.py`、`services/asset_service.py` 接入文字/字幕与引用保护。
- API 路由：新增 `api/v1/text.py`（3 个端点）与 `api/v1/subtitles.py`（8 个端点），`api/v1/scenes.py` 预览支持字幕字段透传，均注册于 `app/main.py` 并补充 `_ERROR_STATUS_MAP`。
- 测试与基准：`tests/test_stage4_t1_core.py`（11 项）、`tests/test_stage4_persistence.py`（8 项）、`tests/test_stage4_api.py`（11 项，含 E.5 文字 motion IR opacity/position 验证、迁移完整性与未标记非原子迁移、B/C/D/E/F 边界补测），3 个文件共新增 30 项后端测试（全量 pytest 161 项）；`backend/scripts/benchmark_stage4.py` 纯 CPU 基准。

### 前端
- 类型与客户端：`api/types.ts`、`api/client.ts` 补齐 Stage 4 类型与文字 layout/样张/预检/字幕 CRUD/shift/SRT API 方法。
- 纯模型：`modules/text/textModel.ts`（`graphemeClusters`、`layoutTextLines`、文字草稿辅助、`scene_node_to_text_entity` 对应构造）；`modules/text/subtitleDraftModel.ts`（字幕草稿增删改、毫秒↔微秒精确换算、`audio_relative` 求值、重叠预判、SRT 草稿合并）；测试位于 `frontend/src/modules/text/__tests__/`。
- 页面与画布：`modules/scene/ScenePreviewKonva.tsx`（文字节点绘制、@font-face、缺字红虚线警示、溢出/省略角标与 `data-text-*` 核对属性）；`modules/scene/SceneAssemblyPage.tsx`（文字创建、全字段文字属性编辑与 Alert、后端真实字体样张 Modal、默认文字落点修正）；`modules/motion/MotionExpressionPage.tsx`（`场景时间轴` 支持 `text` 事件与 `subtitle` 子标签挂载、撤销栈传递）；新建 `modules/motion/SubtitleTrackTab.tsx`（字幕轨完整编辑、游标预览、shift/SRT/预检/冲突与重叠弹窗、切场景三选守卫）；`App.tsx` 接入第 7 个撤销作用域 `subtitleHistoryRef` 与清理；`editor/scopeHistory.ts` 仅追加 `subtitleTrackScope`。

### 验收脚本
- `scripts/run_stage4_e2e.ps1`（纯 ASCII，兼容 Windows PowerShell 5.1）+ `scripts/stage4_e2e_cdp.mjs`：自动 `npm run build` 最新 dist，用 fontTools 在临时目录现场合成覆盖 CJK 常用区两套 TTF 与 PIL 测试道具图/SRT（绝不复制系统字体），8000 单端口生产服务 + 9333 CDP 真实 Chrome 执行 **34 步**全链路验收（原 28 步 + 6 步补充直接核对），落盘 `docs/stage-reports/4-e2e-raw.json` 与 `screenshots-4/`（31 张 PNG），自动恢复移走字体兜底、清理临时根目录并核对端口与 `%LOCALAPPDATA%\2dvds` 零残留。

## 阶段 5 新增模块索引

### 后端
- 迁移：`backend/app/db/project_migrations/0006_audio.sql`（DB v6：`scene_audio_tracks`、`scene_audio_clips`、`character_components.viseme`）。
- Schema：`backend/app/schemas/audio.py`（17 个模型：`AudioClip`、`AudioClipInput`、`AudioTrackView`、`SaveAudioTrackRequest/Result`、快照三模型、`AudioMetaView`、`TTSRequest/Response`、`AlignmentRequest/Item/Response`、`AudioAdapterConfig/Info`、`AudioAdaptersStatusResponse`）；`character.py` 部件新增可空 `viseme`；`timeline.py` 开放 `lip_sync`/`audio_relative`；素材导入/页模型支持 `audio`。
- 纯内核（不访问 DB、不改输入、不启子进程/网络）：`backend/app/core/audio_inspect.py`（`inspect_wav_bytes`、`inspect_mp3_bytes`、`inspect_audio_bytes`、WAV/MP3 检测与错误码）、`audio_timeline.py`（采样→精确时长、片段范围/lane 重叠纯校验）、`audio_adapters.py`（禁用与内存 Mock TTS/对齐适配器）；`timeline_eval.py` 增 `apply_viseme_overrides`、`resolve_event_bounds_us` 音频锚点与 `lip_sync` 求值；`schemas/character.py`/`renderers/scene_ir.py` 贯通 `viseme` 与 IR 显隐。
- 服务与 API：`backend/app/services/audio_service.py`（音频导入/版本/元数据缓存与完整性、音频轨 CRUD/乐观锁/幂等/重叠与 `AUDIO_CLIP_IN_USE` 解锚、快照状态/重试）；`api/v1/audio.py`（6 个路由）、`api/v1/audio_adapters.py`（3 个路由）；`assets.py` 支持音频 `audio-meta` 元数据路由与 `content` Range/ETag/304；`subtitles.py` 与 `motion.py` 保存/求值时合并服务端音频片段起点。
- 测试（新增 3 文件共 **35** 个测试函数）：`backend/tests/test_stage5_t1_core.py`（12 项）、`test_stage5_t2_audio_api.py`（15 项）、`test_stage5_t3_integration.py`（8 项）；另对 7 个白名单旧测试文件做机械适配。共享向量新增 `contracts/vectors/stage5_audio_vectors.json`（旧 `timeline_eval_vectors.json`、`scene_eval_vectors.json` 零改动）。

### 前端
- 音频模块：`frontend/src/modules/audio/audioModel.ts`（`VISEME_VALUES`、`sampleCountDurationUsExact` BigInt 半向上、`computePeakBuckets` O(N) 波形桶、`AudioBufferLruCache` LRU 容量 8）、`audioTrackDraftModel.ts`（音频轨草稿纯函数、本地重叠/范围校验、`buildAudioAnchorStartMap`）、`AudioTrackTab.tsx`（「动作与表情」第 5 子标签：泳道色块波形、参数编辑、冲突三选/重叠 409/`AUDIO_CLIP_IN_USE` 弹窗、TTS 状态卡、有声同步合成预览播放器）。
- 页面增量：`AssetLibraryPage.tsx` 音频导入/筛选/音频元数据行/「试听与波形」弹窗（浏览器 `decodeAudioData` 波形与播放暂停停止，标注波形来源）；`CharacterAssemblyPage.tsx` 部件 `viseme` 下拉（`无/REST/A/E/I/O/U/MBP/FV`）与保存；`SubtitleTrackTab.tsx` 通过 `subtitle-bind-audio-clip-select` 绑定真实片段 `clip_instance_id` 自动解析锚点；`MotionExpressionPage.tsx` 时间轴开放 `lip_sync` 与 `audio_relative` 片段选择并接入 `evaluateTimelinePreviewSafe` 非阻断预览保护；`ScenePreviewKonva.tsx` 同步安全回退；`editor/scopeHistory.ts` 增加 `audioTrackScope`（`audio_track:<scene_id>`）独立撤销作用域。
- 新增 Node 测试 3 文件（共 14 个 `test()` 块，原 16 个 `.test.ts` 零改动）：`audioTrackDraft.test.ts`（6 个，草稿撤销重做/lane 重叠/范围校验/LRU ≤8/60s 波形性能与作用域隔离）、`audioVectors.test.ts`（5 个，共享向量与客户端时间轴/IR 显隐一致性）与 `timelineAudioAnchorPreview.test.ts`（5-T5 新增 3 个回归测试：音频锚点公式不叠加 `span.start_us`、未解析锚点安全回退不抛异常、含 `text` 节点场景 `compileSceneIr` 不误入角色分支）。`test:core` 由基线 **60** 增至 **74 pass / 0 fail**（5-T5 前为 71，本次新增 3 个）。

### 验收脚本
- `scripts/run_stage3_e2e.ps1` + `scripts/stage3_e2e_cdp.mjs`：一键创建临时 `DVDS_HOME` 与 PIL 测试图，在 8000 单端口起生产服务并启真实 Chrome（9333 CDP），执行 21 步全流程浏览器验收，落盘 `docs/stage-reports/3-e2e-raw.json` 与 `docs/stage-reports/screenshots-3/*.png`，结束后关闭服务与浏览器、删除临时目录（失败时保留 progress JSON 供诊断并删除失败截图残留）。

## 阶段 4 新增模块索引

### 后端
- 迁移：`backend/app/db/project_migrations/0005_text_subtitles.sql`（首行 `-- dvds:requires-foreign-keys-off`）；`backend/app/db/migrator.py` 支持标记迁移的事务外 FK 开关、事务内 `foreign_key_check` 与 `finally` 恢复，`LATEST_PROJECT_DB_VERSION = 5`。
- Schema：`schemas/text.py`（`TextNodeContent`、排版结果、`TextLayoutBatchRequest`/`TextNodeLayoutBatchResponse`、`TextRenderPreviewRequest` 等，`TextEntity`/`TextStyle` 原字段不变）；`schemas/text_api.py`（`TextPreflightRequest`/`TextPreflightReport` 等预检模型）；`schemas/subtitle.py`（`SubtitleCue`、`SubtitleTrackView`、`SaveSubtitleTrackRequest/Result`、`SubtitleTrackSnapshotData/File`、`SubtitleTrackSnapshotStatusResponse`、`SubtitleShiftRequest/Result`、`AudioAnchorOffsetItem`、`SrtExportRequest`、`SrtParseRequest`、`SrtParseResponse`、`SrtParsedCue`）；`schemas/scene.py`（`SceneNodeKind` 增 `'text'`、`SceneNode.text`、`SaveSceneRequest.remove_orphan_subtitle_cues`、`SaveSceneResult.removed_subtitle_cue_count`）；`schemas/timeline.py`（`typewriter`/`highlight` 文字事件参数与 `TextTimelineEvent`）；`schemas/motion.py` 放开 `'text'` 事件列表与预览透传字段。导出 Schema 共 **195 份**。
- 纯内核与光栅：`core/text_graphemes.py`、`core/text_layout.py`、`renderers/text_render.py`、`core/subtitle_srt.py`、`core/subtitle_eval.py`、`core/timeline_eval.py`（扩 `text`）、`renderers/ir.py`（`TextRenderPayload`）与 `renderers/scene_ir.py`（文字节点 IR、字幕激活与文字动画求值）。共享向量 `contracts/vectors/grapheme_vectors.json`（14 条）与 `text_layout_vectors.json`（12 条）。
- 仓储与服务：`repositories/scene_repo.py`（`text_json` 读写、差量节点 upsert/删除、`scene_text` 字体引用）；`services/subtitle_service.py`（字幕轨 CRUD/乐观锁/幂等/重叠/shift/SRT/快照/对账辅助）；`services/text_render_service.py`（字体解析与 SHA 核对、可变轴、LRU 缓存、batch layout、Pillow PNG 样张（含 `italic` 0.26 合成右倾斜切）、导出前预检）；`services/scene_service.py`、`services/scene_snapshot_service.py`、`services/font_service.py`、`services/asset_index_service.py`、`services/asset_service.py` 接入文字/字幕与引用保护。
- API 路由：新增 `api/v1/text.py`（3 个端点）与 `api/v1/subtitles.py`（8 个端点），`api/v1/scenes.py` 预览支持字幕字段透传，均注册于 `app/main.py` 并补充 `_ERROR_STATUS_MAP`。
- 测试与基准：`tests/test_stage4_t1_core.py`（11 项）、`tests/test_stage4_persistence.py`（8 项）、`tests/test_stage4_api.py`（11 项，含 E.5 文字 motion IR opacity/position 验证、迁移完整性与未标记非原子迁移、B/C/D/E/F 边界补测），3 个文件共新增 30 项后端测试（全量 pytest 161 项）；`backend/scripts/benchmark_stage4.py` 纯 CPU 基准。

### 前端
- 类型与客户端：`api/types.ts`、`api/client.ts` 补齐 Stage 4 类型与文字 layout/样张/预检/字幕 CRUD/shift/SRT API 方法。
- 纯模型：`modules/text/textModel.ts`（`graphemeClusters`、`layoutTextLines`、文字草稿辅助、`scene_node_to_text_entity` 对应构造）；`modules/text/subtitleDraftModel.ts`（字幕草稿增删改、毫秒↔微秒精确换算、`audio_relative` 求值、重叠预判、SRT 草稿合并）；测试位于 `frontend/src/modules/text/__tests__/`。
- 页面与画布：`modules/scene/ScenePreviewKonva.tsx`（文字节点绘制、@font-face、缺字红虚线警示、溢出/省略角标与 `data-text-*` 核对属性）；`modules/scene/SceneAssemblyPage.tsx`（文字创建、全字段文字属性编辑与 Alert、后端真实字体样张 Modal、默认文字落点修正）；`modules/motion/MotionExpressionPage.tsx`（`场景时间轴` 支持 `text` 事件与 `subtitle` 子标签挂载、撤销栈传递）；新建 `modules/motion/SubtitleTrackTab.tsx`（字幕轨完整编辑、游标预览、shift/SRT/预检/冲突与重叠弹窗、切场景三选守卫）；`App.tsx` 接入第 7 个撤销作用域 `subtitleHistoryRef` 与清理；`editor/scopeHistory.ts` 仅追加 `subtitleTrackScope`。

### 验收脚本
- `scripts/run_stage4_e2e.ps1`（纯 ASCII，兼容 Windows PowerShell 5.1）+ `scripts/stage4_e2e_cdp.mjs`：自动 `npm run build` 最新 dist，用 fontTools 在临时目录现场合成覆盖 CJK 常用区两套 TTF 与 PIL 测试道具图/SRT（绝不复制系统字体），8000 单端口生产服务 + 9333 CDP 真实 Chrome 执行 **34 步**全链路验收（原 28 步 + 6 步补充直接核对），落盘 `docs/stage-reports/4-e2e-raw.json` 与 `screenshots-4/`（31 张 PNG），自动恢复移走字体兜底、清理临时根目录并核对端口与 `%LOCALAPPDATA%\2dvds` 零残留。

## 阶段 5 新增模块索引

### 后端
- 迁移：`backend/app/db/project_migrations/0006_audio.sql`（DB v6：`scene_audio_tracks`、`scene_audio_clips`、`character_components.viseme`）。
- Schema：`backend/app/schemas/audio.py`（17 个模型：`AudioClip`、`AudioClipInput`、`AudioTrackView`、`SaveAudioTrackRequest/Result`、快照三模型、`AudioMetaView`、`TTSRequest/Response`、`AlignmentRequest/Item/Response`、`AudioAdapterConfig/Info`、`AudioAdaptersStatusResponse`）；`character.py` 部件新增可空 `viseme`；`timeline.py` 开放 `lip_sync`/`audio_relative`；素材导入/页模型支持 `audio`。
- 纯内核（不访问 DB、不改输入、不启子进程/网络）：`backend/app/core/audio_inspect.py`（`inspect_wav_bytes`、`inspect_mp3_bytes`、`inspect_audio_bytes`、WAV/MP3 检测与错误码）、`audio_timeline.py`（采样→精确时长、片段范围/lane 重叠纯校验）、`audio_adapters.py`（禁用与内存 Mock TTS/对齐适配器）；`timeline_eval.py` 增 `apply_viseme_overrides`、`resolve_event_bounds_us` 音频锚点与 `lip_sync` 求值；`schemas/character.py`/`renderers/scene_ir.py` 贯通 `viseme` 与 IR 显隐。
- 服务与 API：`backend/app/services/audio_service.py`（音频导入/版本/元数据缓存与完整性、音频轨 CRUD/乐观锁/幂等/重叠与 `AUDIO_CLIP_IN_USE` 解锚、快照状态/重试）；`api/v1/audio.py`（6 个路由）、`api/v1/audio_adapters.py`（3 个路由）；`assets.py` 支持音频 `audio-meta` 元数据路由与 `content` Range/ETag/304；`subtitles.py` 与 `motion.py` 保存/求值时合并服务端音频片段起点。
- 测试（新增 3 文件共 **35** 个测试函数）：`backend/tests/test_stage5_t1_core.py`（12 项）、`test_stage5_t2_audio_api.py`（15 项）、`test_stage5_t3_integration.py`（8 项）；另对 7 个白名单旧测试文件做机械适配。共享向量新增 `contracts/vectors/stage5_audio_vectors.json`（旧 `timeline_eval_vectors.json`、`scene_eval_vectors.json` 零改动）。

### 前端
- 音频模块：`frontend/src/modules/audio/audioModel.ts`（`VISEME_VALUES`、`sampleCountDurationUsExact` BigInt 半向上、`computePeakBuckets` O(N) 波形桶、`AudioBufferLruCache` LRU 容量 8）、`audioTrackDraftModel.ts`（音频轨草稿纯函数、本地重叠/范围校验、`buildAudioAnchorStartMap`）、`AudioTrackTab.tsx`（「动作与表情」第 5 子标签：泳道色块波形、参数编辑、冲突三选/重叠 409/`AUDIO_CLIP_IN_USE` 弹窗、TTS 状态卡、有声同步合成预览播放器）。
- 页面增量：`AssetLibraryPage.tsx` 音频导入/筛选/音频元数据行/「试听与波形」弹窗（浏览器 `decodeAudioData` 波形与播放暂停停止，标注波形来源）；`CharacterAssemblyPage.tsx` 部件 `viseme` 下拉（`无/REST/A/E/I/O/U/MBP/FV`）与保存；`SubtitleTrackTab.tsx` 通过 `subtitle-bind-audio-clip-select` 绑定真实片段 `clip_instance_id` 自动解析锚点；`MotionExpressionPage.tsx` 时间轴开放 `lip_sync` 与 `audio_relative` 片段选择并接入 `evaluateTimelinePreviewSafe` 非阻断预览保护；`ScenePreviewKonva.tsx` 同步安全回退；`editor/scopeHistory.ts` 增加 `audioTrackScope`（`audio_track:<scene_id>`）独立撤销作用域。
- 新增 Node 测试 3 文件（10 项测试，`test:core` 从 64→**74** pass，原 16 个 `.test.ts` 零改动）：`audioTrackDraft.test.ts`（6 项）、`audioVectors.test.ts`（5 项断言块内多个用例/合计 5 个 test，含共享向量与 LRU/性能）与 `timelineAudioAnchorPreview.test.ts`（3 个回归测试）。注：`test:core` 在 5-T1~T3 已累计新增至 71，本次 5-T5 再增 3 个回归测试达 **74 pass / 0 fail**。

### 验收脚本
- `backend/scripts/benchmark_stage5.py`：阶段 5 纯 CPU 性能基准（落盘 `docs/stage-reports/5-benchmark-raw.json`）。
- `scripts/run_stage5_e2e.ps1` + `scripts/stage5_e2e_cdp.mjs`：单端口 8000 生产服务 + 9333 真实 Chrome CDP 执行 **19 步** E2E，输出 `docs/stage-reports/5-e2e-raw.json` 与 `docs/stage-reports/screenshots-5/`（15 张 PNG），自动核验临时目录、`%LOCALAPPDATA%\2dvds`、端口/进程清理与第三方 MP3 原件哈希只读未变。
## 阶段 6 新增模块索引

### 后端
- **Schema**：
  - `backend/app/schemas/model_adapter.py`：`ModelPluginInfo`、`ModelAdapterProfile`、`ModelAdapterProfilePublic`、`ModelAdapterProfilePutRequest`、`ModelProfileListResponse`、`ModelConnectionTestResult`、`TextGenerationRequest/Response`、`ImageGenerationRequest/Response`、`ModelGenerationMeta`、`AiGenerationOrigin`、`AiGenerationContextSummary`、`AiNodeRefSummary`、`AiAudioClipRefSummary`、`AiGenerationRecord`、`AiGenerationRecordListResponse`、`AiGenerationVerifyResult`、`AiTimelineProposalRequest/Response`。
  - `backend/app/schemas/dsl.py`：`DslAnchor`、`DslTimelineItem`、`AnimationDslDocument`、`DslResolvedItemInfo`、`DslCompileResult`、`CompileDslRequest`、`DslPreviewResponse`（及所需嵌套模型，均注册进 `schemas/__init__.py` 的 `SCHEMA_EXPORTS`，导出总数 242）。
  - `backend/app/schemas/motion.py`：`SaveSceneTimelineRequest.ai_origin`、`SaveSceneTimelineResult.ai_generation_record` 可选字段（默认 `None`）。
- **纯内核与安全**：`core/dpapi.py`（Windows DPAPI 加解密与 base64 封装，非 Windows 不支持本地密文落盘）、`core/dsl_compiler.py`（`compile_animation_dsl`、`parse_dsl_document_json`）、`core/mock_dsl_planner.py`（`plan_dsl_from_prompt`）。
- **适配器**：`adapters/model/common.py`（`ModelPluginSpec`、`MockTextParams`、`MockImageParams`、`DisabledModelParams`）、`mock_adapters.py`（`MockTextModelAdapter`、`MockImageGenerationAdapter`）、`disabled_stubs.py`（外部文本/图像禁用桩）、`registry_factory.py`（`build_model_plugin_registry`、`get_model_plugin_registry`、`PLUGIN_META`）。
- **服务与仓储扩展**：`services/model_config_service.py`（profile CRUD/密钥存取/设备预算/自检/Mock 运行与禁用守卫/`redact_secrets`）、`services/ai_timeline_service.py`（`propose_ai_timeline`、`compile_scene_dsl_preview`、`list_ai_generations`、`verify_ai_generation`）、`services/app_db_service.py`（新增 `get_model_adapter_profiles`/`save_model_adapter_profiles` KV 方法，不改 SQL）、`services/motion_service.py`（`save_scene_timeline` 同事务 `ai_origin` 处理与记录查询/回放读取辅助）。
- **API 路由**：`api/v1/model_adapters.py`（5 个端点）、`api/v1/ai_timeline.py`（4 个端点），注册于 `main.py` 并补齐新增错误码映射。
- **测试、向量与基准脚本**：
  - 后端测试：`backend/tests/test_stage6_t1_models.py`（AST 实测 **29** 个测试函数：模型适配/密钥/设备/AST 审计）、`backend/tests/test_stage6_t2_dsl.py`（**25** 个测试函数：DSL 编译/精度/锚点/歧义/纯预览隔离/向量）、`backend/tests/test_stage6_t3_ai.py`（**17** 个测试函数：提案守卫/零写库/同事务落记录与对账/幂等/脱敏/备份恢复/save-as/旧路径回归）；3 个新文件共 71 个测试函数，含参数化展开新增 74 个 pytest 用例，全量由 196 增至 **270 passed**；基线 26 个 Python 测试文件 0 行修改。
  - 脚本与向量：`backend/scripts/generate_stage6_vectors.py`、`contracts/vectors/dsl_compiler_vectors.json`（27 条）、`backend/scripts/benchmark_stage6.py`（输出 `docs/stage-reports/6-benchmark-raw.json`）。

### 前端
- 类型与 API 客户端：`api/types.ts`（全部模型适配/DSL/AI 类型与 `SaveSceneTimelineRequest.ai_origin` 可选字段）、`api/client.ts`（`getModelAdaptersOverview`、`putModelAdapterProfile`、`testModelAdapterProfile`、`generateText`、`generateImage`、`compileSceneDsl`、`proposeAiTimeline`、`listAiGenerations`、`verifyAiGeneration`）。
- 纯函数与测试：`modules/motion/dslCompiler.ts`（`compileAnimationDslClient`，BigInt 精确时间换算与同步 SHA-256）、`dslCompiler.test.ts`（读取共享 27 向量 + SHA-256 标准向量核对）、`aiDraftModel.ts`（`mergeProposalIntoTimelineDraft`、`buildAiGenerationOrigin`、`sha256HexBrowser`）、`aiDraftModel.test.ts`（5 个测试）。既有 Node 测试文件 0 修改，`test:core` 从 74 增至 **82 pass / 0 fail**。
- 页面与组件：
  - `modules/system/ModelAdaptersTab.tsx`：`ModelAdaptersTab`（懒加载，`data-testid="model-adapters-tab"`，含边界 Alert、9 个 profile 表格与行开关/编辑/自检 Modal、Mock 体验卡、TTS/对齐只读状态卡）。
  - `App.tsx`：`ModelAdaptersTab` 懒加载、`TabsRouter` 的 `'adapters'` 分支（无项目也直接渲染面板）、顶部菜单 `'工具/设置 → 外部模型/AI 工具配置（模型与 AI 适配器）'` 跳转 `goHomeTab('adapters')`。
  - `modules/motion/MotionExpressionPage.tsx`：在 `TimelineTab` 内新增「AI / DSL 生成时间轴」按钮与 Modal（自然语言提案 Tab / 直接 DSL JSON Tab、预检面板、应用按钮）、`pendingAiOriginRef` 生命周期、`saveTimeline` 可选携带 `ai_origin`、以及「AI / DSL 生成记录（已落库）」卡片与核验按钮。

### 验收脚本与报告
- `scripts/run_stage6_e2e.ps1`（纯 ASCII）+ `scripts/stage6_e2e_cdp.mjs`：真实 Chrome CDP I.1–I.8 全流程验收，产出 `docs/stage-reports/6-e2e-raw.json` 与 `docs/stage-reports/screenshots-6/`（不改阶段 5 脚本）。
- 文档与三态报告：`docs/stage-reports/6.md`（按锁定 `docs/stage6-plan.md` A–K 逐项三态核验）。

## 阶段 7 新增模块与测试索引

### 数据库与契约 Schema
- 迁移：`backend/app/db/project_migrations/0007_video_export.sql`（`video_storyboards`、`export_jobs` 两表与 `idx_export_jobs_created`、`idx_export_jobs_status` 两索引；`backend/app/db/migrator.py` 仅把 `LATEST_PROJECT_DB_VERSION` 从 6 改为 7，`app.db` 仍 v2）。
- Pydantic 模型：`backend/app/schemas/video_export.py`（共 **20** 个模型类：`StoryboardShot`、`StoryboardView`、`SaveStoryboardRequest`、`SaveStoryboardResult`、`FfmpegMachineConfig`、`FfmpegCandidateItem`、`FfmpegCandidatesResponse`、`FfmpegProbeRequest`、`FfmpegCapabilityReport`、`ExportOptions`、`ExportShotPlan`、`ExportPreflightIssue`、`ExportEncoderSummary`、`ExportPreflightReport`、`ExportAttemptRecord`、`SceneRevisionEntry`、`ExportSourceFingerprint`、`ExportJobView`、`ExportJobListResponse`、`ExportVerifyResult`），导出至 `contracts/schemas/*.json`（Schema 契约测试断言共 **258** 份）。
- 薄模块（供外部/测试稳定导入路径）：`backend/app/core/audio_mix.py`、`backend/app/core/mp4_probe.py`（纯 re-export，不含独立实现）。

### 服务与渲染模块（均在阶段 7 新增文件中实现）
- `backend/app/services/storyboard_service.py`：分镜读取、规范化与区间/淡入淡出校验、`trim_start_us + duration_us` 上限核对、服务端钉住 `scene_timeline_revision`、乐观锁与 `command_id` 幂等保存；`compute_total_frames`、`compute_master_frame_time_us`（half-up 分数）、`compute_shot_plans`。
- `backend/app/services/ffmpeg_runtime.py`：FFmpeg 路径解析（界面保存 `app.db` KV → `DVDS_FFMPEG_PATH` → `PATH`）、`list_ffmpeg_candidates`（4 来源只查不存不执行）、`probe_ffmpeg`（真实 `-version`/`-encoders`/`-decoders` 与 4 编码器 1 帧试编码自检）、`fallback_after_encoder_failure` 联动与 `build_video_encoder_args`。
- `backend/app/services/export_preflight.py`：导出前只读预检（目录禁用/可写性/磁盘空间、尺寸偶数与 ≤3840×2160、分镜非空与镜头区间、时间轴锚点与字体缺失 `EXPORT_FONT_MISSING`、素材文件存在、同名覆盖、编码器自检可用、`aac` 编码器与 MP3 解码器存在）。
- `backend/app/services/audio_mixdown_service.py`：WAV 纯 Python PCM 解码、MP3 调 FFmpeg 解码为统一 PCM，`MixClipSpec` 混音、淡入淡出、防削波限幅输出 s16le 与总有效音频结束时间。
- `backend/app/services/mp4_inspect.py`：纯 Python MP4 box 解析（`parse_mp4`，识别 `avc1`/`mp4a`、分辨率、timescale 时长）、`full_decode_self_check`（`ffmpeg -f null -`）、`verify_export_file`（sha256 + box + 全片解码 + 容器时长容差 150,000 μs）与 `sha256_file`。
- `backend/app/renderers/frame_renderer.py`：`FrameRasterizer`（RGBA 图层包围盒裁剪光栅、文字透明边预裁缓存、整数平移直通 `alpha_composite`、有界 `OrderedDict` LRU 与 `stats()`）及导出字幕图层生成；`backend/app/renderers/text_render.py` 仅提取 `text_canvas_origin_offset` 公共偏移原语（基线 PNG 字节输出不变）。
- `backend/app/services/export_runner.py`：后台单顺序 worker 导出执行器（有界帧队列 `maxsize=max(1,min(frame_buffer_count,8))`、FFmpeg stdin RGBA 管道与 `-progress pipe:1` 进度解析、WAV 混音生成、`.part.mp4` 临时文件、核验后 `os.replace` 原子落盘、`export_jobs` 账本更新、取消/失败清理、非 CPU 编码中途失败回退 `libx264` 重跑、`recover_interrupted_jobs` 崩溃恢复与临时目录清理）。core 薄封装 `backend/app/core/audio_mix.py`、`backend/app/core/mp4_probe.py`。
- 路由与挂载：`backend/app/api/v1/video_export.py`（12 个 REST 端点）+ `backend/app/main.py`（错误码映射、关闭项目 `EXPORT_JOB_RUNNING` 409 钩子、启动中断任务恢复）；`backend/app/services/app_db_service.py` 仅新增 FFmpeg 机器配置两个 KV 读写方法；`backend/app/schemas/__init__.py` 注册新模型。

### 前端模块
- `frontend/src/modules/video/videoExportModel.ts`：纯函数模型（分镜草稿区间/总帧数/游标定位计算、镜头移动/增删、预检问题摘要、导出进度视图计算）。
- `frontend/src/modules/video/VideoProductionPage.tsx`：「视频制作」真实工作台（4 子标签 `shots`/`timeline`/`ffmpeg`/`export`；本地草稿轻量撤销/重做、分镜表格与时间轴分段点击、`ScenePreviewKonva` 局部预览、FFmpeg 自检表与决策卡、预检/导出进度/取消/核验与历史表格）。
- 最小接入（仅改白名单文件）：`App.tsx`（`video` 路由挂载 `VideoProductionPage` 并传 `{api, project, isActive}`、关闭项目捕获 `EXPORT_JOB_RUNNING` 弹窗提示）、`api/types.ts`、`api/client.ts`（12 个接口客户端方法）、`workspace/navConfig.ts`（仅 `WORKSPACE_NAV_ITEMS` 的 `video` 项 `implemented=true`/`stageLabel=null` 与注释，`LEFT_NAV_ITEMS` 常量段零字节改动）。

### 测试、基准与 E2E 脚本（AST 实测计数）
- 后端新增测试（pytest 函数 AST 计数，不含参数化展开倍数）：
  - `backend/tests/test_stage7_t1_storyboard_ffmpeg.py`：**28** 个 `test_` 函数（分镜区间/钉住 revision/乐观锁/幂等、v3→v7 与旧库迁移备份、FFmpeg 路径/候选/自检、预检 12 类阻断含 MP3 解码器缺失/编码器自检失败与奇数尺寸、FFmpeg 命令构造与 .part 命名）。
  - `backend/tests/test_stage7_t2_render_mix_export.py`：**26** 个 `test_` 函数（光栅渲染、字幕烧录与高亮/省略号像素变化、WAV/MP3 解码混音防削波与直通、MP4 box 与全片自检、整片导出闭环含 AAC/核验/篡改与删文件核验、背压 `maxsize` 联动、非 CPU 回退 `libx264`、save-as/备份恢复行为）。
  - `backend/tests/test_stage7_t3_api.py`：**18** 个 `test_` 函数（12 路由契约、422 `EXPORT_PREFLIGHT_FAILED`、409 并发与关闭项目 `EXPORT_JOB_RUNNING`、分镜 409/404、取消/核验幂等、备份恢复整库回滚、save-as 账本行为、崩溃遗留任务恢复）。
- 前端纯模型测试：`frontend/src/modules/video/__tests__/videoExportModel.test.ts` **7** 个 `test()`（`test:core` 由阶段 6 的 82 增至 **89 pass / 0 fail**）。
- 基准与 E2E 脚本：`backend/scripts/benchmark_stage7.py`（输出 `docs/stage-reports/7-benchmark-raw.json`）、`scripts/run_stage7_e2e.ps1`（纯 ASCII runner）与 `scripts/stage7_e2e_cdp.mjs`（输出 `docs/stage-reports/7-e2e-raw.json` 与 `docs/stage-reports/screenshots-7/`）。
