# 架构设计（以批准路线为准）

## 1. 总体分层与边界

```
前端 UI (React + AntD；1A-4 仅提供最小联调页，正式桌面工作区在 1B 接入)
  ↓ 仅调用统一 API 客户端 (src/api/client.ts，1A-4 已实现)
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

## 5. 数据可靠性设计（5.1 / 5.2 已在 1A-2 实现，5.3 属 1A-3 待实现）

> 5.1 和 5.2 已经 1A-2 编码与实测验证；5.3 及本段中注明 1A-3 的功能仍未实现，验收时不得视为已完成。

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
