# 架构设计（以批准路线为准）

## 1. 总体分层与边界

```
前端 UI (React + AntD；1B 已落地完整桌面工作区 App.tsx + 项目主页 4 个懒加载子标签 + 字体面板)
  ↓ 仅调用统一 API 客户端 (src/api/client.ts)
前端纯内核 (src/core: timebase.ts / transform.ts；src/editor: patch.ts / history.ts，1A-4 已实现)
  ↓ JSON / REST /api/v1（业务路由 1A-2 起）
后端纯内核 (app/core: timebase.py / transform.py / schemas / plugins / renderers.ir)
  ↓ 读写模型与纯函数计算（1A-1 不触盘）
持久化层 (app/db、app/services，1A-2 / 1A-3 实现)
  ↓ SQLite 唯一事实源 + 二进制资源目录 + JSON 快照
外部模型适配器 (app/adapters，仅接口 + 默认关闭守卫，1A-1 完成)
```

### 单一事实源原则
- **SQLite 是项目结构化数据唯一事实源**。JSON 快照只在指定 `revision` 导出或导入交换使用，绝不与 SQLite 并行修改。
- **二进制资源（图片、SVG、音频、字体文件）由项目目录管理**，不全部塞入 SQLite；数据库记录元数据、相对路径、SHA-256、版本与引用关系。
- 快照写入策略（1A-2 实施）：数据库事务先提交并递增 `project_meta.revision`；快照文件采用临时文件 `.tmp` + `fsync` + `os.replace` 原子替换；若快照写出失败，保留已提交 DB 数据并返回 `committed=true, snapshot_synced=false` 与 `SNAPSHOT_EXPORT_FAILED` 警告，下次打开项目时按 DB 自动修复快照，绝不反向用旧 JSON 覆盖新 DB。

## 2. 时间与精度内核（1A-1 已实现）
- 三类整数事实存储：
  - 普通任意时间事件：`microsecond` 模式（`start_us`, `duration_us` 整数）。
  - 帧对齐事件：`frame` 模式（`start_frame`, `duration_frames` 整数）。NTSC 30000/1001 第 1 帧精确值是 `100100/3 µs`（非整数），因此**绝不把有损取整的微秒写回帧事件**。
  - 音频内部裁剪：`SampleSpan`（`sample_start`, `sample_count`, `sample_rate` 整数 `sample_index`），保证采样级零误差裁剪。
- 跨类型比较：临时用 Python `Fraction` / 前端 `BigInt` 分数精确换算，重叠区间按半开区间 `[start, end)`（`start < end`）判定，零时长跨度不与其他区间重叠。比较过程只读输入 `span`，不修改原对象。
- 用户/DSL 输入秒字符串（最多 6 位小数为整微秒，如 `0.1`）；非整微秒默认抛 `TIME_PRECISION_OVERFLOW` 拒绝，只有显式 `allow_round=True`（或 DSL 显式 `align_to='frame'`）才按指定 `floor/ceil/half_even` 舍入。
- 性能：重叠检测在桶内用 `1/fps_num` 微秒作为公共整数刻度（微秒时间乘 `fps_num`，帧时间乘 `fps_den * 1_000_000`），内层全部为整数比较，1000 事件从 ~75.8ms 优化到 ~1.58ms。

## 3. 坐标、锚点与变换内核（1A-1 已实现）
- 左上角原点 `(0,0)`，X 向右、Y 向下，角度为度、顺时针为正（Konva/Canvas 屏幕坐标系一致）。
- 局部矩阵统一组合顺序（与 Konva 一致）：
  `M_local = T(x, y) · R(rotation) · S(scale_x, scale_y) · T(-anchor_x * base_width, -anchor_y * base_height)`
  等价于先把局部锚点 `(-anchor_x*w, -anchor_y*h)` 平移到原点，缩放、旋转后再平移 `(x,y)` 到世界位置。
- 父子矩阵：`M_world(child) = M_world(parent) · M_local(child)`。
- 重设父级保持世界变换：`M_local_new = M_world_new_parent^-1 · M_world_old`。返回**矩阵级局部仿射矩阵**（包含必要的 skew/切变分量），不强行分解回无 skew 的 TRS，避免非均匀缩放父级下旋转子级重挂载的世界矩阵漂移。
- 跨前端/后端的矩阵表示约定：内存与计算中使用 6 元组 `[a,b,c,d,e,f]`（`x' = a*x + c*y + e, y' = b*x + d*y + f`）；JSON Schema / IR 中使用 `Affine2D` 对象 `{a,b,c,d,e,f}`，Python `to_affine_schema` 与 TS `matrixToAffine/affineToMatrix` 负责转换。
- 基础几何尺寸 `GeometrySize(base_width, base_height)` 属于对象本身；显示尺寸 `DisplaySize` 由基础尺寸与 `abs(scale_x/y)` 派生，绝不写回基础尺寸。修改显示宽度时按 `scales_for_display_size` 换算为 `scale_x`（保留负镜像符号），宽高比仅在 `lock_aspect_ratio=True` 时锁定。

## 4. Schema 与插件内核（1A-1 已实现）
- `BaseSchema`：`extra='forbid'`、`allow_inf_nan=False`、`validate_assignment=True`；所有核心 Schema 字段不使用 `dict[str, Any]` 或裸 `dict`（静态遍历测试保障）。
- 时间轴事件：单一 `event_kind` 判别联合（`motion | expression | camera | lip_sync`），`params` 绑定具体子模型且带 `kind` 字面量与跨字段校验（`channel` 白名单、`camera_shake` 必带 `seed` 等）。
- `PluginRegistry`：按类别隔离注册；接口主版本必须等于核心 `1.0.0` 的主版本（0.x/1.x 规则中当前主版本号为 1）；参数模型必须为继承 `BaseSchema` 且 `extra='forbid'` 的强类型模型，因此新增动作、特效、相机、适配器类型时无需修改引擎核心 `switch`。
- 外部模型适配器：`AdapterSwitchConfig.enabled` 默认 `False`，守卫函数 `ensure_adapter_enabled` 抛 `MODEL_NOT_ENABLED`；TTS 预留 `device: cpu/cuda/auto`（默认 `cpu`）。1A 不做任何真实调用或 Mock 推理。

## 5. 数据可靠性设计（5.1 / 5.2 在 1A-2、5.3 在 1A-3 均已实现并通过回归）

> 5.1、5.2、5.3 均已实现并验收；其中字体导入与 `file_operation_journal` 联动在 1B 正式接入。

### 5.1 配置、日志与安全（1A-2）
- `DVDS_HOME` 环境变量可覆盖运行根目录（默认 `%LOCALAPPDATA%\2dvds`），测试强制指向临时目录，绝不触碰用户真实配置与已有项目。
- JSON 结构化日志，带 `request_id`，对 `api_key` 等密钥字段脱敏。
- 路径安全：拒绝 Windows 保留设备名（`CON`、`PRN`、`NUL`、`COM1`…）、尾随点/空格、空段、反斜杠与 `..`；项目根内路径解析后必须做 junction/symlink `resolve()` 归属校验，防止越界写入。

### 5.2 SQLite 与迁移（1A-2）
- 连接参数：`PRAGMA journal_mode=WAL; synchronous=FULL; foreign_keys=ON; busy_timeout=5000;`，短事务独立连接。
- `schema_migrations` 管理版本化迁移脚本，`0001_core.sql` 规划一次建立：`schema_migrations`、`project_meta`（含 `origin_project_id`、`origin_revision`）、`project_settings`（媒体参数列 + `default_font_id TEXT NULL`）、`json_snapshots`（`status: pending_export | synced | export_failed`）、`operation_journal`（`command_id UNIQUE`）、`project_sessions`、`recovery_snapshots`（含 `status`、`resolved_at`）、`file_operation_journal`。
- 乐观锁：所有实体聚合保存基于 `project_meta.revision`（或实体 `base_revision`）比较，过期写入报明确 revision 冲突，由用户决定刷新或重试，绝不静默覆盖。
- 幂等：写操作携带 `command_id`，通过 `operation_journal` 去重。
- JSON 快照头：`_snapshot: { object_type, object_id, schema_version, revision, content_sha256 }`。

### 5.3 备份、另存为、自动保存与恢复分档（1A-3）
- 在线备份：SQLite 官方 `Connection.backup()`，备份库切回 `journal_mode=DELETE` 并执行 `PRAGMA integrity_check` 验证。
- 另存为：写锁静默 + WAL checkpoint → 导出独立 DB + 复制 `assets/`、`scenes/`（不复制 `cache/`）→ 新项目分配新 `project_id`，`origin_project_id`/`origin_revision` 记录来源，自身 `revision` 从 1 开始。
- 恢复备份需用户显式确认，并在覆盖前自动创建 `pre_restore` 保护备份。
- 自动保存：仅写 `recovery_snapshots` 草稿表，不修改主表、不递增 `revision`、不改正式 JSON，最多保留 10 份。会话心跳 15s、超时 30s，新实例接管后旧会话标记 `superseded`。
- 崩溃恢复草稿分档：
  - `base_db_revision == current_revision` → `clean_recovery`：可载入前端草稿态，但仍需用户手动保存才写回主表。
  - `base_db_revision < current_revision` → `stale_recovery_candidate`：**禁止一键覆盖**。走 `/diff` 差异对比、默认不勾选的字段勾选合并预览；载入后的草稿以当前主表 `revision` 作为 `base_revision`，用户手动保存成功时在同一事务把旧 active 草稿标记为 `superseded_by_save`。
- 文件操作预写账本 `file_operation_journal`（1A-3 通用文件测试，1B 接字体）：先写 `pending`（目标相对路径 + `expected_sha256`）→ 移动临时文件到正式目录 → 同事务写资产表并将账本置 `committed`。
  - 项目打开对账时，只对账本证明由软件创建且哈希一致的中断残留提供“恢复入库 / 移入 `backups/orphan_quarantine/` 隔离”两个选项，**绝不直接物理删除**。
  - 用户手动拷入的命名不规范文件绝不删除、绝不改名。

## 6. 性能与泛用性策略（Windows）
- **纯 CPU 内核（1A-1）**：矩阵、时间、Schema 为轻量 CPU 计算，实测 128 节点层级矩阵全量求解约 0.80ms/次，足以支撑 60fps 交互。不为纯数学计算引入 GPU 开销。
- **后续渲染与导出优化边界（未实现）**：
  - 前端 Canvas/WebGL 合成（Konva `Konva.PixelRatio`、分层 Canvas、视口裁剪）由 GPU 浏览器管线自动加速；远程串流适配器（如 GameViewer）可能令浏览器回落软件渲染，第 7 阶段实机检测后如实记录。
  - FFmpeg 编码器规划 `auto` 探测顺序：`h264_nvenc`（实测可用才启用）→ `h264_qsv` / `h264_amf` → `libx264`（CPU 软编兜底）。本机 GT 730 2GB 无现代 NVENC 能力，RTX 4060 Laptop 上仅在实测通过后启用，不伪造加速结果。
  - 外部模型推理 `device` 默认 `cpu`，只有用户显式选择且环境可用时才用 `cuda`。
- 换机迁移：项目目录自包含 + 来源追溯（`origin_project_id`/`origin_revision`）；字体依赖在打开项目时生成 `FontDependencyReport`（`resolved / missing / version_mismatch`），缺失明确提示，绝不静默替换。

---

## 7. 阶段 1B 架构决策与边界（已实现并验收）

### 7.1 项目库与机器级应用库职责分离
- **项目 SQLite（`<project>/project.sqlite3`）**：存项目业务数据、聚合 `revision`、快照元数据、`file_operation_journal` 以及 1B 新增的 `assets` / `asset_revisions` / `asset_references` / `project_fonts`。不存任何本机系统字体绝对路径；`original_filename` 仅记文件名 basename。
- **应用级 SQLite（`DVDS_HOME/app.db`）**：只存本机运行状态——最近项目路径注册表、运行/编码器偏好、系统字体扫描增量缓存（含本机绝对路径 `font_file_path`）。机器级数据不参与项目 `revision`，也不随项目目录跨机搬运。
- **迁移目录双轨**：1A 的 `app/db/migrations/0001_core.sql` 原样冻结（保护 1A 回归断言）；1B 项目库迁移走 `app/db/project_migrations/`（0001 + 0002），`app.db` 迁移走 `app/db/app_migrations/`。旧版 `0001` 项目打开必须显式确认（`confirm_migration`），确认后自动 `pre_migrate` 备份再执行事务迁移；业务 `schema_version` 恒为 1，DDL 迁移版本 1→2。

### 7.2 字体预览与许可架构边界
- **系统字体预览**：直接用已加载的 `font-family: '<family_name>'`（仅身份引用，`local(...)` 浏览器本地匹配，不向服务器请求字体二进制、不复制到项目）。
- **项目导入字体预览**：通过受控接口 `GET .../fonts/{font_id}/file` 注册唯一 `@font-face`（自定义内部 family 名 `pf_<font_id>`），服务端返回文件前每次重新计算磁盘 SHA-256 与库内 `expected_sha256` 比对，不一致直接拒绝（409），并带 `ETag`（内容哈希）与 `X-Content-Type-Options: nosniff` 防止 MIME 嗅探与换脸缓存。
- **许可核对语义**：勾选只代表用户本人声明已自行核对（记录 `user_reviewed_at` 操作时间戳），前后端双层拦截未勾选导入（后端 422 `LICENSE_REVIEW_CONFIRMATION_REQUIRED`、前端禁用上传并拦截 `customRequest`）；`fsType` 永远附带固定提示「此字段仅为字体内嵌技术标志，不构成商业使用或再分发许可证明」。
- **范围边界**：1B 只做字体与基础管理，不做文字排版引擎、不做文字绘制与文字动画（阶段 4）；不做角色部件编辑（阶段 2）。

### 7.3 单端口服务与静态资源安全
- `start_app.ps1` 先确认 `frontend/dist` 已构建（缺失时自动执行 `npm run build` 或提示），再以**单个 Uvicorn 进程**同时承载 `/api/v1/*` 与 SPA 静态路由。
- 路由注册顺序保证 API 先匹配；兜底 `GET /{full_path:path}` 对 `api`、`api/...` 与 `openapi.json` 前缀返回 JSON 404（错误码 `API_NOT_FOUND`）而非 HTML；`StaticFiles` 仅挂载已存在的 `dist/assets`（不用 `mkdir` 预创建，维持模块导入零副作用回归测试）。SPA fallback 路径参数经 `(dist_dir / full_path).resolve()` 后必须以 `candidate.is_relative_to(dist_dir)` 且为文件才直接返回，防 `..` 读取任意文件。

### 7.4 字体扫描性能优化（1B-T4 实测归因与结果）
- **瓶颈归因**：首版缓存命中扫描仍需 3122 ms，分段计时发现目录发现后逐个文件调用 `Path.resolve()` 做去重，548 个字体文件触发上千次 NTFS 重解析点解析（仅 `resolve()` 累计约 2.66 s），而注册表读取仅 5.7 ms。
- **小范围纯底层优化（不扩功能、不加依赖）**：
  1. 文件去重改为纯字符串规范化 `os.path.normpath(os.path.abspath(...))` + `dict.setdefault`（不去触碰符号链接解析；后续仅对入缓存的字体检哈希）；
  2. 未命中 `(path, size, mtime)` 增量缓存的字体的 SHA-256 用 `ThreadPoolExecutor`（`min(8, max(2, cpu_count//2))`）并发预计算（`hashlib` 释放 GIL，不并发写 SQLite，所有 DB 写仍在主线程事务内）；
  3. 统一冷/热扫描统计口径：`cached_font_files_reused` 只计支持解析的复用文件（356），`.fon` 等不支持文件只计入 `skipped_unsupported_files`（192），冷/热 `total_faces=585`、`supported_faces=393` 完全一致（有测试断言锁死）。
- **优化后实测**（本机 548 字体文件）：冷扫描 5650.73 ms → **1935.405 ms**；二次缓存扫描 3122.35 ms → **709.685 ms**（第三次 714.213 ms）。

### 7.5 显卡与硬件加速诚实边界（F 项）
- 1B 的字体扫描、`hashlib` 流式哈希、SQLite 索引分页与轻量矩阵计算都属于 CPU/IO/SQLite 负载或亚毫秒级计算（局部矩阵单次约 8 µs），**使用独立显卡加速反而更慢或无意义**，因此未接 GPU。
- 机器级硬件偏好（`HardwareAccelerationSettings`）与编码器回退策略（`encoder_policy`：NVENC→QSV→AMF→libx264 自检回退、`yuv420p`/`bt709`）在 1B 仅落配置与纯函数逻辑（Mock 单测覆盖各分支）；本机 GT 730（2GB）+ UHD 630 无现代 NVENC 条件，编码加速实际应用与真机实测放在第 7 阶段导出。

---

## 8. 阶段 2 架构增量（角色、素材版本与快照对账）

### 8.1 数据权威与版本分层
- **SQLite 仍是唯一结构化事实源**：角色主表 `characters`（`revision` 独立于 `project_meta.revision`）与部件表 `character_components` 在单个 `BEGIN IMMEDIATE` 事务内原子写入；`operation_journal` 记录 `operation_type='save_character'`，`request_hash` 包含 `character_id` 与规范化请求内容，保证 `command_id` 幂等重放不串角色。
- **JSON 只是指定 revision 的导出快照**：`characters/<character_id>.json` 使用 `_snapshot` 信封（`object_type='character'`、`object_id`、`schema_version`、`revision`、`content_sha256`）+ `data`（`CharacterDefinition`）。`json_snapshots` 表跟踪 `(object_type='character', object_id, revision, content_sha256, status)`，状态机为 `pending_export` → `synced` 或 `export_failed`。
- **写失败与重开对账**：JSON 原子替换失败时 DB 事务早已提交，不回滚事实数据，返回 HTTP 200 `committed=true, snapshot_synced=false` 并附 `SNAPSHOT_EXPORT_FAILED` 警告；`POST .../snapshot-retry` 不递增 `revision` 重新导出；`open_project` 调用 `reconcile_character_snapshots` 从 DB 重建缺失、过期、哈希不符或损坏的角色 JSON（跳过磁盘 revision 高于 DB 的未知异常文件并告警），绝不拿 JSON 覆盖 SQLite。
- **删除角色**：同事务删除该角色部件对应的 `asset_references`（按 `character_components` 子查询）并逆拓扑删除部件行、清除 `characters` 行与对应 `json_snapshots` 行；提交后将磁盘 `characters/<character_id>.json` 移入 `backups/orphan_quarantine/`（不物理销毁）。

### 8.2 不可变素材版本与引用一致性
- 通用图片二进制存放在 `assets/images/<asset_id>_v<asset_revision>.<ext>`（按需创建目录，建项目时不预建 `assets/images`，以免与 1A 无 `exist_ok` 的目录断言冲突）。
- 「替换为新版本」只向 `asset_revisions` 插入新行并更新 `assets.current_revision`，绝不覆盖旧文件；`character_components` 以复合外键 `(asset_id, asset_revision) REFERENCES asset_revisions(asset_id, asset_revision) ON DELETE RESTRICT` 钉住指定版本。
- `asset_references` 按角色部件保存时的绑定精确写入（`source_type='character_component'`、`source_id=<component_id>`、`ref_role='component_image'`、`target_asset_revision=<绑定版本>`）。素材库移除登记前检查全部引用，非零返回 `409 ASSET_IN_USE` 并附引用清单；无引用移除只删元数据，不物理删磁盘文件。

### 8.3 迁移批事务与备份/恢复/另存为集成
- `apply_migrations(..., atomic_batch=True)` 在单一外层事务内执行本次启动所需全部迁移文件，提交前做 `foreign_key_check` 与 `integrity_check`；任一文件失败整批回滚，版本停留在原版本。关闭 TD-011。
- 新建项目默认 DB v3；v1（0001）/v2（0002）旧项目未确认时提示迁移且不写库，确认后先做 `pre_migrate` 在线备份（DELETE journal、单文件、`integrity_check='ok'`）再原子升级至 v3。
- 备份恢复：换库后执行 `apply_migrations(..., atomic_batch=True)` 升级到 v3 并重绑定项目连接会话、同步 `project.json` 与全部角色 JSON 对账。`OpenProjectResult` 新增 `character_snapshots_repaired`（默认 0），不改动 1B 断言的 `snapshots_repaired` 布尔语义。
- 另存为：复制 `assets/`（含全部不可变图片历史版本）但不复制 `characters/` 目录，将副本库 `json_snapshots` 置 `pending_export`，打开副本时由 SQLite 全新导出角色 JSON，并生成全新 `project_id` 与 `provenance.origin_project_id`。

### 8.4 前端装配内核与变换复用
- 复用 1A 坐标/矩阵规则（左上角原点、+X 右、+Y 下、顺时针角度正、Konva `offset` 语义）：局部矩阵 `M = T(x,y) * R(deg) * S(sx,sy) * T(-ax*base_width, -ay*base_height)`，子节点世界矩阵 `M_world = M_parent_world * M_local`；后端 `character_ir.compile_character_ir` 与前端 Konva Group/Image 消费同一组变换参数，渲染 IR 输出顺序与 1A `layered_depth_first_order` 一致。
- `HistoryScopeManager<T>`（`frontend/src/editor/scopeHistory.ts`）为每个 `character_assembly:<character_id>` 分配独立 `HistoryStack`；`App.tsx` 顶部菜单/快捷键「保存/撤销/重做」仅当角色页为激活页且 `activeCharHandle` 已注册时分发到角色草稿，否则走项目设置原逻辑；生命周期事件统一调用 `clearAllWorkspaceHistories()` 清空全部作用域栈并递增 `charLifecycleEpoch` 重挂载编辑器。

### 8.5 GPU 与硬件加速边界（阶段 2 复核）
- 阶段 2 的 Pillow 解码校验、SHA-256、SQLite 事务、角色 IR 矩阵编译与 Konva 2D 画布绘制均为 CPU/IO/GPU 合成常规负载；本机 GT 730（2GB）不满足现代 NVENC 编码条件，且 2D 画布未使用自定义 WebGL 计算管线，**阶段 2 未接入也不虚报任何独显加速**。NVENC/QSV/AMF 编码器自检回退留待第 7 阶段导出实测。


## 9. 阶段 3 架构增量（场景、时间轴求值、表情映射与动作模板）

### 9.1 数据与迁移边界
- `0004_scenes_motion.sql` 将项目库 DDL 版本升至 **v4**，业务 `project_meta.schema_version` 保持 **1**。新增五表：`scenes`（主键 `scene_id`）、`scene_nodes`（主键 `node_id`，`UNIQUE(scene_id, node_id)`，复合外键 `(scene_id, parent_node_id)` 保证父节点同场景、`(asset_id, asset_revision)` 保证钉住真实素材版本）、`scene_timelines`（主键 `scene_id`，事件存 `events_json`）、`character_expression_maps`（主键 `character_id`，`payload_json`）、`action_presets`（主键 `action_id`，仅自定义模板入库，内置模板由代码常量提供只读列表）。
- `asset_references` 在同迁移事务内以「建新表 `asset_references_v4` → 全行复制 → DROP 旧表 → RENAME → 重建索引」扩展 CHECK，无需 `executescript`、无隐式 COMMIT：v3→v4 迁移前后既有引用行集合完全相等；`atomic_batch=True` 下后续任一迁移失败整批回滚到原版本且旧表完好。
- 各聚合 `revision` 相互独立：场景 `scenes.revision`、时间轴 `scene_timelines.revision`、表情映射 `character_expression_maps.revision`、自定义模板 `action_presets.revision` 各自递增，均不修改项目 `project_meta.revision` 或角色 `characters.revision`。

### 9.2 场景坐标、相机与变换规则
- 复用 1A 内核：左上角原点、+X 右、+Y 下、角度制顺时针为正、Konva `offset` 锚点语义；节点局部矩阵 `M_local = T(x,y)·R(deg)·S(sx,sy)·T(-ax*base_w, -ay*base_h)`，世界矩阵 `M_world = M_parent_world·M_local`。
- 相机为世界坐标观察点语义（默认 `x=0, y=0, zoom=1, rotation_deg=0`）：视图矩阵 `M_view = T(W/2,H/2)·S(zoom)·R(-rot)·T(-cam.x,-cam.y)`，因此默认相机下世界原点 `(0,0)` 落在画布中心 `(W/2,H/2)`；后端 `renderers/scene_ir.py` 与前端 `modules/motion/sceneEvalModel.ts` 完全一致。新建场景节点默认落点取相机观察点 `(cam.x, cam.y)`，避免默认相机下落到画布右下画面外（3-T5 E2E 实测发现并修复）。
- 显示宽高 `display_width/height = base_width/height * |scale_x/scale_y|`：用户改显示宽高只换算 `scale_x/scale_y`，负 `scale_x` 镜像保持负号；`lock_aspect_ratio=True` 显式按比例联动 `scale_y`（保留符号），`False` 时 `scale_y` 不变；`base_width/base_height` 永不改变。
- 绘制顺序为父先子后（树深度优先），同级按 `(layer_order, node_id)` 升序；循环（自环、A→B→A）、缺失父节点、重复 `node_id` 在 Schema/树校验层拒绝且不产生半提交。

### 9.3 求值纯函数与场景 IR
- `core/timeline_eval.py`：
  - `evaluate_timeline_at(events, nodes, camera, time_us/frame_index, fps_num, fps_den, seed)` 按精确 `Fraction` 计算事件本地进度 `u`；缓动 `linear`、`ease_in_out`、`ease_out` 在 `u=0/1` 精确等于起终点。
  - motion **状态延续**：事件区间起点状态取「该 start 时刻已结束事件终值覆盖后的状态」（区间前保持静态/前序终值，区间后保持目标终值）；部分 `target_*` 字段（如只给 `target_rotation`）不影响 `x/y/scale/opacity` 其余通道字段。
  - 确定性裁决：允许多事件重叠时按 `(priority 降序, start 降序, id 升序)` 取最高优先级事件；`camera_shake` 由固定 `seed` 驱动，同 seed 输出逐字节一致、不同 seed 偏移不同。
  - expression 在 `[start, end)` 内生效并覆盖实例 `base_expression`，非命中区间回退 `base_expression`；`apply_expression_overrides` 深拷贝合并不修改原部件列表，只替换显式给出的覆盖字段与换图 `(asset_id, asset_revision)`。
- `renderers/scene_ir.py` `compile_scene_ir`：输出 `RenderSceneSnapshot`（首个节点 `kind='background'` 底色节点；背景图节点 `kind='background'`、道具图 `kind='image'` 且 `asset_ref` 钉住版本；角色实例为每个部件输出 `kind='character_part'` 节点，ID 为 `<node_id>:<component_id>` 防止多实例 ID 冲突）。`world_matrix` 由相机矩阵、场景父链矩阵、实例局部矩阵与角色内部件世界矩阵依次合成（误差 `<1e-6`），`opacity` 为链上乘积，不可见父链下 `visible=False`。后端与前端 `sceneEvalModel.ts` 共享 `timeline_eval_vectors.json`（10 向量）与 `scene_eval_vectors.json`（3 向量）双端测试。

### 9.4 时间轴事件约束与重叠规则
- 支持 `motion`（目标必须存在场景 `node_id`）、`expression`（目标必须为 `character_instance` 节点，背景/道具目标返回 `TIMELINE_TARGET_TYPE_MISMATCH`）、`camera`（目标必须 `target_instance_id='scene_camera'`）。本阶段明确拒绝 `lip_sync` 事件与 `anchor_mode='audio_relative'`（`TIMELINE_EVENT_KIND_UNSUPPORTED`/422，零行写入、不消耗 `command_id`）。
- 重叠按项目 `fps_num/fps_den` 精确 `Fraction` 计算起止微秒分数并判半开区间 `[start, end)`：同 `(target_instance_id, channel)` 重叠且非双方 `allow_overlap=True` 时抛 `409 TIMELINE_OVERLAP_CONFLICT`（`details` 含冲突事件对完整 ID），`scene_timelines` 无新行/revision 不变；不同通道或不同目标重叠合法；双方 `allow_overlap=True` 保存成功并带 `warnings` `TIMELINE_OVERLAP_WARNING`。
- 事件列表内事件 `id` 必须唯一（Schema 层拒绝重复事件 ID）。

### 9.5 快照、事务、引用保护、备份恢复与另存
- 场景快照 `scenes/<scene_id>.json`（`object_type='scene'`）与时间轴快照 `scenes/<scene_id>.timeline.json`（`object_type='scene_timeline'`）均带 `_snapshot`（`object_id, schema_version, revision, content_sha256` 等）+ `data` 信封。`json_snapshots` 分别记录两类快照的 `revision/content_sha256/status`（`pending_export/synced/export_failed`）。
- 保存协议与角色一致：DB 事务提交成功即事实成立；磁盘导出失败返回 HTTP 200 `committed=true, snapshot_synced=false` 与 `SNAPSHOT_EXPORT_FAILED` 警告，`POST .../snapshot-retry`（场景与时间轴各自独立端点）从 DB 重新导出且不增 `revision`。打开项目时 `reconcile_scene_snapshots` 对缺失/损坏/revision 或哈希不一致的快照自动从 DB 重建并返回 `SCENE_SNAPSHOT_REPAIRED` 警告，前端弹 `open-snapshot-repair-notice` 弹窗展示修复数量；过期孤儿快照跳过（`SCENE_SNAPSHOT_STALE_SKIPPED`/`TIMELINE_SNAPSHOT_STALE_SKIPPED`）；磁盘扫描严格按 `_snapshot.object_type ∈ {'scene','scene_timeline'}` 白名单，绝不动用户在 `scenes/` 自放的普通 JSON。
- 引用清理边界：
  - 场景节点引用图片写 `asset_references`：背景图 `source_type='scene_background', ref_role='background_image'`，道具图 `source_type='scene_prop', ref_role='prop_image'`，均钉住节点绑定的 `asset_revision`；角色实例引用角色外键，`ON DELETE RESTRICT` 加服务层 `CHARACTER_IN_USE`（`details` 含场景 ID/名称/实例数）双重保护。
  - 表情映射换图引用写 `source_type='expression_part', ref_role='component_image'`，`source_id` 对应被覆盖部件：保存时按该角色所有表情换图精确集合重建该标签行（去重），绝不删除 `character_component` 行或其他表情仍在引用的行；删除角色时同步清理 `expression_part` 行。
  - 删除场景清理 `scene_nodes`、`scene_timelines` 与该场景的 `asset_references`、`json_snapshots` 行（不删角色本身的表情映射表），磁盘 `.json` 与 `.timeline.json` 移入 `backups/orphan_quarantine/` 保持可读，绝不物理销毁。
- 备份恢复：手动备份含全部五表与不可变资产；恢复先生成 `pre_restore` 在线保护备份，换库后 `apply_migrations(..., atomic_batch=True)` 自动把旧备份库（如 v3）升级至当前 v4（补建空新表并保留恢复出的角色/资产），再重绑定连接、同步 `project.json`、角色与场景/时间轴 JSON，并将备份后新建而备份中不存在的场景/时间轴 JSON 从 `scenes/` 隔离移走（可读的隔离副本保留在 `backups/orphan_quarantine/`）。前端恢复成功后清空全部 `HistoryScopeManager` 历史栈并递增生命周期 epoch 重挂载编辑器。
- 另存为：生成新 `project_id` 与 `provenance.origin_project_id`，复制 `assets/`（含全部不可变版本图片）与业务表行；副本软件 JSON 快照由副本 DB 重新导出（无旧 revision 幽灵 JSON），所有 `asset_revisions.relative_path` 保持项目相对路径不依赖绝对路径。

### 9.6 前端预览、撤销作用域与拆包
- `ScenePreviewKonva.tsx` 为原生 Konva（未引入 `react-konva`）共享预览组件：场景页（拖拽节点、选中矩形高亮）与动作表情页（时间轴求值预览 `useTimelinePreview`、表情映射静态预览）复用同一渲染逻辑；图片经 `useAssetPreviewBlob` 走 `asset_revision` 为键的 LRU Blob 缓存（默认 32MB / 256 条），内容接口带 `asset_revision` 参数支持 ETag/304。
- 时间轴预览仅在渲染层计算求值与预览 IR，不回写静态草稿字段、不新增草稿 dirty；播放按计时器推进游标，暂停后游标保持不变、停止回 0；`+1帧` 用 `frameIndexFromUsExplicit(currentUs, ..., 'half_even')` 精确取最近帧号再前进一帧，避免微秒舍入误差导致 30fps 第 1 帧（33333 µs）floor 回 0 卡帧（3-T5 修复，步进为 half_even 最近帧号语义，30fps 下连续两帧实测 `33333 → 66667`）。
- 四个新作用域 key：`scene_assembly:<scene_id>`、`scene_timeline:<scene_id>`、`expression_map:<character_id>`、`action_preset:<action_id>`，与既有 `PROJECT_SETTINGS_SCOPE`（`project_settings`，及项目维度 key）、`character_assembly:<character_id>` 完全隔离；`App.tsx` 快捷键分发仅作用于当前激活页注册的编辑器 handle，关闭项目/切换/另存/恢复备份统一 `clearAll()` 清空全部栈。场景/表情映射页面为保留草稿常驻挂载，切回页面时 `useEffect` 只刷新素材/角色/模板下拉候选列表（`refreshAssetsAndChars`/`refreshPresets`），不覆盖本地未保存草稿。
- 生产构建对 `SceneAssemblyPage`、`MotionExpressionPage`、`ScenePreviewKonva` 等做独立懒加载拆包（实测产物 19.47 / 71.31 / 27.10 kB，gzip 7.53 / 23.48 / 10.00 kB）；主入口 chunk 615.25 kB 的 >500 kB 警告继续记入 `TD-010`。

### 9.7 GPU 与硬件加速边界（阶段 3 复核）
- 阶段 3 的 Pillow 图片处理、SQLite 事务、精确 `Fraction` 时间轴求值、场景 IR 矩阵编译与 Konva 2D 绘制均为 CPU 与常规浏览器 2D 渲染负载；本机 GT 730（2GB）不满足现代 NVENC 条件，**未接入也不虚报任何独显/NVENC 加速**。`AdapterSwitchConfig.enabled` 保持默认 `False`，外部文本/多模态/图像生成模型与 TTS 适配器未调用外部服务。NVENC/QSV/AMF 实测回退留待第 7 阶段（`TD-005`）。

## 10. 阶段 4 架构增量（文字排版渲染、文字动画与字幕轨）

### 10.1 DB v5 与自引用表安全迁移
- `0005_text_subtitles.sql` 将项目库 DDL 版本升至 **v5**，业务 `schema_version` 保持 **1**；`0001`–`0004` SQL 校验和与字节零改动。
- `scene_nodes` 需新增 `text_json` 列并把 `node_kind` CHECK 扩到 `'text'`；SQLite 官方 12 步表重建若直接在 `foreign_keys=ON` 事务内 `DROP TABLE` 会因自引用外键报错。为此 `migrator.py` 支持首行标记 `-- dvds:requires-foreign-keys-off`：事务外执行 `PRAGMA foreign_keys=OFF`，`BEGIN IMMEDIATE` 内用显式列名 `INSERT INTO scene_nodes_new (...) SELECT ... FROM scene_nodes` 迁移并保留 `scene_id`/`node_id` 与全部行，提交前执行 `PRAGMA foreign_key_check`（非空则抛错回滚），`finally` 恢复 `PRAGMA foreign_keys=ON` 并核验为 1。不带标记迁移仍维持 `foreign_keys=ON`、`atomic_batch` 语义不变。
- 新建 `scene_subtitle_tracks`（`scene_id` PK/FK、`revision`、`updated_at`）与 `subtitle_cues`（`cue_id` PK、`scene_id`、`text_node_id`、复合 FK `(scene_id, text_node_id)` 引用 `scene_nodes(scene_id, node_id) ON DELETE RESTRICT`）。因此场景普通保存必须走**差量节点 upsert**（保留既有节点行不 DELETE），拓扑父先子后插入、逆拓扑只删被移除节点，避免误触 FK RESTRICT。

### 10.2 纯文字/字幕内核与双端同源向量
- 纯函数层：`core/text_graphemes.py`（不拆 grapheme 簇）、`core/text_layout.py`（纯排版布局规则，接受抽象测量回调）、`core/subtitle_srt.py`（SRT 解析与序列化纯函数）、`core/subtitle_eval.py`（音频锚点精确分数换算、半开重叠、优先级 `(priority desc, start desc, id asc)` 裁决）、`core/timeline_eval.py`（`text` 事件求值与校验）。所有函数不修改传入的 `SceneNode`/`TextEntity`/cue/event 列表。
- `contracts/vectors/grapheme_vectors.json`（14 条）与 `text_layout_vectors.json`（12 条，固定伪测量表）由 Python pytest 与 Node `test:core` 双端跑同一 JSON 逐字段比对，前端实现位于 `modules/text/textModel.ts`。

### 10.3 Text Renderer 分层与缓存/诚实性设计
- `services/text_render_service.py` 负责真实字体 IO 与 FreeType：字体解析按 `FontRef.source_type` 分流——导入字体查 `project_fonts`/`assets` 项目相对路径并核对文件 SHA-256；系统字体只引用系统路径与 `face_index`（绝不复制到 `assets/fonts/`）。
- 字体缺失时**绝不回退 `project_settings.default_font_id`**：单条失败隔离（`ok=false, font_status='missing', layout=None`），整批其他节点继续排版；PNG 样张 `render_preview_png` 缺字直接抛 `409 TEXT_FONT_MISSING`。`expected_sha256` 不一致返回 `font_status='version_mismatch'` 并按当前真实文件排版（附 `FONT_VERSION_MISMATCH` 警告、预检归入 `version_mismatch_fonts` 非阻断）；静态字面字重不符附 `FONT_FACE_STYLE_DIFFERS` 警告且不伪造合成粗体。
- 性能：有界 LRU 缓存 `font_meta`/`sha`/`measure` 以 `(path, file_sha256, face_index)` 绑定（文件内容变则 key 变，不会读到旧缓存）；同 batch 按 `font_id` 分组共享路径解析与测量缓存。测试与生产加载 `.woff2`、`.ttc(face_index)`、可变字体 `wght` 均实测通过。光栅 PNG 用 Pillow `ImageFont` + RGBA 画布按 scale 外扩描边/阴影边距绘制，同请求两次输出字节完全一致。

### 10.4 字幕轨权威、快照、联动与跨聚合保护
- 字幕轨 `revision` 独立于 `scenes.revision` 与 `scene_timelines.revision`（均存于 `scene_subtitle_tracks`）；`SaveSubtitleTrackRequest` 的 `audio_anchor_starts_us` 仅用于保存/重叠检查与预检，**不写入事实表**（事实表只持久化 `cues`）。`anchor_mode='audio_relative'` 的 `offset_us` 存在 cue 内；无映射时 `evaluate_subtitles_at` 将其列入 `unresolved_cue_ids`，预检列入 `unresolved_audio_anchor_cues` 阻断 `ready=false`；若映射计算起点为负按 `AUDIO_ANCHOR_UNRESOLVED` 报错，绝不夹 0 激活。
- 字幕快照 `scenes/<scene_id>.subtitles.json` 信封 `_snapshot.object_type='scene_subtitle'`、`object_id=<scene_id>`、`revision` 为字幕轨自身 `revision`；`json_snapshots` 增对应行。写盘失败返回 200 `snapshot_synced=false` 且 `json_snapshots.status='export_failed'`，`snapshot-retry` 重导不增 revision。对账 `reconcile_scene_snapshots` 仅接管带匹配 `_snapshot.object_type` 的文件，篡改/过期自动从 SQLite 重建，幽灵行/文件清理并复制到 `backups/orphan_quarantine/`；无 `_snapshot` 或 `object_type='user_custom'` 的普通 JSON 字节不动。
- `shift` 联动在单事务内同时更新字幕轨与（`sync_timeline_events=True` 时）受影响字幕节点上的 `motion`/`text` 事件：遇 `start+delta<0` 抛 422 整体回滚；遇 `span.mode='frame'` 抛 422 `SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED` 整体回滚（不擅自做帧舍入）。成功时字幕 `revision` +1，有事件变动时时间轴 `revision` 也 +1 并同步两份 JSON；`base_revision`（及可选 `timeline_base_revision`）过期返回 409 零写。
- 引用保护整合：文字节点对导入字体的引用写入 `asset_references(source_type='scene_text', source_id=<node_id>, ref_role='font_file')`，`asset_index_service`、`font_service.check_font_dependencies` 的 `used_by` 与 `asset_service.collect_asset_references` 均合并 `scene_text` 来源；底层字体资产被引用时素材库移除返回 `409 ASSET_IN_USE`，移除项目字体登记返回 `409 FONT_IN_USE`。删除文字节点若被 `subtitle_cues` 引用返回 `409 SCENE_NODE_REFERENCED_BY_SUBTITLE`，确认 `remove_orphan_subtitle_cues=True` 后单事务删 cue（字幕 `revision` +1）并清理节点（场景 `revision` +1）；删除整个场景清理字幕表/引用/`json_snapshots` 并把 `.subtitles.json` 移入隔离区。手动备份/恢复与另存为复用既有聚合机制，v4 备份恢复自动升 v5，恢复后前端清空含字幕栈在内的全部撤销作用域。
- 导出前预检 `run_text_preflight` 支持传入未保存草稿 `scene`/`timeline_events`/`subtitle_cues`（省略则取已保存版本）且绝不写库；溢出检查始终检查完整终态文本，不因 typewriter 当前只显示部分字而漏报。

### 10.5 前端文字/字幕集成与撤销作用域
- `ScenePreviewKonva.tsx` 内部对文字签名 key 做 **120ms 防抖**调 `batchTextLayout`（竞态保护只采纳最新响应），导入字体用受控 `@font-face` 指向受 SHA 校验的内容接口、系统字体用 CSS family 引用；按后端 layout 的行/段（`seg.x_offset`）绘制多个 `Konva.Text`（高亮段单独着色）。缺字体时仅添加 `name='text-missing-box'` 红虚线 `Konva.Rect` 与固定提示文字 `⚠ 字体缺失（未静默替换）`，**不绘制节点原始正文**。容器暴露 `data-text-layout-count`、`data-text-missing-count`、`data-text-render-signature`、`data-text-visible-summary`、`data-text-diagnostics` 供自动化核对。文字节点选中框在 Group 局部坐标以 `x=0,y=0` 绘制（`name='selection-highlight-text'`），旧非文字选中框逻辑不动。
- `SceneAssemblyPage.tsx` 新建文字节点默认 `base_width=round(W*0.6)`、位置取相机观察点 `(camera.x, camera.y + offset)`，修复了 4-T4 初版误用 `x=W/2` 导致默认相机下文字落到画布最右侧的问题；`SubtitleTrackTab` 一键默认字幕节点同理取 `base_width=round(W*0.7)`、位于相机观察点下方 `0.32H`（均为阶段 4 自身节点逻辑修正，不改阶段 3 普通节点落点）。
- `editor/scopeHistory.ts` 仅追加导出 `subtitleTrackScope(sceneId)`（`subtitle_track:<sceneId>`），`HistoryScopeManager` 类体未改；`App.tsx` 提供 `subtitleHistoryRef` 并在 `clearAllWorkspaceHistories` 中一并 `clearAll()`。字幕草稿未保存切场景弹三选按钮（取消 / 放弃 / 保存并切换）。`TimelineTab` 本地事件重叠不在前端硬拦截（保存时由后端裁决）；`ev-text-channel-select` 用于修改当前选中事件的参数通道。

## 11. 阶段 5 架构增量（音频、音频相对时间锚点与嘴型视素）

### 11.1 数据权威与迁移边界
- SQLite 仍为唯一事实源：新增 `0006_audio.sql` 将项目库迁移版本从 5 升至 **6**（`LATEST_PROJECT_DB_VERSION == 6`），业务 `schema_version` 与 `project.json` 仍为 **1**。`0001`–`0005` SQL 零字节改动。
- 新增表 `scene_audio_tracks`（场景级独立音轨聚合与 `revision`）、`scene_audio_clips`（`UNIQUE(scene_id, clip_instance_id)`，复合外键 `(asset_id, asset_revision)` 引用 `asset_revisions` 钉住不可变音频版本，`track_lane` 0..15），并在 `character_components` 增加可空 `viseme` 列。引用同时写入 `asset_references`（`source_type='timeline_audio'`, `ref_role='audio_clip'`）。
- 音频二进制仍存于项目目录 `assets/audio/`（不入 SQLite BLOB），`asset_revisions` 记录音频元数据（`sample_rate`、`channels`、`duration_us`、文件 `sha256`）；`asset_service` 扩展支持 `asset_type='audio'` 的版本替换、历史版本查询、引用保护与完整性检测。

### 11.2 音频解析与波形分层
- WAV：标准库 `wave` + `audioop` 解析 PCM（8/16/24/32-bit）帧数、采样率、声道、精确分数时长（`Fraction(total_samples*10**6, sample_rate)` 半向上）与后端 `backend_pcm` 波形峰值（默认 128 桶，值域 `[0,1]`）。元数据缓存不跳过完整性 `sha256` 校验。
- MP3：纯 Python 帧头解析 + Xing/Info/VBRI 头 + 逐帧扫描精确计数 `total_samples`（含帧填充），计算 `duration_us`；后端不伪造 PCM 波形，返回 `waveform_peaks=null, waveform_source='browser_decode'`，真实波形与播放由浏览器 Web Audio `decodeAudioData` + `computePeakBuckets` 完成并明确标注来源。
- 不调用系统/Trae `ffmpeg`、`ffprobe` 或任何外部音频解码进程，不依赖 `librosa`/`pydub`，纯后端可在无 FFmpeg 的 Windows Python 3.11 环境运行。

### 11.3 `audio_relative` 统一解析与 `AUDIO_CLIP_IN_USE` 原子保护
- 时间轴事件与字幕 cue 共享同一解析公式：`resolved_start_us = audio_anchor_starts_us[clip_id] + anchor.offset_us`，绝对区间 `[resolved_start_us, resolved_start_us + duration_us)`；`audio_relative` 下 **`span.start_us` 绝不重复叠加**，`span.duration_us` 支持 `FrameSpan` 精确 `Fraction` 换算（如 NTSC 30000/1001 下 1 帧 = `100000/3003` µs）。
- 未提供/找不到片段映射或解析绝对起点 `< 0` 时返回 409 `AUDIO_ANCHOR_UNRESOLVED` 且零写入（绝不当 `t=0` 静默激活）；保存时间轴与字幕时服务端从 SQLite 音频片段自动合并起点映射，跨会话关闭重开无需 UI 重填内存映射。
- 保存音频轨移除被字幕或时间轴引用的片段时：`on_remove_anchor='reject'` 返回 409 `AUDIO_CLIP_IN_USE`（details 含 `subtitle_cue_ids`、`timeline_event_ids`），音频轨、字幕轨、时间轴三者 revision 均不变；`on_remove_anchor='unanchor_to_absolute'` 在单事务内按当前锚点起点把引用改写为 `absolute`（保留 `duration_us`）后再删片段，保持解锚前后区间与求值完全一致。
- 音频轨拥有独立 `revision` 乐观锁、`command_id` 幂等键、独立 `audio_track:<scene_id>` 前端撤销作用域与独立 JSON 快照 `scenes/<scene_id>.audio.json`（`object_type='scene_audio'`，快照失败不损坏 SQLite 事实源，可经 `POST .../audio-track/snapshot-retry` 恢复 `synced`）。

### 11.4 嘴型视素 `viseme` 与 IR 求值
- `VisemeName` 严格 8 值：`A / E / I / O / U / MBP / FV / REST`。`lip_sync` 时间轴事件仅允许 `event_kind='lip_sync' && channel='lip_sync'` 且目标为 `character_instance`（道具/文字/背景目标返回 422 `TIMELINE_TARGET_TYPE_MISMATCH`）；动作模板白名单不含 `lip_sync`。
- 区间结束采用保持末态/回落语义：同一角色在 `[0,1s)` A、`[1s,2s)` O、`[2s,3s)` 无事件时，`evaluate_timeline_at` 视素分别为 `A`、`O` 与回落 `REST`；从未被 `lip_sync` 关联的角色不进入 `visemes` 字典。
- 覆盖顺序：先 `apply_expression_overrides`（表情部件覆盖）再 `apply_viseme_overrides`（嘴型显隐），纯函数不修改传入组件对象。有匹配 viseme 部件时仅该 viseme 部件 `visible=True`；无匹配部件时回落 `REST` 部件；连 `REST` 也未配置时保持 tagged 部件原可见性；未标 `viseme` 的普通部件（如身体）不受影响。
- 前端预览与渲染修复（5-T5 收尾实测发现并修复，含 Node 回归测试）：
  1. `compileSceneIr` 原 `else` 分支把非图片节点一律当角色实例处理，遇到 `text` 字幕节点会抛 `CHARACTER_NOT_FOUND`；已收窄为 `else if (node.node_kind === 'character_instance')` 显式分支。
  2. `sceneEvalModel.ts` 新增 `evaluateTimelinePreviewSafe`：草稿中瞬时未解析锚点不再使 `TimelinePreviewSummary` / `ScenePreviewKonva` 渲染崩溃，回退基础场景态并返回错误码（`TimelinePreviewSummary` 显示非阻断警告 `timeline-preview-anchor-warning`）。
  3. 有声同步预览的 `activeCueTexts` 修正为遍历 `Map` 的 `Array.from(subEval.activeByNode.values())`（此前误用 `Object.values` 导致激活字幕数=1 但文本显示「（无）」）；本地 IR 求值异常通过 `data-local-ir-error` 属性透明暴露，不再静默吞错。

### 11.5 有声同步合成预览与性能/硬件加速口径
- `AudioTrackTab` 的「有声同步合成预览」用单一共享 Web Audio `AudioContext` 时钟驱动播放游标（seek 时调度各片段 `AudioBufferSourceNode`，按 `start_us`、`source_offset_sample`、`sample_count` 精确裁剪播放并乘 `volume`/静音开关），UI 动画帧读取同一游标驱动本地 `evaluateTimelineAt`/`compileSceneIr` 与 `ScenePreviewKonva` 渲染画面、嘴型与激活字幕；暂停冻结游标、恢复继续、停止归零并停止/断开全部活动源节点。`AudioBufferLruCache` 容量上限 8 防多素材撑爆内存。HTTP `preview-ir` 在播放期间低频节流请求存在短暂网络滞后，本地 IR 每帧与游标严格同步，暂停/停止后两者一致。
- 阶段 5 全部为纯 CPU 计算（Python 后端解析与校验、Node/浏览器波形、Web Audio 解码与调度），基准 `pure_cpu=true, gpu_used=false`；无独显加速虚报。编码加速偏好（GPU）仅为项目设置预留项，阶段 7 成片编码阶段生效。
- TTS 与强制对齐：`TTSAdapter`/`AlignmentAdapter` 接口契约与 Schema 完整，默认 `enabled=False, device='cpu'`；`GET /api/v1/audio-adapters` 查询状态，`POST` 对合法参数返回 503 `MODEL_FEATURE_NOT_CONFIGURED`、非法参数返回 422；`InMemoryMock*` 仅在 pytest 内存中验证契约，不落文件、不写 `assets` 表。
## 11. 阶段 6 架构增量（通用模型适配层、外部 DSL 编译与可审阅 AI 提案闭环）

### 11.1 分层与注册表边界（纯工具层 + 适配器接口，不内嵌 AI 调用）

```
用户指令 / 外部 DSL JSON
   │  （前端 ModelAdaptersTab 或 TimelineTab「AI / DSL 生成时间轴」审阅弹窗）
   ▼
FastAPI 路由层
  ├─ api/v1/model_adapters.py   （机器级：overview / PUT profile / test / text-generate / image-generate）
  └─ api/v1/ai_timeline.py      （项目级：dsl/compile 纯预览、ai-timeline/propose 纯内存预检、ai-generations 查询与 verify）
   ▼
服务层
  ├─ services/model_config_service.py（app.db KV 非密钥配置 + DPAPI 密钥文件 + 设备预算 resolve_device + redact_secrets + 注册表 create）
  ├─ services/ai_timeline_service.py（编排 propose：读 profile→开关守卫→registry.create→MockTextModelAdapter.generate→编译与预检）
  └─ services/motion_service.py      （save_scene_timeline：仅在 ai_origin 非空时做事务内重编译对账、上下文权威重读、journal 写入）
   ▼
适配器与插件注册（继承 1A adapters/ai/base.py ABC，通过 PluginRegistry category="ai_adapter" 注册）
  ├─ adapters/model/mock_adapters.py     （MockTextModelAdapter / MockImageGenerationAdapter；purpose="generic"|"dsl"）
  ├─ adapters/model/disabled_stubs.py    （外部文本/图像禁用桩：无条件抛 503 MODEL_FEATURE_NOT_CONFIGURED）
  └─ adapters/model/registry_factory.py  （build_model_plugin_registry / get_model_plugin_registry 单例，PLUGIN_META 与注册表一致）
   ▼
纯函数内核（无 DB/磁盘/网络副作用，不修改入参）
  ├─ core/mock_dsl_planner.py  （确定性中文/英文关键词与正则规则 → AnimationDslDocument；0 命中抛 AI_DSL_UNPARSEABLE）
  ├─ core/dsl_compiler.py      （AnimationDslDocument → TimelineEventEntity[] + DslResolvedItemInfo + source_sha256）
  └─ core/timebase.py          （1A seconds_to_us / align_seconds_to_frame_explicit，Fraction 精确运算，不静默舍入）

前端同构纯函数：
  modules/motion/dslCompiler.ts（BigInt 精确秒/帧换算 + 纯 TS 同步 SHA-256 事件 ID，与 Python 逐字节一致）
  modules/motion/aiDraftModel.ts（mergeProposalIntoTimelineDraft / buildAiGenerationOrigin，纯函数不改 draft 入参）
  modules/system/ModelAdaptersTab.tsx（React.lazy 机器级配置面板） + TimelineTab 内嵌 AI/DSL Modal 与生成记录卡片
```

- **保护边界**：1A `schemas/api.py`（`AdapterSwitchConfig` 默认 `enabled=False`、`api_key` `writeOnly=True`）、`plugins/registry.py`（`DEFAULT_PLUGIN_CATEGORIES` 8 项）与 `adapters/ai/base.py` 零改动；`MultimodalAdapter` 不实例化文件读取实现。阶段 5 `core/audio_adapters.py` 与 `api/v1/audio_adapters.py` 零改动。

### 11.2 密钥安全与脱敏链路
- 非密钥配置与密钥物理分离：非密钥 profile 存 `DVDS_HOME/app.db`（`app_settings` KV，机器级跨项目共享），密钥存 `DVDS_HOME/secrets/model_api_keys.json`（Windows DPAPI 当前用户域密文 base64，`core/atomic_io` 原子替换）。密码框永不回填，`api_key=None` 保留、非空覆盖、`""`/`clear_api_key` 清除。
- 读取密钥仅在发起适配器调用前于内存组装 `AdapterSwitchConfig(enabled=..., provider=..., model=..., api_key=...)`（Mock 无需密钥）；日志只记 `profile_key/plugin_name/device/device_fallback/latency_ms` 与 prompt sha256 前 16 位，错误 `details` 不含 `api_key`；`redact_secrets` 对已知密钥统一替换为 `***REDACTED***`（包括 prompt 入库前的兜底脱敏与重算哈希）。
- 网络与子进程零调用通过双重防线保证：① 外部执行器是抛 503 的禁用桩；② pytest 与 E2E 启动前均用 Python `ast` 静态审计阶段 6 相关模块源码树无 `socket/httpx/requests/urllib/aiohttp` 网络导入与 `subprocess`/`os.system` 进程调用。

### 11.3 双端同构编译与「AI 提案 ≠ 已提交事实」闭环
- Python `dsl_compiler.py` 与 TS `dslCompiler.ts` 共享 `contracts/vectors/dsl_compiler_vectors.json`：秒字符串用十进制解析成精确分数/整数微秒（TS 用 BigInt 分子分母运算），SHA-256 使用标准 64 轮纯 TS 同步实现（`sceneEvalModel.ts` 的 `sha256Bytes(string)`），因此 `event.id`（`evt_<sha256[:32]>`）与 `proposal_sha256` 在前后端完全一致。
- **提案阶段（propose / dsl/compile）**：纯只读数据库 + 纯内存编译，返回候选事件、`proposal_sha256`、`can_apply` 与硬/软冲突；未写 SQLite、未写 JSON 快照、未增 `operation_journal`、未改 `revision`。
- **应用阶段（应用到本地草稿）**：前端 `mergeProposalIntoTimelineDraft` 在本地 draft 副本上追加事件并跑客户端 `validateSceneTimelineClient`（若本地已有未保存草稿则基于本地 draft 合并检查），调用既有 `applyDraft` 写入 `sceneTimelineScope(sid)` 撤销栈，因此 Ctrl+Z / Ctrl+Y 直接由既有作用域历史栈撤销/重做；同时在 `pendingAiOriginRef` 暂存 `AiGenerationOrigin`（含 `candidate_event_ids`）。若用户撤销掉部分候选事件，保存时自动过滤仍在草稿中的候选 ID；全部被撤销则按普通保存（`ai_origin=None`）提交。重载/切换场景清空 `pendingAiOriginRef`。
- **提交阶段（手动保存）**：只有用户显式点击「保存时间轴」才发起 `PUT .../timeline`。后端不信任前端自报上下文：在写库同一事务内用当前 DB 场景节点/音频片段/fps 重编译 `dsl_document` 并校验哈希与 `candidate_event_ids`，权威生成 `context_summary`，原子写入 `scene_timelines`、快照索引与 `operation_journal`（`ai_generation_record`）。后续用户手动增删事件不会改变已落库生成记录中的原始提案快照；`verify` 接口以 `applied_event_ids` 核对当前保存时间轴中这些事件是否仍在且未变。
- **恢复与备份架构语义**：AI 生成记录与时间轴数据同在 `project.sqlite3` 中，因此「关闭/重开」与「整库 SQLite 手动备份/恢复」天然保持时间轴与生成记录的一致回退，无需额外跨表补偿事务（详见 `data-schema.md` 与 `tech-debt.md` TD-037 的 save-as 账本清空边界）。

### 11.4 前端工作区与性能/硬件边界
- `App.tsx` 顶部菜单 key 保持 `'future-ai-tools'`，label 更新为「外部模型/AI 工具配置（模型与 AI 适配器）」，点击执行 `goHomeTab('adapters')`（`setActiveNav('home')` + `setHomeTabKey('adapters')`）；`TabsRouter` 在 `activeKey==='adapters'` 时无论是否打开项目都直接渲染懒加载 `ModelAdaptersTab`（未打开项目时不显示通用 fallback Alert，方便先配置机器级适配器）；已开项目 `Tabs` 末尾新增 `key='adapters'` 标签。
- 左导航严格保持 6 项（`navConfig.ts` 零改动），「视频制作」仍为未实现占位；动作与表情仍保持原 5 个子标签（时间轴 AI 功能集成在 `TimelineTab` 工具栏与弹窗内，不新增第 6 个子标签）。
- **硬件与性能口径**：所有阶段 6 Mock 计算（文本规则解析、Pillow 内存色块图、SHA-256 哈希、DSL 编译与重叠预检、SQLite 事务、DPAPI 调用）**纯 CPU 执行**，`device_used` 如实为 `cpu`；`resolve_device` 只做设备规划与预算检查（本机 GT 730 2GB 在 `vram_budget_mb=8192` 下实测 `device_fallback=true` 回退 `cpu`），不虚报独显推理加速。`ModelAdaptersTab` 懒加载独立 chunk（构建实测约 14.94 kB / gzip 5.56 kB），不影响主包以外其他页面加载。

## 12. 阶段 7 架构增量（视频制作：分镜、总时间轴、光栅/混音、编码导出与核验账本）

### 12.1 数据与生命周期架构
- **唯一事实源**：分镜（单例行 `storyboard_id='default'`，`shots_json` + `revision`）与导出账本（`export_jobs`）均落在项目 `project.sqlite3`（迁移 v7，`0007_video_export.sql` 只新增两表与两个索引，不动 `0001~0006`）；MP4 二进制与临时混音 WAV 只落文件系统，绝不入库。JSON 快照聚合契约 `ProjectSnapshotFile` 不扩改。
- **事务与并发**：分镜保存 `storyboard_service.save_storyboard` 走 `BEGIN IMMEDIATE`、幂等 `command_id` 指纹校验与 `base_revision` 乐观锁，服务端钉住各镜头当前 `scene_timeline_revision`；区间校验 `trim_start_us + duration_us <= max(场景时间轴 duration_us, 未静音音频片段结束时间)`。
- **备份/恢复与另存为**：手动备份/恢复基于 SQLite 在线整库备份与回写（恢复前自动生成 `pre_restore` 保护备份），分镜与 `export_jobs` 随整库一并原子回滚。既有 save-as 用 SQLite `src_conn.backup()` 整库复制后改写新 `project_meta` 并清理会话/恢复快照/`operation_journal`：分镜与 `export_jobs` 记录被一并复制到副本，但历史行的 `output_path` 仍指源项目导出文件路径（仅作历史展示，核验接口按真实磁盘文件计算 sha256 与全片解码，文件缺失/篡改返回 200 且 `sha256_matches=false`）。
- **运行中保护**：`main.py` 在 `POST /api/v1/projects/close` 路由层检查活动导出任务（`pending/running`），存在时返回 **409 `EXPORT_JOB_RUNNING`**（不改受保护的 `project_service.py`）；服务启动时 `recover_interrupted_jobs` 把上次异常退出遗留的 `pending/running` 账本标记为 `failed` 并清理孤儿临时文件。

### 12.2 成片渲染与混音流水线（纯 CPU、确定性、无 ffprobe 双核验）
```
分镜 SQLite (video_storyboards, revision)
  -> 整片镜头半开区间 [global_start_us, global_end_us) 与 Fraction 精确帧时间 compute_master_frame_time_us
  -> 导出开始读取一次项目快照（渲染循环不再访问项目 SQLite；producer 字体解析用独立只读连接）
  -> 逐帧 compile_scene_ir / evaluate_timeline_at 精确求值 + 镜头区间字幕 cue 过滤
  -> FrameRasterizer (Pillow RGBA 光栅化，frame_renderer.py)
  -> 有界背压队列 Queue(maxsize=max(1, min(frame_buffer_count, 8)))
  -> FFmpeg stdin 管道 (-f rawvideo -pix_fmt rgba -s WxH -framerate num/den -i pipe:0)
     + 音频混音 WAV 临时文件 (-i mix.wav)：WAV 纯 Python wave 解码、MP3 由 FFmpeg 解码统一 PCM，
       mix_clips_to_s16le 同参数直通 + 稳态块加法 + 淡入淡出/重叠逐帧防削波限幅 s16
  -> 编码参数：libx264 -preset medium -crf CRF -pix_fmt yuv420p；硬编映射见 12.3；
     -r fps_num/fps_den -color_primaries bt709 -color_trc bt709 -colorspace bt709；
     含音频 -c:a aac -b:a 192k -ar <sr>，无音频 -an；-movflags +faststart -progress pipe:1
  -> 写 .{stem}.{export_id}.part.mp4 临时文件（注意实际命名是 .part.mp4，非方案早期文字示例 .partial.mp4）
  -> 核验：纯 Python MP4 box 解析（avc1 / mp4a、分辨率、容器时长容差 150ms）+ ffmpeg -v error -xerror 全片解码
     （本机无 ffprobe，双保险兜底）+ 非静音/时长核对
  -> os.replace(part_path, final_path) 原子落盘（同卷原子替换）+ export_jobs 写 succeeded / file_sha256 / 时长
  -> 取消或失败：终止编码子进程、清理 .part.mp4 与临时混音 WAV，账本记 cancelled/failed 与 error_code
```

### 12.3 编码器自检、优先级与回退策略
- **自检为真实命令行试编码**：`ffmpeg_runtime.probe_ffmpeg` 每次显式自检（`use_cache=False` 接口路径）运行 `-version`、`-encoders`、`-decoders`（核对 `aac` 编码器与 `libmp3lame`/MP3 解码列表），并对 `h264_nvenc`、`h264_qsv`、`h264_amf`、`libx264` 各跑 1 帧编码验证 `listed_in_ffmpeg` 与 `one_frame_self_check_passed` 双条件。
- **选择纯函数 `encoder_policy.select_video_encoder`**：`cpu` 模式恒选 `libx264`（`used_fallback=false`）；显式 `preferred_encoder` 非 `auto`/`libx264` 且自检未过时回退 `libx264` 并标 `used_fallback=true`；`auto` 模式按 `_HW_PRIORITY = ("h264_nvenc", "h264_qsv", "h264_amf")` 顺序找第一个列表存在且 1 帧自检通过者，全失败则回退 `libx264`（若列表中存在但自检失败或用户强制 `hardware`，`used_fallback=true`）。输出固定 `pixel_format=yuv420p`、BT.709 色彩矩阵。
- **质量参数与中途失败**：`build_video_encoder_args` 中 `libx264` 用 `-preset medium -crf <crf>`；NVENC 用 `-cq min(crf,51)`；QSV 用 `-global_quality <crf>`；AMF 用 `-rc cqp -qp_i <crf> -qp_p <crf>`（直接沿用 CRF 数值映射，未按硬件独立标定码率曲线，记 TD-043）。非 CPU 编码执行中途非取消失败时调用 `fallback_after_encoder_failure` 以 `libx264` 重跑并在 `attempts_json` 记录尝试历史、标记 `used_fallback=true`。
- **字体与字幕烧录**：字幕与文字节点全部走项目字体光栅器（`text_render` 与 `frame_renderer` 提取公共 `text_canvas_origin_offset` 原语，PNG 字节输出不变）；若分镜用到文字/字幕但项目缺对应已注册字体，预检报 `EXPORT_FONT_MISSING` 阻断。原因：①不静默回退系统字体可避免跨设备字形/度量漂移导致成片换行与预览不一致；②系统字体受授权约束，只引用不复制分发，未导入授权字体的字形不应被静默打包进成片。

### 12.4 单顺序渲染 worker 取舍与本轮性能优化（像素零变化）
- **单顺序 worker 决策**：第一版成片导出固定单顺序渲染 worker（`max_parallel_frame_workers` 不用于并行乱序出帧，记 TD-041）。原因：①保证帧序严格单调送入 FFmpeg stdin（无需额外重排缓冲）；②共享有界 LRU 光栅缓存命中率高且内存上界可证明；③多进程/多线程 Pillow 与 Python 求值在 Windows 上有 GIL/序列化与进程启动成本。已有有界队列 + `frame_buffer_count` 背压 + 包围盒裁剪降低单帧开销；`test_export_frame_queue_maxsize_linked_to_frame_buffer_count` 实测 `frame_buffer_count` 变化直接决定队列 `maxsize`。
- **本轮性能优化（仅改阶段 7 自有新文件）**：
  - `frame_renderer.py`：按图层变换后屏幕包围盒裁剪，仅对画布交集区域做 `Image.transform` 重采样再 `alpha_composite`；文字/字幕缓存 PNG 预裁全透明边并同步修正仿射偏移；纯整数平移图层免 BICUBIC 重采样直接 `alpha_composite`（事先实测 Pillow 整数平移 BICUBIC 与直接合成逐位一致）；缓存改为 `OrderedDict` LRU，图片默认/上限 ≤32 条、≤256 MiB，文字 ≤128 条、≤128 MiB，`stats()` 实时累加字节。
  - `audio_mixdown_service.py`：同采样率/声道且参数默认片段直通；稳态重叠段用 `zip` 块加法替代逐样本 Python 函数调用；仅当存在淡入淡出且重叠时走逐帧保底公式；删除无效空转循环并一次性构造限幅 `array('h', ...)`。
- **优化前后对比（纯 CPU 实测，`7-benchmark-raw.json`）**：1080p 光栅 mean **559.716 → 76.58 ms**（p95 **603.157 → 79.535 ms**，约 7.3×）；960×540 libx264 48 帧导出 wall **38.795 → 6.798 s**（约 5.7×，精确 48 帧，音视频/容器时长均精确 2,000,000 μs）；30s 4 轨混音 mean **10487.387 → 1898.251 ms**（约 5.5×）。同一基准场景优化前到全部优化后 20 次重复渲染 RGBA SHA256 恒为 `c3e70fb31f32002fd726a39a9c36c27fafe3e6dbf472436be451653abcf033fb`，实现「性能提速但像素逐位零变化」。
