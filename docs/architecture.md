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
