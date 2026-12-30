# API 与错误契约

## 当前状态（1A-2 已实现）

已启动可用的最小 FastAPI 应用（`app.main:create_app`，Uvicorn 实测启动并通过真实 TCP HTTP 测试）：

| 方法 | 路径 | 请求体 | 响应模型 | 说明 |
|---|---|---|---|---|
| GET | `/api/v1/health` | 无 | `HealthResponse` | 返回 `status='ok'`、应用版本与核心 schema 版本 |
| POST | `/api/v1/projects` | `CreateProjectRequest` | `OpenProjectResult` | 在指定空目录（或尚不存在目录）新建并打开项目 |
| POST | `/api/v1/projects/open` | `OpenProjectRequest` | `OpenProjectResult` | 打开已有项目目录；自动执行迁移检查与快照对账修复 |
| GET | `/api/v1/projects/current` | 无 | `CurrentProjectResponse` | 读取当前打开项目（来自 SQLite） |
| PUT | `/api/v1/projects/current` | `SaveProjectRequest` | `SaveProjectResult` | 基于 `base_revision` 保存并返回最新 revision 与快照同步状态 |
| POST | `/api/v1/projects/close` | 无 | `CloseProjectResponse` | 正常关闭当前项目（会话置 `closed`，不递增内容 revision） |

### 请求与响应要点
- `SaveProjectRequest`：`base_revision`、`command_id`（8–128 位字母数字下划线连字符）、`name`、`description`、`settings`、可选 `default_font_id`（显式传 `null` 表示清空，不传字段表示保持不变）。
- `SaveProjectResult`：`committed`（数据库事务是否已提交）、`snapshot_synced`（`project.json` 是否同步成功）、`idempotent_replay`（是否命中 `operation_journal` 幂等重放）、`revision`、`project`、`warnings`。
- 所有请求经中间件分配 `request_id` 并在响应头 `X-Request-ID` 返回；错误响应中的 `error.request_id` 与响应头一致。
- `app.main` 模块导入与 `create_app()` **零文件系统副作用**（有子进程回归测试保证）；运行目录只在 lifespan 启动时创建，测试全部指向临时目录。

## 1A-1 基础 Schema 与通用错误

- `ErrorResponse`：`{ error: ApiErrorPayload }`
  - `ApiErrorPayload`：`code`、`category`、`message`、`source`、`suggestion`、`request_id`（可空）、`details: ErrorDetailItem[]`（`{key, value}` 字符串键值对列表，不使用自由字典）。
- `ApiWarning`：`{ code, message, suggestion }`（例如后续阶段 `SNAPSHOT_EXPORT_FAILED` 非致命警告）。
- `AdapterSwitchConfig`：`enabled=False`（默认关闭）、`provider`、`api_key`（JSON Schema 标 `writeOnly: true`）、`base_url`、`model`。

## 统一错误码命名空间（1A-1 纯内核已使用）

| 模块 | 错误码 | 触发条件 |
|---|---|---|
| 时间 | `TIME_TYPE_INVALID` | 非字符串/非 Decimal 或整数类型不符 |
| 时间 | `TIME_INVALID_DECIMAL` | 非普通十进制字符串（含科学计数法） |
| 时间 | `TIME_PRECISION_OVERFLOW` | 超出整微秒精度且未显式允许舍入 |
| 时间 | `TIME_NEGATIVE` | 时间为负、帧率非正整数 |
| 时间 | `TIME_DIVISION_BY_ZERO` / `TIME_ROUND_MODE_INVALID` / `TIME_INTEGER_OVERFLOW` | 非法分数或舍入参数 |
| 变换 | `INVALID_TRANSFORM` | 矩阵不可逆（零缩放等奇异矩阵） |
| 变换 | `HIERARCHY_DUPLICATE_ID` / `HIERARCHY_PARENT_NOT_FOUND` / `HIERARCHY_CYCLE` / `HIERARCHY_NODE_NOT_FOUND` | 层级结构非法或循环引用 |
| 变换 | `INVALID_DISPLAY_SIZE` | 显示尺寸参数缺失或为负 |
| 插件 | `PLUGIN_DUPLICATE` / `PLUGIN_NOT_FOUND` / `PLUGIN_CATEGORY_UNKNOWN` / `PLUGIN_NAME_INVALID` / `PLUGIN_VERSION_INVALID` | 注册表冲突、未找到或非法命名 |
| 插件 | `PLUGIN_API_VERSION_MISMATCH` / `PLUGIN_PARAMS_MODEL_INVALID` / `PLUGIN_PARAMS_NOT_STRICT` / `PLUGIN_FACTORY_INVALID` | 接口版本不兼容或参数模型未满足强类型约束 |
| 适配器 | `MODEL_NOT_ENABLED` | 外部模型/工具 `enabled=False` 时调用接口 |

## 1A-2 新增错误码

| 错误码 | HTTP 状态 | 含义 |
|---|---|---|
| `DB_NOT_FOUND` | 404 | 目标目录不含 `project.sqlite3` |
| `PROJECT_NOT_OPEN` / `PROJECT_ALREADY_OPEN` | 409 | 未打开项目或已有项目处于打开状态 |
| `PROJECT_DIR_NOT_EMPTY` | 409 | 新建项目目标目录非空（保护已有用户文件） |
| `REVISION_CONFLICT` | 409 | 保存 `base_revision` 与数据库当前 revision 不一致 |
| `COMMAND_CONFLICT` | 409 | 相同 `command_id` 携带了不同的请求载荷 |
| `UNSUPPORTED_PROJECT_VERSION` / `UNSUPPORTED_PROJECT_SCHEMA` | 409 | 项目版本高于当前软件支持范围，拒绝降级破坏 |
| `PATH_ESCAPE_FORBIDDEN` / `PATH_TRAVERSAL_FORBIDDEN` | 403 | junction/symlink 或 `..` 越出项目根 |
| `REQUEST_VALIDATION_ERROR` | 422 | Pydantic 字段、类型或约束校验失败 |

## 1A-3 可靠性接口（已实现）

| 方法 | 路径 | 请求体 / 参数 | 说明 |
|---|---|---|---|
| POST | `/api/v1/projects/backup` | 无 | SQLite `Connection.backup()` 在线备份至 `backups/`，切回 `journal_mode=DELETE` 独立文件，`integrity_check` + 外键检查通过并生成 `.manifest.json`（含 SHA-256） |
| GET | `/api/v1/projects/backups` | 无 | 列出备份清单（含 `manual` 与 `pre_restore` 类型） |
| POST | `/api/v1/projects/restore` | `RestoreBackupRequest` | **必须显式 `confirm=true`**；校验备份 SHA-256、完整性及同属一个 `project_id`；覆盖前自动生成 `pre_restore` 保护备份；经同目录 staging 原子替换主库并重建会话与快照 |
| POST | `/api/v1/projects/save-as` | `SaveAsRequest` | checkpoint + `Connection.backup` 导出独立库，新 `project_id`、`revision=1`、写入 `origin_project_id`/`origin_revision`，复制 `assets/` 与 `scenes/`（不复制 `cache/` 与 `backups/`），目标须空目录或与当前项目不重叠 |
| POST | `/api/v1/projects/autosave` | `AutosaveDraftRequest` | 仅写 `recovery_snapshots`（保留最近 10 份 active），不改主表、不递增 `project_meta.revision`、不动 `project.json` |
| GET | `/api/v1/projects/recovery/drafts` | `include_superseded=false` | 动态计算恢复分档：`base_revision == current_revision` → `clean_recovery`；`< current_revision` → `stale_recovery_candidate` |
| POST | `/api/v1/projects/recovery/drafts/{id}/preview` | `RecoveryMergePreviewRequest` | **只读**差异对比与字段勾选合并预览；默认 `selected_fields=[]` 不合并任何字段；返回给编辑器的 `base_revision_for_editor` 恒等于当前主库 revision；陈旧草稿附 `STALE_RECOVERY_REQUIRES_SELECTION` 警告 |
| POST | `/api/v1/projects/recovery/drafts/{id}/export` | 无 | 导出草稿 JSON 参考副本至 `backups/recovery_drafts/`，不修改草稿在库状态 |
| POST | `/api/v1/sessions/heartbeat` | `HeartbeatRequest` | 更新活跃会话 `last_heartbeat_at`；非 active（closed/superseded/expired）会话返回 409 `SESSION_NOT_ACTIVE` |
| POST | `/api/v1/sessions/takeover` | `SessionTakeoverRequest` | 显式把目标活跃会话标记 `superseded`；超时未心跳会话在下次 `open_project` 时标记 `expired`（默认心跳 15s / 超时 30s，配置可调） |
| POST | `/api/v1/files/scan-orphans` | 无 | 扫描 `file_operation_journal` 中 `pending` 条目并与磁盘实际文件 SHA-256 核对；另只读统计 `assets/` 下无账本的用户文件数量 |
| POST | `/api/v1/files/resolve-orphan` | `OrphanResolveRequest` | 仅接受账本中存在的 `pending` `operation_id`：`recover_import`（校验哈希后转 committed）、`quarantine`（移入 `backups/orphan_quarantine/` 隔离，绝不物理删除）、`abort_ledger`（转 aborted 并仅清理软件自建的 `.incoming` 临时文件） |

### 1A-3 新增错误码（HTTP 状态）
- 404：`BACKUP_NOT_FOUND`、`RECOVERY_DRAFT_NOT_FOUND`、`SESSION_NOT_FOUND`、`FILE_OPERATION_NOT_FOUND`
- 409：`RESTORE_CONFIRMATION_REQUIRED`、`BACKUP_INTEGRITY_MISMATCH`、`BACKUP_INTEGRITY_FAILED`、`BACKUP_PROJECT_MISMATCH`、`RECOVERY_DRAFT_NOT_ACTIVE`、`SESSION_NOT_ACTIVE`、`FILE_OPERATION_INVALID_STATE`、`FILE_OPERATION_HASH_MISMATCH`、`ORPHAN_LEDGER_ENTRY_NOT_FOUND`、`ORPHAN_TARGET_NOT_RECOVERABLE`、`SAVE_AS_PATH_OVERLAP`

---

## 1B 全量 API 清单（共 41 个业务/系统接口 + 静态与 SPA 托管）

> 当前 FastAPI 为 `0.170.1`：子路由器通过 `app.include_router` 以 `_IncludedRouter` 惰性占位挂载（运行时展开，功能与常规路由完全一致）。以下列表已对照源码装饰器逐条核对。

### A. 健康检查、项目核心、备份恢复与快照（主路由 + 扩展）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 存活与版本探针（不依赖打开项目） |
| POST | `/api/v1/projects` | 新建项目（目标须空目录或不存在） |
| POST | `/api/v1/projects/open` | 打开项目；若 DDL 版本低于当前（如 0001 库），默认 `confirm_migration=false` 返回 `409 PROJECT_MIGRATION_REQUIRED` 提示先备份升级；前端确认后传 `confirm_migration=true` 自动备份并迁移 |
| POST | `/api/v1/projects/inspect` | 只读预检目标目录（是否含项目库、DB 版本、是否需迁移、是否损坏、是否非空目录等），前端打开/新建前弹确认依据 |
| GET | `/api/v1/projects/current` | 读取当前打开项目聚合与快照状态 |
| PUT | `/api/v1/projects/current` | 保存项目（`base_revision` 乐观锁、`command_id` 幂等），过期版本返回 `409 REVISION_CONFLICT` |
| POST | `/api/v1/projects/close` | 正常关闭项目并清理会话 |
| GET | `/api/v1/projects/snapshot/status` | 查询 `project.json` 与 `json_snapshots` 同步状态（`synced/pending_export/export_failed`） |
| POST | `/api/v1/projects/snapshot/retry` | 快照导出失败后手动从 SQLite 重试导出（不会覆盖 DB） |
| POST | `/api/v1/projects/backup` / GET `/api/v1/projects/backups` | 在线备份 / 备份列表 |
| POST | `/api/v1/projects/restore` | 恢复备份（`confirm=true`，自动建 `pre_restore` 保护备份） |
| POST | `/api/v1/projects/save-as` | 另存为新 `project_id` 副本（含 1B 字体表与导入字体文件，不复制 `cache`） |
| POST | `/api/v1/projects/autosave` | 写 `recovery_snapshots` 自动草稿（不改主表与 `project.json`） |
| GET | `/api/v1/projects/recovery/drafts` | 恢复草稿列表（含分档与 `current_revision`） |
| POST | `/api/v1/projects/recovery/drafts/{snapshot_id}/preview` | 只读差异合并预览 |
| POST | `/api/v1/projects/recovery/drafts/{snapshot_id}/export` | 导出草稿参考 JSON |
| POST | `/api/v1/projects/recovery/drafts/{snapshot_id}/discard` | 放弃草稿（标记 `discarded`，不改主表） |
| POST | `/api/v1/sessions/heartbeat` / POST `/api/v1/sessions/takeover` | 会话心跳 / 显式接管 |
| POST | `/api/v1/files/scan-orphans` / POST `/api/v1/files/resolve-orphan` | 账本孤儿文件扫描 / 用户选择恢复或隔离 |

### B. 字体管理与系统字体（`app/api/v1/fonts.py`，12 个）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/system/fonts/scan` | 扫描本机系统字体（注册表+目录），写本机 `app.db.system_fonts` 缓存；返回 `SystemFontScanSummary`（扫描/解析/复用缓存/跳过统计与耗时） |
| GET | `/api/v1/system/fonts` | 分页查询系统字体缓存（支持 `offset/limit` 与家族名过滤） |
| GET | `/api/v1/projects/{project_id}/fonts` | 分页查询项目已登记字体（含 `is_default`、`resolved` 信息） |
| POST | `/api/v1/projects/{project_id}/fonts/register-system` | 按 `font_key` 把系统字体登记为项目身份引用（仅写 `project_fonts`，`font_asset_id=NULL`，不复制文件、不写 `assets`） |
| POST | `/api/v1/projects/{project_id}/fonts/import` | `multipart/form-data` 流式上传导入项目字体：字段 `file` 与 `confirm_license_reviewed`（必填且须为 true）、可选 `user_license_note`；`confirm_license_reviewed` 不为 true 直接 `422 LICENSE_REVIEW_CONFIRMATION_REQUIRED` 且零临时目录/零落盘 |
| GET | `/api/v1/projects/{project_id}/fonts/missing-check` | 字体依赖缺失检测，返回 `FontDependencyReport`（`resolved / missing / version_mismatch` 及 `used_by`） |
| PUT | `/api/v1/projects/{project_id}/fonts/default` | 设默认字体（`font_id`、`base_revision`），同步写 `project_settings.default_font_id`、`asset_references` 引用并保存项目（revision +1，受乐观锁保护） |
| GET | `/api/v1/projects/{project_id}/fonts/{font_id}` | 字体详情（含 `fsType` 元数据、内嵌许可文本/URL、许可备注与 `user_reviewed_at`） |
| GET | `/api/v1/projects/{project_id}/fonts/{font_id}/file` | 项目导入字体的受控 `@font-face` 预览文件：响应前**重新计算磁盘 SHA-256 与库内记录比对**，不一致返回 `409 FONT_FILE_HASH_MISMATCH`（防止外部篡改悄悄换脸），附内容哈希 ETag/Cache-Control 私有缓存头 |
| GET | `/api/v1/projects/{project_id}/fonts/{font_id}/references` | 查询字体引用清单（默认字体 `project_settings.default_font_id`、`asset_references` 等） |
| PATCH | `/api/v1/projects/{project_id}/fonts/{font_id}/license` | 保存用户许可备注 `user_license_note` 与许可核对勾选（仅勾选确认时写入带时区 `user_reviewed_at`，取消勾选不抹除历史时间戳） |
| DELETE | `/api/v1/projects/{project_id}/fonts/{font_id}` | 移除项目字体登记记录：若被默认设置或资产引用则 `409 FONT_IN_USE` 并返回引用清单；仅移除登记，**绝不物理删除磁盘字体文件** |

### C. 硬件画像、系统设置与健康检查（`app/api/v1/system.py`，7 个）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/system/hardware` | 只读硬件画像（CPU 逻辑核、内存 MB、GPU 名称/厂商/驱动/显存与 `is_virtual_adapter`、PATH 中是否配置 FFmpeg；不启动 FFmpeg 或 GPU 程序） |
| GET | `/api/v1/system/hardware-settings` | 读取机器级 `HardwareAccelerationSettings`（存 `app.db.app_settings`） |
| PUT | `/api/v1/system/hardware-settings` | 保存 `HardwareAccelerationSettings`（`video_encoder_mode`、`preferred_encoder`、`browser_render_mode`、`max_parallel_frame_workers`、`frame_buffer_count`） |
| GET | `/api/v1/system/settings` | 读取 `AppRuntimeSettings`（字体上传上限 MB、自动保存开关与间隔、跨设备打包是否含导入字体、预览缓存预算 MB） |
| PUT | `/api/v1/system/settings` | 增量更新 `AppRuntimeSettings`（`AppRuntimeSettingsPatch`） |
| GET | `/api/v1/system/recent-projects` | 最近打开项目列表（来自 `app.db.project_registry`，跨 `DVDS_HOME` 重启后从项目目录自包含数据重建） |
| GET | `/api/v1/projects/health-check` | 当前项目路径健康检查（目录可读写、SQLite integrity+FK、DB 迁移版本与业务 schema 版本、快照同步状态、孤立账本数、磁盘剩余空间共 6 项） |

### D. 1B 静态托管与单端口行为
- `frontend/dist/index.html` 与 `dist/assets/` 已存在时，`start_app.ps1` 启动的单进程 Uvicorn 同时挂载 `/assets/*` 静态资源与 SPA `GET /{full_path:path}` 回退到 `index.html`（支持刷新子路由）。
- SPA fallback 对未匹配的 `/api/*` 路径**绝不回退 HTML**，而是返回 JSON `404`；未打包 `dist` 时不挂载静态路由，后端纯 API 模式照常可用；模块导入与 `create_app()` 绝不 `mkdir`。

### E. 1B 新增错误码与 HTTP 映射
| HTTP 状态 | 错误码 | 触发场景 |
|---|---|---|
| 400 | `SYSTEM_FONT_NO_FILE` | 系统字体无本地字体文件可供校验 |
| 404 | `FONT_NOT_FOUND` / `SYSTEM_FONT_NOT_FOUND` / `FONT_ASSET_MISSING` / `FONT_FILE_MISSING` | 字体记录、系统缓存、资产记录或项目内字体文件不存在 |
| 409 | `PROJECT_MIGRATION_REQUIRED` | 打开 `0001` 旧版项目库但未确认升级迁移 |
| 409 | `PROJECT_ID_MISMATCH` | 请求 URL `project_id` 与当前打开项目不一致 |
| 409 | `FONT_IN_USE` | 字体仍被项目默认设置或素材引用，拒绝移除并返回引用清单 |
| 409 | `FONT_FILE_HASH_MISMATCH` | 预览时字体文件哈希与库内记录不符（疑似被外部篡改） |
| 400（未显式映射的 `DomainError` 默认 400，`category='database'` 默认 500） | `FILE_TARGET_CONFLICT` | 落盘目标路径意外冲突 |
| 413 | `FONT_FILE_TOO_LARGE` | 上传超过运行时 `max_font_upload_mb`（默认 50MB） |
| 422 | `FONT_FILE_INVALID` | magic 与扩展名不符、fontTools 解析失败、损坏或截断字体 |
| 422 | `FONT_EXTENSION_UNSUPPORTED` | 非 `.ttf/.otf/.woff/.woff2`（如 `.fon` 或伪造扩展名） |
| 422 | `FONT_COLLECTION_IMPORT_UNSUPPORTED` | 上传 `.ttc` 字体合集（系统 `.ttc` 仅允许扫描身份引用） |
| 422 | `FONT_FILENAME_INVALID` | 清洗后文件名为空或非法（原始文件名仅作 basename 记录，绝不拼路径） |
| 422 | `LICENSE_REVIEW_CONFIRMATION_REQUIRED` | 未显式勾选许可自行核对确认即请求上传字体（零落盘、零 DB 记录） |

---

## 阶段 2 API 增量

### 素材库（`/api/v1/projects/{project_id}/assets`）
| 方法 | 路径 | 说明与关键契约 |
|---|---|---|
| GET | `/`（query: `asset_type`, `q`（名称/标签搜索关键词）, `tag`, `offset`, `limit`） | 分页返回 `AssetLibraryPage`（`items, total, offset, limit`），`limit` 默认 50、上限 200；每项含 `asset_id, current_revision, width, height, mime_type, byte_size, sha256, relative_path, reference_count, tags, contains_text` 等 |
| POST | `/import`（multipart：`file`, `tags`, `contains_text`） | 仅光栅图片 PNG/JPEG/WebP，上限默认 50MB；Pillow 解码 + `verify()` 校验；同 SHA-256 返回 `deduplicated=true` 不新增行/文件；落盘 `assets/images/<asset_id>_v1.<ext>` |
| GET | `/{asset_id}` | 查询单个素材详情 `AssetLibraryItem` |
| PATCH | `/{asset_id}` | 更新 `name/tags/contains_text`（`UpdateAssetMetaRequest`） |
| POST | `/{asset_id}/replace`（multipart：`file`, `expected_asset_revision`） | 不可变版本替换：新增 `asset_revision+1` 行与 `<asset_id>_v<N>.<ext>` 文件；若 `expected_asset_revision` 与当前不符返回 `409 REVISION_CONFLICT` |
| GET | `/{asset_id}/versions` | 返回 `AssetVersionListResponse`（`items` 为全部历史版本行，含各自 `relative_path/sha256/width/height`） |
| GET | `/{asset_id}/references` | 返回引用清单（含角色与部件名称标签、`target_asset_revision`、`ref_role`） |
| DELETE | `/{asset_id}` | 移除素材登记；被引用时返回 `409 ASSET_IN_USE` 及引用详情；无引用时只删 DB 记录，不物理删磁盘文件 |
| GET | `/integrity` | 缺失与 SHA-256 不一致检查，返回 `AssetIntegrityReport`（逐项 `issue_type` 如 `missing` / `hash_mismatch`） |
| GET | `/{asset_id}/content?asset_revision=N` | 读取指定版本图片二进制，返回 `ETag: "<sha256>"` 与缓存头；请求头 `If-None-Match` 匹配时返回 **304 Not Modified**；仅允许读已登记相对路径并做根目录沙箱校验 |

### 角色资产（`/api/v1/projects/{project_id}/characters`）
| 方法 | 路径 | 说明与关键契约 |
|---|---|---|
| GET | `/` | 返回 `CharacterPage`（`items` 含 `character_id, family_id, lod_label, name, revision, component_count` 等） |
| POST | `/` | 新建角色（`CreateCharacterRequest`，可指定 `family_id`/`lod_label` 或新建家族），返回 `SaveCharacterResult`；同 `(family_id, lod_label)` 冲突返回 `CHARACTER_VARIANT_EXISTS` |
| GET | `/snapshots/status` | 全部角色快照状态列表 `list[CharacterSnapshotStatusResponse]` |
| POST | `/preview-ir` | 按传入 `CharacterPreviewRequest` 纯函数编译预览 IR，返回 1A `RenderSceneSnapshot`（不写库） |
| GET | `/{character_id}` | 返回 **`CharacterDefinition` 本体**（`id, family_id, lod_label, name, revision, components[]` 等，非包装对象） |
| POST | `/{character_id}/save` | 保存聚合（`SaveCharacterRequest`：`base_revision, command_id, ...`）。过期返回 `409 REVISION_CONFLICT`（`details.current_revision`）；重放相同 `command_id` 幂等返回；成功返回 `{character, revision, committed:true, snapshot_synced, warnings...}`，快照失败仍 200 且 `snapshot_synced=false` + `SNAPSHOT_EXPORT_FAILED` 警告 |
| POST | `/{character_id}/derive-lod` | 从已有角色派生新 LOD（body 含 `name, lod_label, copy_components`），复制结构但生成全新部件 `component_id`、`revision=1` |
| DELETE | `/{character_id}` | 删除角色并同事务清理引用与 `json_snapshots` 行，磁盘 JSON 移入隔离区 |
| GET | `/{character_id}/preview-ir` | 编译该角色已提交版本的预览 IR（`RenderSceneSnapshot`） |
| GET | `/{character_id}/snapshot-status` | 查询单个角色 `json_snapshots` 与磁盘快照状态 |
| POST | `/{character_id}/snapshot-retry` | 从 SQLite 当前已提交 revision 重新导出 JSON，不递增角色 `revision` |

### 阶段 2 新增主要业务错误码
`ASSET_NOT_FOUND`、`ASSET_VERSION_NOT_FOUND`、`ASSET_TYPE_INVALID`、`ASSET_TYPE_NOT_IMAGE`、`IMAGE_EXTENSION_UNSUPPORTED`、`IMAGE_FILE_INVALID`、`IMAGE_DIMENSIONS_TOO_LARGE`、`ASSET_FILE_TOO_LARGE`、`IMAGE_FILENAME_INVALID`、`ASSET_FILE_MISSING`、`ASSET_IN_USE`、`CHARACTER_NOT_FOUND`、`CHARACTER_VARIANT_EXISTS`、`CHARACTER_SCHEMA_NOT_READY`、`SNAPSHOT_EXPORT_FAILED`，以及复用 1A 的 `REVISION_CONFLICT`、`COMMAND_CONFLICT`、`PROJECT_NOT_OPEN`。


## 阶段 3 API 增量

### 场景接口（`api/v1/scenes.py`，前缀 `/api/v1/projects/{project_id}`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/scenes` | 分页列出场景摘要 |
| POST | `/scenes` | 新建场景（`CreateSceneRequest`：`name, description?, width?, height?, background_color?, camera?, nodes?, command_id`；`width/height` 默认取项目尺寸且须正偶数） |
| GET | `/scenes/snapshots/status` | 查询场景与时间轴快照对账/同步汇总状态 |
| POST | `/scenes/preview-ir` | 纯函数预览：对传入场景定义编译场景 IR（`RenderSceneSnapshot`），不写库 |
| GET | `/scenes/{scene_id}` | 获取 `SceneDefinition` 本体（`id, name, width, height, background_color, camera, nodes[], revision...`） |
| POST | `/scenes/{scene_id}/save` | 保存场景聚合（`base_revision, command_id, nodes[], remove_orphan_timeline_events?`）：乐观锁 409 `REVISION_CONFLICT`、幂等重放、写 `asset_references`、导出场景 JSON；若 `remove_orphan_timeline_events=True` 则同事务清理引用被删节点的时间轴事件并将时间轴 `revision` 一并 +1 同步落盘；被引用节点未确认时返回 409 `SCENE_NODE_REFERENCED_BY_TIMELINE` |
| DELETE | `/scenes/{scene_id}` | 删除场景：清理节点、时间轴、引用与 `json_snapshots` 行，磁盘 `.json` 与 `.timeline.json` 移入 `backups/orphan_quarantine/` |
| GET | `/scenes/{scene_id}/preview-ir` | 编译已提交场景（含当前表情映射求值）的预览 IR |
| GET | `/scenes/{scene_id}/snapshot-status` | 查询单个场景 JSON 快照状态 |
| POST | `/scenes/{scene_id}/snapshot-retry` | 从 SQLite 当前 revision 重新导出场景 JSON，不增 `revision` |
| GET | `/scenes/{scene_id}/timeline/snapshot-status` | 查询该场景时间轴 JSON 快照状态 |
| POST | `/scenes/{scene_id}/timeline/snapshot-retry` | 重新导出该场景时间轴 JSON，不增时间轴 `revision` |

### 时间轴、表情映射与动作模板接口（`api/v1/motion.py`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/scenes/{scene_id}/timeline` | 获取场景时间轴（`scene_id, duration_us, events[], revision`；未创建时返回默认空视图 `revision=0`） |
| PUT | `/scenes/{scene_id}/timeline` | 保存时间轴（`SaveSceneTimelineRequest`：`base_revision, command_id, duration_us, events[]`）：Schema/目标/`lip_sync`/`audio_relative`/重叠校验先于写库，硬重叠 `409 TIMELINE_OVERLAP_CONFLICT`，过期 `409 REVISION_CONFLICT`；成功导出 `scenes/<id>.timeline.json` |
| GET | `/characters/{character_id}/expression-map` | 获取角色表情映射视图（`exists, revision, expressions[]`） |
| PUT | `/characters/{character_id}/expression-map` | 保存表情映射（`base_revision, command_id, expressions[]`），独立 `revision` 不改角色 `revision`，同步 `expression_part` 引用 |
| GET | `/action-presets` | 返回 `{ builtin_items: [...], custom_items: [...] }`（内置模板 ≥6 个只读，自定义模板来自 SQLite） |
| POST | `/action-presets` | 新建自定义动作模板（`name, description?, duration_us, events[], command_id`），事件区间必须 ⊆ `[0, duration_us]` |
| GET | `/action-presets/{action_id}` | 获取单个自定义动作模板 |
| PUT | `/action-presets/{action_id}` | 更新自定义模板（`base_revision, command_id, ...`），内置模板只读返回 409 |
| DELETE | `/action-presets/{action_id}` | 删除自定义模板（不影响已铺入时间轴的独立事件实例），内置模板只读返回 409 |

- 上述路径完整前缀均为 `/api/v1/projects/{project_id}`；当前项目会话不匹配时返回 409（保护跨项目串写）。
- 角色删除 `DELETE /characters/{character_id}` 在存在场景角色实例引用时返回 `409 CHARACTER_IN_USE`，`details` 含 `scenes`（场景 ID/名称/实例数列表）与 `scene_count`，前端弹窗展示中文详情。

### 阶段 3 新增主要业务错误码与警告码
- 场景与快照：`SCENE_NOT_FOUND`、`SCENE_SCHEMA_NOT_READY`、`SCENE_NODE_REFERENCED_BY_TIMELINE`、`SCENE_SNAPSHOT_REPAIRED`（警告）、`SCENE_SNAPSHOT_STALE_SKIPPED`（警告）。
- 时间轴：`TIMELINE_NOT_FOUND`、`TIMELINE_EVENT_KIND_UNSUPPORTED`、`TIMELINE_TARGET_NOT_FOUND`、`TIMELINE_TARGET_TYPE_MISMATCH`、`TIMELINE_OVERLAP_CONFLICT`（409 硬冲突）、`TIMELINE_OVERLAP_WARNING`（软重叠警告）、`TIMELINE_ORPHAN_EVENTS_REMOVED`（警告，提示同事务清理事件数）、`TIMELINE_SNAPSHOT_STALE_SKIPPED`（警告）。
- 表情与模板：`EXPRESSION_COMPONENT_NOT_FOUND`、`ACTION_PRESET_NOT_FOUND`、`ACTION_PRESET_EVENT_OUT_OF_RANGE`（422 时长越界）；并复用 1A/2 的 `REVISION_CONFLICT`、`COMMAND_CONFLICT`、`CHARACTER_IN_USE`、`CHARACTER_NOT_FOUND`、`ASSET_IN_USE`、`SNAPSHOT_EXPORT_FAILED`、`IMAGE_FILE_INVALID` 等。

## 阶段 4 API 增量

全部端点均挂载于当前打开项目会话且逐一执行 `_assert_project_id(request, project_id)`：URL 中 `project_id` 与当前会话项目不一致时返回 **409 `PROJECT_ID_MISMATCH`**（见 `test_i_cross_project_and_project_id_mismatch_guards`），防止跨项目串写。

### 文字排版、真实字体样张与预检（`api/v1/text.py`，前缀 `/api/v1/projects/{project_id}`）

| 方法 | 路径 | 请求体与响应/行为 |
|---|---|---|
| POST | `/text-layout/batch` | body `TextLayoutBatchRequest { items: TextEntity[] }`（上限 1000）。返回 `TextNodeLayoutBatchResponse { items: TextNodeLayoutItem[], elapsed_ms }`，每项含 `id, ok, font_status('resolved'/'missing'/'version_mismatch'), layout, warnings, error_code, message`。字体缺失时该项 `ok=false, font_status='missing', layout=None, error_code='TEXT_FONT_MISSING'`，**同批其他正常项仍完整排版，绝不拿默认字体替代**；`expected_sha256` 不符时 `font_status='version_mismatch'` 并按当前真实文件计算（附 `FONT_VERSION_MISMATCH` 警告） |
| POST | `/text-render/preview-png` | body `TextRenderPreviewRequest { entity: TextEntity, scale: float=1.0 (0.25..4.0) }`。返回 `image/png`（RGBA），响应头带 `X-Font-Status` 与 `X-Text-Layout-Lines`；含描边/阴影自动外扩边距不裁切，`style.italic=True` 时按 0.26 系数合成右倾斜切并外扩防裁切；同输入两次返回字节完全一致。字体缺失或无法 FreeType 光栅化返回 **409 `TEXT_FONT_MISSING`** |
| POST | `/scenes/{scene_id}/text-preflight` | body `TextPreflightRequest { scene?, timeline_events?, subtitle_cues?, audio_anchor_starts_us?, time_us=0 }`（草稿字段省略时取已保存版本；传入草稿只读不写库、不改任何 revision）。返回 `TextPreflightReport`：`ready` 仅受 `missing_fonts`、`overflow_items`（仅 `warn` 溢出）、`unsupported_char_items`、`unsupported_feature_items`、`unresolved_audio_anchor_cues` 阻断影响；`ellipsis_truncated_items` 与 `version_mismatch_fonts` 为非阻断列表。`checked_text_node_count`/`checked_subtitle_cue_count` 给出实际检查计数；溢出始终检查完整终态文本 |

### 字幕轨、shift 与 SRT（`api/v1/subtitles.py`，前缀 `/api/v1/projects/{project_id}/scenes/{scene_id}`）

| 方法 | 路径 | 请求体与响应/行为 |
|---|---|---|
| GET | `/subtitles` | 返回 `SubtitleTrackView`；从未保存过时返回 `exists=false, revision=0, cues=[]` |
| PUT | `/subtitles` | body `SaveSubtitleTrackRequest { base_revision, command_id, cues[], audio_anchor_starts_us? }`。`audio_anchor_starts_us` 仅用于保存时跨域重叠精确检查，**不写入事实表**。乐观锁不符 409 `REVISION_CONFLICT`（`details.current_revision`），`command_id` 重放幂等（`idempotent_replay=true`）/不同请求同 ID 409 `COMMAND_CONFLICT`。硬重叠 409 `SUBTITLE_OVERLAP_CONFLICT`（附冲突 cue ID，DB/快照零写）；软重叠成功并返回警告码 **`SUBTITLE_OVERLAP_WARNING`**（时间轴事件软重叠则为 `TIMELINE_OVERLAP_WARNING`）。非字幕/不存在目标 422 `SUBTITLE_TARGET_NOT_SUBTITLE`。成功字幕 `revision` +1（不改场景/时间轴 revision）并导出 `.subtitles.json`；写盘失败仍 200 `snapshot_synced=false` |
| GET | `/subtitles/snapshot-status` | 返回 `SubtitleTrackSnapshotStatusResponse`（DB revision 与磁盘/账本快照同步状态） |
| POST | `/subtitles/snapshot-retry` | 从 SQLite 当前字幕轨 revision 重新导出 `.subtitles.json`，字幕 `revision` 不变 |
| POST | `/subtitles/shift` | body `SubtitleShiftRequest { base_revision, timeline_base_revision?, text_node_id?, delta_us, sync_timeline_events=true, command_id }`。单事务平移指定字幕（`absolute` 改 `start_us`、`audio_relative` 改 `offset_us`）及受影响字幕节点上的 `motion`/`text` 事件起点。起点 `<0` 返回 422 整体回滚；受影响事件为 `frame` span 返回 **422 `SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED`** 整体回滚；`base_revision` 过期 409 零写。返回 `SubtitleShiftResult`（移动 cue 数、移动事件数、字幕与时间轴最新 revision），成功两份 JSON 同步 |
| POST | `/subtitles/parse-srt` | body 含 `srt_text`（`SrtParseRequest`）。纯解析返回 `SrtParseResponse`（毫秒 ×1000 精确转整数微秒），支持 UTF-8 BOM/CRLF/多行；格式错、`end<=start` 或非法时间数字返回 **422 `SRT_INVALID`**（详情含行号线索）。**接口绝不写库**，前后字幕 revision 不变 |
| POST | `/subtitles/export-srt` | body `SrtExportRequest { audio_anchor_starts_us? }`（可空）。按**已保存**字幕轨导出 `text/plain`（UTF-8、CRLF、序号 1..N），仅导出 `enabled=true` 句；含未解析 `audio_relative` 句返回 **409 `AUDIO_ANCHOR_UNRESOLVED`**（提供正确映射后可导出）；非整毫秒微秒按纯整数半向上规则换算到毫秒 |

### 场景接口在阶段 4 的增量（`api/v1/scenes.py`）
- `SceneNode` 支持 `node_kind='text'` 与 `text`；`POST /scenes/{scene_id}/save` 采用差量节点保存，删除被字幕引用的文字节点未确认时返回 **409 `SCENE_NODE_REFERENCED_BY_SUBTITLE`**；传 `remove_orphan_subtitle_cues=True` 后单事务清理孤儿 cue 并令字幕轨 `revision` +1（`SaveSceneResult.removed_subtitle_cue_count` 返回清理数）。`POST /scenes/{scene_id}/save` 与 `GET /scenes/{scene_id}/preview-ir` 对文字节点返回 `RenderNode.kind='text'`、`text` payload 非空、`asset_ref=None`；`POST /scenes/preview-ir` 与时间轴预览请求支持透传 `subtitle_cues` 与 `audio_anchor_starts_us`。
- 字体相关既有接口行为增强：移除被文字引用的导入字体底层资产返回 `409 ASSET_IN_USE`（引用标签含 `scene_text` 中文场景/节点说明）、移除项目字体登记（导入或系统）返回 `409 FONT_IN_USE`；`GET /fonts/missing-check` 的 `used_by` 包含文字节点引用项。

### 阶段 4 新增主要错误码与警告码
- 文字：`TEXT_FONT_MISSING`（409，缺字绝不替换）、`TEXT_FONT_FILE_NOT_FOUND`（409）；排版结果内 `font_status='version_mismatch'` 非致命（`error_code` 为空或按字段记录，warnings 附 `FONT_VERSION_MISMATCH`）。
- 字幕：`SUBTITLE_OVERLAP_CONFLICT`（409 硬重叠）、`SUBTITLE_TARGET_NOT_SUBTITLE`（422）、`SCENE_NODE_REFERENCED_BY_SUBTITLE`（409 节点被字幕引用）、`SUBTITLE_TRACK_NOT_FOUND`（404）、`AUDIO_ANCHOR_UNRESOLVED`（409，缺锚点映射导出/负起点等）、`SRT_INVALID`（422）。
- shift：`SUBTITLE_SHIFT_FRAME_EVENT_UNSUPPORTED`（422，frame span 事件不支持平移整体回滚）、`SUBTITLE_SHIFT_SPAN_MODE_UNSUPPORTED`（422）；时间/位置非法沿用 422 校验错误。
- 警告码：字幕软重叠 **`SUBTITLE_OVERLAP_WARNING`**；时间轴软重叠 `TIMELINE_OVERLAP_WARNING`；字体哈希差异 `FONT_VERSION_MISMATCH`（非阻断）；请求字重与静态字面不符 `FONT_FACE_STYLE_DIFFERS`（非阻断）；省略截断仅为报告列表 `ellipsis_truncated_items` 不报错码。

## 阶段 5 API 增量

项目前缀 `/api/v1/projects/{project_id}`；音轨/字幕/时间轴均要求项目处于打开状态并受 `base_revision` 乐观锁保护。

### 音频导入、元数据与内容流（`api/v1/audio.py` 与 `assets.py`）
- `POST .../assets/import-audio`（multipart `file`）：仅接受 `.wav` / `.mp3` 扩展名且与真实文件格式一致；返回 200 `AssetImportResult`（`asset.asset_type='audio'`，WAV `mime_type='audio/wav'`、MP3 `audio/mpeg`），物理文件写入 `assets/audio/`。音频导入大小上限受 `ASSET_FILE_TOO_LARGE` 保护。
- `GET .../assets/{asset_id}/audio-meta?asset_revision=N&waveform_buckets=128`：返回 `AudioMetaView`（`format='wav'|'mp3'`、`duration_us`、`duration_num/duration_den` 精确分数、`sample_rate`、`channels`、`total_samples`、`waveform_peaks`（WAV 128 桶，MP3 为 `null`）、`waveform_source='backend_pcm'|'browser_decode'`）。缺省 `asset_revision` 取当前版本；`waveform_buckets` 超范围返回 422 `AUDIO_META_BUCKETS_INVALID`。进程内元数据 LRU 缓存不跳过 `sha256` 完整性检测。
- `GET .../assets/{asset_id}/content?asset_revision=N`：对音频返回 `audio/wav` / `audio/mpeg`，支持 `ETag`（sha256）+ `If-None-Match` 命中 **304**、`Range: bytes=a-b` 返回 **206**（`Content-Range`、`Content-Length` 精确字节）、越界 Range **416**；缺省版本取当前不可变版本。所有路径经 `resolve_within_root` 沙箱解析。
- `POST .../assets/{asset_id}/replace`：支持音频新版本替换（生成新 `asset_revision` 与新 `sha256`/`duration_us`），已有音频片段仍钉住原版本。`PATCH .../assets/{asset_id}` 改名/标签不影响二进制与 `asset_revisions`。`DELETE .../assets/{asset_id}` 被音频片段引用时返回 409 引用保护，解除片段引用后可移除。

### 音频轨（前缀 `.../scenes/{scene_id}`，`api/v1/audio.py`）
- `GET /audio-track` → `AudioTrackView`（未建时 `exists=false, revision=0, clips=[]`；`clips` 含服务端精确计算的 `duration_us`；`duration_hint_us = max(start_us+duration_us)`，空轨为 0；所有 `*_us`/`sample_*` 字段为 JSON 整数）。
- `PUT /audio-track`：body `SaveAudioTrackRequest{base_revision, command_id, clips: AudioClipInput[], on_remove_anchor?: 'reject'|'unanchor_to_absolute'}` → `SaveAudioTrackResult`。服务端按 `source_offset_sample`、`sample_count`、`sample_rate` 半向上重算 `duration_us`（忽略伪造时长）；同 `track_lane` 半开重叠返回 **409 `AUDIO_CLIP_OVERLAP_CONFLICT`**，跨 lane 允许，`track_lane` 超出 0..15 或源采样越界（`source_offset_sample + sample_count > total_samples`）返回 **422 `AUDIO_CLIP_RANGE_INVALID`**；`base_revision` 过期返回 409 `REVISION_CONFLICT`（details 带当前 revision）；相同 `command_id` 同请求幂等返回首次结果；保存不改动场景 `revision` 与时间轴 `revision`。
- 移除引用处理：`on_remove_anchor='reject'`（默认）遇到被字幕/时间轴 `audio_relative` 引用的片段返回 **409 `AUDIO_CLIP_IN_USE`**（details 含 `subtitle_cue_ids`、`timeline_event_ids`），零写入；`'unanchor_to_absolute'` 在同一事务内把引用改写为绝对时间后再删除。
- `GET /audio-track/snapshot-status` → `AudioTrackSnapshotStatusResponse`（`status='synced'|...`、`db_revision`、`snapshot_revision`、`content_sha256`、`last_error`）；`POST /audio-track/snapshot-retry` 重试导出快照。快照文件 `scenes/<scene_id>.audio.json`（`object_type='scene_audio'`）。

### 字幕与时间轴的 `audio_relative` 服务端自动解析
- `PUT .../subtitles`（`SubtitleTrackTab` 传 `audio_anchor_starts_us`）与服务端 DB 片段起点合并：不传请求级映射时，服务端用当前场景 `scene_audio_clips` 真实 `start_us` 解析 `audio_relative` cue；`evaluate` / `preview-ir` / 预检同样自动合并，关闭重开后仍生效。硬重叠按解析后绝对区间判定。
- `PUT .../timeline`：开放 `event_kind='lip_sync'`（须 `channel='lip_sync'` 且目标 `character_instance`）与 `anchor_mode='audio_relative'`。锚点解析公式 `resolved_start = clipStart + offset_us`，`span.start_us` 不叠加。引用不存在片段/未提供映射/起点 `<0` 返回 **409 `AUDIO_ANCHOR_UNRESOLVED`** 且零写入；`lip_sync` 目标非角色实例返回 **422 `TIMELINE_TARGET_TYPE_MISMATCH`**，目标不存在 **422 `TIMELINE_TARGET_NOT_FOUND`**。

### TTS 与强制对齐接口预留（`api/v1/audio_adapters.py`，前缀 `/api/v1`）
- `GET /audio-adapters` → 200 `AudioAdaptersStatusResponse`（2 个适配器均 `enabled=false`、`device='cpu'`、`status_message` 含「模型功能尚未配置」）。
- `POST /audio-adapters/tts`、`POST /audio-adapters/alignment`：合法 Schema 请求返回 **503 `MODEL_FEATURE_NOT_CONFIGURED`**（消息含「模型功能尚未配置」）；空文本、非法采样率、非法区间等 Schema 非法请求返回 **422**。适配器永不启动子进程、不联网、不落音频文件。

### 阶段 5 新增主要错误码汇总
- 导入/格式：`AUDIO_EXTENSION_UNSUPPORTED`（422/4xx，非 wav/mp3 扩展名）、`AUDIO_FORMAT_MISMATCH`（扩展名与真实格式不符，如 PNG 改名 `.wav`）、`AUDIO_FORMAT_UNSUPPORTED`（非 PCM 压缩 WAV 等）、`AUDIO_FILE_CORRUPT`（截断 RIFF/空文件/坏帧 MP3）、`AUDIO_FILENAME_INVALID`、超大文件 `ASSET_FILE_TOO_LARGE`；图片导入端点传音频仍返回原 `IMAGE_EXTENSION_UNSUPPORTED`。
- 元数据/片段/轨：`AUDIO_META_BUCKETS_INVALID`（422）、`AUDIO_CLIP_RANGE_INVALID`（422）、`AUDIO_CLIP_OVERLAP_CONFLICT`（409）、`AUDIO_TRACK_NOT_FOUND`（404）、`AUDIO_TRACK_SCHEMA_NOT_READY`（409/503）、`AUDIO_CLIP_IN_USE`（409）、`REVISION_CONFLICT`（409，复用）。
- 锚点与模型：`AUDIO_ANCHOR_UNRESOLVED`（409，时间轴与字幕共用）、`MODEL_FEATURE_NOT_CONFIGURED`（503）。
## 阶段 6 API 增量（通用模型适配器、剧本 DSL 编译与 AI 时间轴提案/生成记录）

> 安全与网络声明：阶段 6 全部接口**不发起任何外部 HTTP/网络请求、不启动外部模型子进程、不下载模型权重**。Mock 输出强制 `mock=true`；外部禁用桩即使配置 `enabled=true` 也一律返回 503 `MODEL_FEATURE_NOT_CONFIGURED`。所有响应与错误详情绝不包含 API Key 明文；含密钥的 `ModelAdapterProfilePutRequest.api_key` 在 Schema 中标记 `writeOnly=True`。

### 模型适配器与生成接口（`api/v1/model_adapters.py`，机器级，不要求打开项目，前缀 `/api/v1`）

| 方法 | 路径 | 请求体与响应/行为 |
|---|---|---|
| GET | `/model-adapters/overview` | 返回 `ModelProfileListResponse`：`profiles`（`ModelAdapterProfilePublic[]`，含 `enabled` 默认 `false`、`has_api_key`、`api_key_source`、`api_key_masked`、`device_resolved`、`device_fallback`、`device_note`）、`plugins`（插件目录，`runtime_kind` 为 `mock` 或 `disabled_stub`）、`hardware_summary`（CPU 逻辑核、内存 MB、GPU 名称/显存/虚拟适配器标记、NVIDIA 存在性）、`audio_adapters_note`（TTS/对齐未接入说明）。未打开项目也可调用 |
| PUT | `/model-adapters/profiles/{profile_key}` | body `ModelAdapterProfilePutRequest`（非密钥字段 + `api_key`（`null` 保留/非空设置/空串清除）、`clear_api_key`）；未知 profile 或 capability 与插件不匹配 422/404；`base_url` 含 `user:pass@` userinfo 或 query 含 `key=`/`api_key=` 参数 422 拒绝；DPAPI 加密写 `secrets/model_api_keys.json`，返回脱敏 `ModelAdapterProfilePublic`。非 Windows 提交非空密钥抛 422 `MODEL_SECRET_STORE_UNSUPPORTED` |
| POST | `/model-adapters/profiles/{profile_key}/test` | 纯本地配置自检，返回 `ModelConnectionTestResult`（`ok`、`mock`、`checked_locally=true`、`network_contacted=false`（恒 false）、`message`、`warnings`）；仅检查密钥/环境变量是否存在与设备预算，绝不发起网络连接 |
| POST | `/model-adapters/text-generate` | body `TextGenerationRequest { profile_key, prompt, seed?, max_output_chars }` → `TextGenerationResponse`（`text`、`mock`、`device_used='cpu'`、`prompt_sha256`、`output_sha256`、`elapsed_ms`、`notice` 等）。Mock profile 未启用 503 `MODEL_NOT_ENABLED`；`disabled_stub` 无论 `enabled` 均 503 `MODEL_FEATURE_NOT_CONFIGURED` |
| POST | `/model-adapters/image-generate` | body `ImageGenerationRequest { profile_key, prompt, width=256, height=256, seed? }`（宽高须 64 倍数且 ≤1024）→ `ImageGenerationResponse`（`image_data_uri='data:image/png;base64,...'`、`image_sha256`、`persisted=false`、`mock=true`、`device_used='cpu'` 等）。Pillow 纯内存绘制，**不落盘、不入素材库/资产表**；未启用/外部桩错误码同上 |

### 场景 DSL 编译预览与 AI 提案/生成记录（`api/v1/ai_timeline.py`，前缀 `/api/v1/projects/{project_id}/scenes/{scene_id}`）

> 与项目内其他路由一致，逐一执行 `_assert_project_id(request, project_id)` 校验当前打开会话项目（不匹配 409 `PROJECT_ID_MISMATCH`）。

| 方法 | 路径 | 请求体与响应/行为 |
|---|---|---|
| POST | `/dsl/compile` | body `CompileDslRequest { dsl_text?: str, document?: AnimationDslDocument, merge_with_existing=true, semantic_check=true }`（`dsl_text` 与 `document` 二选一）。返回 `DslPreviewResponse { compile: DslCompileResult, hard_conflicts: [...], can_merge_cleanly, base_timeline_revision, current_event_count, preview_event_count }`。`semantic_check=true` 遇语义错误抛对应 4xx `DomainError`（如 422 `TIME_PRECISION_OVERFLOW`、409/422 目标或重叠码）；`semantic_check=false` 把冲突放进 `hard_conflicts` 并置 `can_merge_cleanly=false`。**纯只读预览：不写任何表、不推进 revision、不写快照或 `operation_journal`** |
| POST | `/ai-timeline/propose` | body `AiTimelineProposalRequest { prompt, profile_key="text.mock_dsl", seed?, base_timeline_revision（必填）, anchor_audio_clip_instance_id?, merge_with_existing=true }`。先检查 `base_timeline_revision` 与当前 `scene_timelines` 一致（不符 409 `REVISION_CONFLICT`）；未启用 profile 503 `MODEL_NOT_ENABLED`；外部禁用桩 503 `MODEL_FEATURE_NOT_CONFIGURED`；经注册表 `create` 调用 `MockTextModelAdapter.generate` 产出 DSL 并编译、合并已保存事件预检，返回 `AiTimelineProposalResponse`（`proposal_sha256`、`dsl_text`、`document`、`compile`、`proposed_events`、`base_timeline_revision`、`existing_event_count`、`projected_event_count`、`can_apply`、`conflicts`、`warnings`、`adapter`（`ModelGenerationMeta`）、`notice='Mock 模拟，未调用真实模型；仅生成候选提案，未修改任何项目数据'`）。无法解析指令返回 422 `AI_DSL_UNPARSEABLE`（附 `suggestion` 示例，不编造事件）。**纯内存预检，零写库** |
| GET | `/ai-generations` | 查询参数 `limit=50`（1～200）、`offset=0`；返回 `AiGenerationRecordListResponse { records: AiGenerationRecord[], total }`（只返回当前 `scene_id` 的记录） |
| POST | `/ai-generations/{record_id}/verify` | 返回 `AiGenerationVerifyResult { record_id, proposal_hash_valid, events_present_in_saved_timeline, current_timeline_revision, record_timeline_revision, detail }`；记录不存在返回 404 `AI_GENERATION_NOT_FOUND` |

### 保存时间轴接口扩展（`PUT /api/v1/projects/{project_id}/scenes/{scene_id}/timeline`）

- `SaveSceneTimelineRequest` 新增可选字段 `ai_origin: AiGenerationOrigin | null = null`（默认 `null`；不传或传 `null` 时保存行为、事件校验与 `operation_journal` 写入与阶段 5 完全一致）。
- `ai_origin` 非空时：除原有乐观锁/幂等/语义校验外，事务内额外执行 prompt/proposal SHA-256 核对、`compile_animation_dsl` 重编译与 `candidate_event_ids` 子集对账（失败 422 `AI_PROPOSAL_INTEGRITY_MISMATCH` 或 422 `AI_PROPOSAL_EVENT_MISMATCH`，整事务回滚），并在同一事务内写入一行 `operation_type='ai_generation_record'` 到 `operation_journal`。
- `SaveSceneTimelineResult` 新增可选字段 `ai_generation_record: AiGenerationRecord | null = null`；幂等回放重放时返回原记录且不重复插行。

### 阶段 6 新增错误码与 HTTP 映射（`main.py` `_ERROR_STATUS_MAP` 只新增键，既有键值零改动）

| 错误码 | HTTP | 触发场景 |
|---|---|---|
| `MODEL_NOT_ENABLED` | **503** | 调用 `enabled=false` 的 Mock 文本/图像适配器（直接函数调用 1A `ensure_adapter_enabled` 仍保持原默认行为） |
| `MODEL_FEATURE_NOT_CONFIGURED` | **503**（沿用阶段 5 键） | 外部模型禁用桩（或阶段 5 TTS/对齐禁用适配器）被调用 |
| `MODEL_DEVICE_UNAVAILABLE` | **422** | `device='cuda'` 或显存预算不足且 `allow_cpu_fallback=false` |
| `MODEL_SECRET_STORE_UNSUPPORTED` | **422** | 不支持本地 DPAPI 密钥落盘的平台上提交非空 `api_key` |
| `MODEL_SECRET_DECRYPT_FAILED` | **500** | DPAPI 密文解密失败（详情脱敏） |
| `TIME_PRECISION_OVERFLOW` | **422** | DSL 秒值非整微秒且未给显式 `rounding`（或 `offset` 非整微秒） |
| `DSL_DOCUMENT_INVALID` | **422** | `dsl_text` JSON 解析失败、非对象或不符合 `AnimationDslDocument` Schema（`details` 定位信息截断 500 字符） |
| `DSL_TARGET_AMBIGUOUS` | **422** | `target` 名称匹配到多个同名场景节点 |
| `DSL_DUPLICATE_EVENT_ID` | **422** | DSL 内显式指定了重复的 `id` |
| `DSL_FIELD_CONFLICT` | **422** | 同时给出 `start` 与非空 `start_frame`、`offset` 与 `offset_us`、`audio_relative` 缺 clip id、motion 多通道未显式 `channel` 等字段冲突 |
| `AI_DSL_UNPARSEABLE` | **422** | Mock 指令解析未命中任何支持的动作模式（0 个 item，附 `suggestion`） |
| `AI_PROPOSAL_INTEGRITY_MISMATCH` | **422** | 保存时 `prompt_sha256` 或 `proposal_sha256` 与实际文本/规范化 DSL 不符 |
| `AI_PROPOSAL_EVENT_MISMATCH` | **422** | 保存时 `candidate_event_ids` 不在重编译事件与 `req.events` 交集中（防手工事件伪装 AI 结果） |
| `AI_GENERATION_NOT_FOUND` | **404** | `verify` 请求的目标 `record_id` 不存在 |

复用的既有错误码保持原 HTTP 值：`REVISION_CONFLICT`(409)、`COMMAND_CONFLICT`(409)、`TIMELINE_OVERLAP_CONFLICT`(409)、`TIMELINE_TARGET_NOT_FOUND`/`TIMELINE_TARGET_TYPE_MISMATCH`/`AUDIO_ANCHOR_UNRESOLVED` 等原映射不动。

### 阶段 5 TTS / 强制对齐接口回归说明
`GET /api/v1/audio-adapters`、`POST /api/v1/audio-adapters/tts`、`POST /api/v1/audio-adapters/alignment` 代码零改动，仍默认 `enabled=false`，调用禁用执行器返回 503 `MODEL_FEATURE_NOT_CONFIGURED`；模型配置面板只读调用 `GET /api/v1/audio-adapters` 展示状态。

## 阶段 7 API 增量（视频制作：FFmpeg 自检、分镜、预检、导出、取消与核验）

全部 12 个路由定义在 `backend/app/api/v1/video_export.py`（前缀 `/api/v1`），模型定义在 `backend/app/schemas/video_export.py`。所有项目路由先校验当前打开项目的 `project_id` 与路径参数一致（不一致或项目未打开由既有会话检查拒绝）。业务 Schema 字段非法（如 `width` 为奇数、相对路径 `output_dir`、`filename` 含 `../` 路径穿越、`width>3840`/`height>2160`）在 Pydantic/Schema 层直接返回 **422**（FastAPI 校验错误格式）；通过 Schema 但预检业务不通过时，`preflight` 返回 **HTTP 200** `can_export=false`，`start` 返回 **422 `EXPORT_PREFLIGHT_FAILED`**。

### 12 个路由清单

| 方法 | 路径 | 请求体 / 参数 | 响应 `response_model` | 关键语义 |
|---|---|---|---|---|
| `GET` | `/api/v1/system/ffmpeg-config` | 无 | `FfmpegMachineConfig` | 读取 `app.db` KV `machine_ffmpeg_config` 中保存的机器级 FFmpeg 路径配置 |
| `PUT` | `/api/v1/system/ffmpeg-config` | `FfmpegMachineConfig` | `FfmpegMachineConfig` | 保存机器级 FFmpeg 路径（仅存 `app.db` KV，不触碰项目库，校验路径形态） |
| `GET` | `/api/v1/system/ffmpeg-candidates` | Query `dir`（可选，≤900 字符） | `FfmpegCandidatesResponse` | 列候选路径（`app_settings`、`env:DVDS_FFMPEG_PATH`、`PATH`、`user_directory` 四来源）；**只查不存、不执行自检** |
| `POST` | `/api/v1/system/ffmpeg-probe` | `FfmpegProbeRequest \| null`（`ffmpeg_path` 可选、`video_encoder_mode` 可选） | `FfmpegCapabilityReport` | 真实运行 `ffmpeg -version` / `-encoders` / `-decoders` 与 4 编码器 1 帧试编码自检（`use_cache=False`），返回 `probes` 与 `selection`（`EncoderSelectionDecision`） |
| `GET` | `/api/v1/projects/{project_id}/storyboard` | Path `project_id` | `StoryboardView` | 返回已保存分镜（`revision`、`shots` 数组及钉住的 `scene_timeline_revision`、更新时间） |
| `POST` | `/api/v1/projects/{project_id}/storyboard/save` | `SaveStoryboardRequest`（`base_revision`、`shots[]`、`command_id` 等） | `SaveStoryboardResult` | 保存分镜草稿：`committed`、`idempotent_replay`、`revision`、`storyboard`、`warnings`；服务端钉住当前场景时间轴 revision；乐观锁冲突 409 |
| `POST` | `/api/v1/projects/{project_id}/export/preflight` | `ExportOptions` | `ExportPreflightReport` | **只读零写库**预检。业务不通过仍返回 **200** `can_export=false` + `issues`；通过返回 `can_export=true`、`total_frames`、`total_duration_us`、`suggested_output_dir` 与编码器决策摘要 |
| `POST` | `/api/v1/projects/{project_id}/exports` | `ExportOptions` | `ExportJobView` | 创建并后台启动导出任务（内部再次跑预检，预检不通过抛 **422 `EXPORT_PREFLIGHT_FAILED`**；已有 `pending/running` 任务抛 **409 `EXPORT_JOB_RUNNING`**） |
| `GET` | `/api/v1/projects/{project_id}/exports` | Query `limit`、`offset` | `ExportJobListResponse` | 分页查询 `export_jobs` 账本（`items` + `total`），按 `created_at DESC, export_id DESC` 排序 |
| `GET` | `/api/v1/projects/{project_id}/exports/{export_id}` | Path `export_id` | `ExportJobView` | 单任务状态/进度（`encoded_frames`/`total_frames`）、编码器与 `used_fallback`、时长、sha256、`attempts` 等；不存在 404 |
| `POST` | `/api/v1/projects/{project_id}/exports/{export_id}/cancel` | Path `export_id` | `ExportJobView` | 请求取消任务；终态任务取消返回 **409 `EXPORT_NOT_RUNNING`**（已终态/重复取消按实现码处理） |
| `POST` | `/api/v1/projects/{project_id}/exports/{export_id}/verify` | Path `export_id` | `ExportVerifyResult` | 对账本记录的文件重算 sha256、MP4 box 解析与全片解码自检；**文件被删或被篡改也返回 HTTP 200**，在响应字段 `sha256_matches` / `decode_self_check_passed`（界面展示 `decode_ok`）中如实标 `false` |

`ExportOptions` 字段：`output_dir`（必填绝对路径，禁止项目源目录内与盘符根）、`filename`（可不带 `.mp4`，服务端规范化补全）、`width`/`height`（正偶数且 ≤3840/≤2160，或 null 用项目尺寸）、`crf`（0..51）、`include_audio`（默认 true）、`burn_subtitles`（默认 true）、`overwrite_existing`（默认 false）、`video_encoder_mode`（`'auto'|'cpu'|'hardware'|null`，null 跟随全局 `hardware_settings`）。**没有 `fps` 字段**：帧率取项目 `settings.fps_num/fps_den`。

### 阶段 7 错误码映射（`main.py` `_VIDEO_EXPORT_ERROR_STATUS` 实际表）

| 错误码 `code` | HTTP | 触发条件 / 说明 |
|---|---|---|
| `STORYBOARD_REVISION_CONFLICT` | **409** | 分镜保存 `base_revision` 与当前 `video_storyboards.revision` 不一致（乐观锁，非预期业务 4xx 只弹 UI 提示不触发 console.error） |
| `EXPORT_JOB_RUNNING` | **409** | ①有 `pending/running` 导出任务时再次 `POST .../exports`（并发导出保护）；②有活动导出任务时 `POST /api/v1/projects/close` 关闭项目（项目生命周期保护，前端弹 Modal 提示去「视频制作 → 导出任务与历史」取消） |
| `EXPORT_NOT_RUNNING` | **409** | 对非运行中（已终态）任务执行取消 |
| `STORYBOARD_SHOT_INVALID` | **422** | 镜头场景不存在、区间为空或 `trim_start_us + duration_us` 超出场景可用时长（`max(时间轴时长, 未静音音频结束)`） |
| `STORYBOARD_FADE_INVALID` | **422** | 淡入/淡出时长为负或淡入+淡出超过镜头时长 |
| `FFMPEG_PATH_INVALID` | **422** | 指定的 FFmpeg 路径为空、非 `.exe` 或文件不存在 |
| `FFMPEG_UNAVAILABLE` | **422** | FFmpeg 无法执行/自检失败，或所选编码器（含强制硬件模式指定项）自检不可用 |
| `FFMPEG_AAC_MISSING` | **422** | `include_audio=true` 但 FFmpeg `-encoders` 列表缺 `aac`（可关闭音频绕过或换完整 FFmpeg） |
| `EXPORT_MP3_DECODER_MISSING` | **422** | 引用了 MP3 音频素材但 FFmpeg `-decoders` 未检测到 MP3 解码器 |
| `EXPORT_PREFLIGHT_FAILED` | **422** | `POST .../exports` 正式创建任务时预检不通过，响应详情附带 `issues` 列表（预检接口本身同类业务问题返回 200 `can_export=false`） |
| `EXPORT_OUTPUT_EXISTS` | **422** | 目标同名文件已存在且 `overwrite_existing=false`（预检 issues 亦给此 code） |
| `EXPORT_DIR_FORBIDDEN` | **422** | 输出目录位于项目源目录内或为盘符根目录（预检 issues 亦给此 code） |
| `EXPORT_FILENAME_INVALID` | **422** | 文件名为空或包含非法字符/路径分隔符（Schema 层亦拦截 `../`） |
| `EXPORT_DIMENSIONS_INVALID` | **422** | 宽高非正偶数或超过 3840×2160（Schema 层对奇数宽高直接抛 ValidationError 422） |
| `EXPORT_FONT_MISSING` | **422** | 分镜文字或需烧录字幕引用了项目未导入/缺失的字体（禁止静默替换系统字体） |
| `EXPORT_ANCHOR_UNRESOLVED` | **422** | 分镜引用的音频相对锚点等时间轴锚点无法解析 |
| `EXPORT_ASSET_FILE_MISSING` | **422** | 分镜所需图片/音频/字体二进制文件在项目资源目录中缺失 |
| `DB_VERSION_UNSUPPORTED` | **422** | 项目 DB 版本不受支持（预检 issues 亦可能给出磁盘空间不足 `EXPORT_DISK_SPACE_INSUFFICIENT` / 偏低 `EXPORT_DISK_SPACE_LOW`、目录不可写 `EXPORT_DIR_NOT_WRITABLE` 等业务码） |
| `EXPORT_JOB_NOT_FOUND` | **404** | 请求或取消/核验不存在的 `export_id` |
| `EXPORT_IMAGE_DECODE_FAILED` | **422** | 导出帧光栅化时图片素材解码失败 |
| `EXPORT_ENCODE_FAILED` | **500** | 编码与回退后仍失败、FFmpeg 异常退出或导出执行器未分类内部错误（任务账本同步记 `failed` 与 `error_message`） |

说明：预检 `issues` 中的业务检查码（如 `EXPORT_DIR_FORBIDDEN`、`EXPORT_OUTPUT_EXISTS`、`EXPORT_FONT_MISSING`、`FFMPEG_UNAVAILABLE` 等）在 `POST /export/preflight` 中以 HTTP 200 返回；调用方若要直接创建任务需看 `can_export` 或处理 `POST /exports` 返回的 422 `EXPORT_PREFLIGHT_FAILED`。
