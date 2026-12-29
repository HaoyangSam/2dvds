# 技术债务与非关键问题清单

> 按用户要求：非关键问题记录在此，不因此中断阶段开发；涉及数据安全/核心正确性的问题不降级处理，必须当场解决。

| 编号 | 级别 | 描述与影响 | 处理计划 |
|---|---|---|---|
| TD-001 | 低 | pip 安装使用了本机环境已预配置的华为云镜像源（非官方 pypi.org 直连），属环境既有配置，包哈希与正常发行版一致。 | 已用 `requirements-lock.txt` 锁定全部直接及传递依赖精确版本；后续可在 CI 或干净环境中核验哈希。 |
| TD-002 | 低 | FastAPI `0.170.1` 传递依赖拉入 `opentelemetry-api==1.46.2`、`starlette==1.11.2` 等较新版本组合，当前纯内核测试通过，但尚未启动 HTTP 服务验证中间件链路。 | 1A-2 引入最小 FastAPI `/api/v1/health` 与项目 CRUD 后用 `httpx` / `TestClient` 实测验证。 |
| TD-003 | 低 | 前端为让 `tsc --noEmit` 检查使用 `node:test` 的测试文件，新增了 dev 依赖 `@types/node@^22`（纯类型包，无运行时体积）。该包不在最初手列的最小 dev 清单内。 | 已在 `package.json` 与 lockfile 固定为开发依赖，仅用于开发期类型检查。 |
| TD-004 | 中（阶段受限） | 系统存在约 192 个老式 `.fon` 位图字体（如部分点阵字体），自由光栅字体引擎解析 `.fon` 成本高且画布内意义有限；`.ttc` 合集上传导入涉及多 face 共享文件授权与体积复杂度。 | 按已批准方案：1B 扫描跳过 `.fon` 并在报告标注不支持；`.ttc` 支持系统扫描 `face_index` 与 CSS 预览，上传导入 `.ttc` 在 1B 明确拒绝并给出提示。 |
| TD-005 | 低 | 本机存在 GameViewer 远程显示虚拟适配器，后续浏览器 Canvas/WebGL 加速可能走软件渲染；本机 GT 730 无现代 NVENC，独显加速只能留待 RTX 4060 Laptop 设备实测。 | 不在 1A 伪造 GPU 性能数据；第 7 阶段编码器做实测探测 `auto`（nvenc → qsv/amf → libx264）并记录实际生效编码器。 |
| TD-006 | 低 | 重设父级保持世界变换返回矩阵级 `M_local`（含必要切变分量），若未来前端属性面板只暴露 TRS 滑块，直接把该矩阵写回 TRS 输入框会丢失切变。 | 在后续画布属性面板设计中将“重设父级后的变换矩阵”与可编辑 TRS 解耦（允许保留矩阵值或以提示告知存在非均匀缩放切变），1A 纯内核已提供精确矩阵接口。 |
| TD-007 | 低 | Starlette `1.11.2`（随 `fastapi==0.170.1`）的 `TestClient` 会发出 `StarletteDeprecationWarning`：提示未来用 `httpx2` 替代 `httpx` 驱动 TestClient。当前 49 项测试（含 TestClient 与真实 Uvicorn 进程 HTTP 测试）全部通过。 | 严格遵守既定技术栈不中途换依赖，继续保留 `httpx==0.29.0` 并通过真实 Uvicorn 子进程测试交叉验证真实 HTTP 链路；后续升级 FastAPI/Starlette 时统一评估。 |
| TD-008 | 已修复归档 | 1A-2 测试曾发现 import `app.main`（模块级 `create_app()`）会初始化默认文件日志并创建真实 `%LOCALAPPDATA%\2dvds\logs` 空日志文件。 | 已改为仅在运行目录已由 lifespan 创建后才挂文件句柄；误建的 0 字节空目录已非递归安全清理，并新增子进程回归测试 `test_import_and_create_app_have_zero_filesystem_side_effects` 永久防止复发。 |
| TD-009 | 低（部分已闭环） | 1A-3 草稿合并预览按项目顶层字段（`name`/`description`/`settings`/`default_font_id`）粒度进行，尚不能对嵌套字段内部做细粒度三路合并。原后半项「`file_operation_journal` 与字体资产表绑定」已在 1B 接通（导入字体先写 pending 账本再落盘登记 `assets`/`asset_revisions` 并转 committed）。 | 顶层字段粒度合并当前够用；嵌套字段细粒度合并留待后续复杂表单阶段按需扩展。 |
| TD-010 | 低（1B 已部分缓解） | AntD 组件库体积较大。1B 已对项目主页 4 个子标签做 `React.lazy` 懒加载拆包（实测产物：`HealthHardwareTab` 5.89 kB、`OverviewSettingsTab` 10.54 kB、`BackupAutosaveTab` 13.77 kB、`FontPanel` 84.64 kB），但主入口 chunk `index` 仍为 **602.34 kB**（gzip 193.17 kB），`vite build` 仍有 >500 kB 提示；功能与测试不受影响。 | 后续可在不更换技术栈前提下在 `vite.config.ts` 配置 `manualChunks` 把 AntD Table/表单等基础 vendor 拆细；非关键性能项，不影响本地 8000 加载实测（本机页面加载毫秒级）。 |
| TD-011 | 已解决（2-T1） | 迁移器原仅保证单文件事务原子性，多文件连续升级时后一个失败不会回滚已提交的前序迁移。 | 已为 `apply_migrations` 增加 `atomic_batch: bool = False` 参数（默认 False 保持 1A 原语义），`ProjectService` 新建与升级统一传 `atomic_batch=True`：同批所有迁移在同一 `BEGIN IMMEDIATE` 事务内执行并在提交前做 `foreign_key_check`/`integrity_check`。`test_migrations_atomic_batch_rolls_back_whole_batch_vs_per_file` 与 1B 故障注入测试（v1→0004 整批回滚）实测通过。 |
| TD-012 | 低（阶段2部分闭环） | 字体许可核对弹窗与「保存许可备注」允许用户在未勾选状态下只保存文字备注（`user_reviewed_at` 保持 NULL 或历史值），设计如此（备注非导入行为）；但导入上传接口已做强制勾选拦截。1B 导入字体移除项目字体记录保留 `assets` 资产记录与磁盘文件；阶段 2 素材库已提供被引用保护与无引用素材移除登记（移除登记均不物理删磁盘文件）。 | 符合不可变资产与许可审计定位；字体上传仍只在字体面板许可门禁下进行，素材库不绕过许可流程；已在 `asset-spec.md` 明确记录。 |
| TD-013 | 中（明确范围外边界） | 未保存的角色装配草稿保存在浏览器会话内存中（按 `character_assembly:<character_id>` 作用域隔离），有切换/关闭未保存三选守卫；但**进程被强杀或断电后的未保存角色草稿跨进程恢复未实现**（`recovery_snapshots` 仅服务 1B 项目设置草稿，刻意避免互相覆盖与误清理）。已保存到 SQLite 的角色聚合数据不受影响，崩溃后重开以已提交状态为准。 | 阶段 2 范围明确排除并在验收报告标「未做」；后续阶段为 `recovery_snapshots` 引入按聚合类型与 `character_id` 命名空间后再实现角色草稿崩溃恢复。 |
| TD-014 | 低（性能优化项） | 基准实测：1000 条素材下纯 SQL 分页/搜索 P95 约 1.47ms / 0.91ms，但完整 `list_library_assets` 服务调用 P95 约 **82.8ms / 80.5ms**。主因是分页结果逐项调用引用计数查询（N+1）且服务层每次新建数据库连接。当前本地工具规模下不阻塞功能与页面响应。 | 后续将引用计数改为一条 `LEFT JOIN asset_references ... GROUP BY` 批量聚合查询并复用项目连接，不改接口契约。 |
| TD-015 | 低（测试兼容折中） | 为同时满足标准 A（1B Node 测试 `workspaceModel.test.ts` 对 `LEFT_NAV_ITEMS` 零改动）与标准 J（真实工作台左栏 6 项含「素材库」开放真实页），`navConfig.ts` 保留 `LEFT_NAV_ITEMS` 原数组并新增 `WORKSPACE_NAV_ITEMS` 供 `App.tsx` 渲染，两处配置并存。 | 非数据风险；若后续用户授权适配该 1B 测试断言，可收敛为单一导航配置源。 |
| TD-016 | 低（界面文案易读性） | 角色页存在未保存草稿时，左侧角色列表卡片仍显示服务端已提交的 `revision` 与部件数（例如草稿已加 3 部件时列表行显示 `r1 · 0 个部件`），底部全局状态栏显示的也是「项目设置」草稿状态与项目设置撤销栈计数；角色编辑器顶部标签（`有未保存草稿`、角色撤销）本身显示正确。E2E 实测保存后服务端列表与草稿一致。 | 不影响数据正确性；后续阶段将列表行刷新与底部状态栏按 `activeNav` 切换为当前编辑作用域（或加「项目」前缀区分）。 |
| TD-017 | 低（文档与实现差异备忘） | 锁定文件 `docs/stage2-plan.md` 1.1 节原文写预览缓存默认 128MB，1.4 节正文残留 `assets/characters/parts/` 旧表述（目录代码块与标准 C 已改为 `assets/images/`）。实际实现：预览 LRU 缓存默认 **32MB / 256 条**（更保守，不超内存预算），通用图片统一落 **`assets/images/<asset_id>_v<rev>.<ext>`**，不创建无意义的 `assets/characters/parts` 空目录。 | 不篡改已提交锁定的历史方案文件；实现以标准 C（`assets/images/`）为准，本清单与 README、`asset-spec.md`、`architecture.md` 已按代码事实记录。 |
