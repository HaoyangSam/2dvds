# 2dvds — 二维动画生产软件

仓库根目录：`C:\Users\admin\Documents\2dvds`。Windows 本地运行，技术栈按批准《路线设计》固定：React + TypeScript + Vite + Ant Design + Konva + SVG + GSAP（前端），FastAPI + Pydantic v2 + SQLite（后端）。

## 当前进度

- **阶段 1A-1（纯底层内核与 Schema）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-1.md`。
- **阶段 1A-2（基础持久化与最小 API）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-2.md`。
- **阶段 1A-3（可靠性机制）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-3.md`。
- **阶段 1A-4（前端基础接入与 1A 统一验收）：已完成并通过全部测试与浏览器实测**，详见 `docs/stage-reports/1A-4.md`。
- **阶段 1A 全部完成**；后续 1B（字体扫描/导入预览、角色基础编辑与正式桌面工作区）需用户确认后开工。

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
