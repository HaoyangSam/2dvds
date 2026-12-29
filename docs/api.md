# API 与错误契约

## 1A-1 当前状态

1A-1 **不启动 FastAPI 服务、不实现任何业务路由**。当前已固化的接口层 Schema 为：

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

## 后续业务 API 规划（未实现）

- 1A-2：`GET /api/v1/health`，项目新建/列表/打开/读取/保存（带 `base_revision` 乐观锁与 `command_id` 幂等键）/正常关闭。乐观锁失败返回明确 revision 冲突错误，快照导出失败在 `warnings` 中返回 `SNAPSHOT_EXPORT_FAILED` 但 `committed=true`。
- 1A-3：在线备份/恢复、另存为、自动保存草稿与恢复分档（`/diff`、合并预览载入）、会话心跳与接管。
