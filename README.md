# 2dvds — 二维动画生产软件

仓库根目录：`C:\Users\admin\Documents\2dvds`。Windows 本地运行，技术栈按批准《路线设计》固定：React + TypeScript + Vite + Ant Design + Konva + SVG + GSAP（前端），FastAPI + Pydantic v2 + SQLite（后端）。

## 当前进度

- **阶段 1A-1（纯底层内核与 Schema）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-1.md`。
- **阶段 1A-2（基础持久化与最小 API）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-2.md`。
- **阶段 1A-3（可靠性机制）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-3.md`。
- **阶段 1A-4（前端基础接入与 1A 统一验收）：已完成并通过全部测试与浏览器实测**，详见 `docs/stage-reports/1A-4.md`。
- **阶段 1A 全部完成**；1B（字体扫描/导入预览与正式桌面工作区，**不含角色基础编辑**）已按 T1→T4 顺序开发完成并通过统一门禁与真实 Chrome 全流程验收，详见 `docs/stage-reports/1B.md`。
- **当前停点**：阶段 1B 完成后停下等待用户确认，未提前开发阶段 2（角色资产/部件装配）及以后业务。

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

