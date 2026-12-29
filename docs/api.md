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

