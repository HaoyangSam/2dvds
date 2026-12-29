# 2dvds — 二维动画生产软件

仓库根目录：`C:\Users\admin\Documents\2dvds`。Windows 本地运行，技术栈按批准《路线设计》固定：React + TypeScript + Vite + Ant Design + Konva + SVG + GSAP（前端），FastAPI + Pydantic v2 + SQLite（后端）。

## 当前进度

- **阶段 1A-1（纯底层内核与 Schema）：已完成并通过全部测试**，详见 `docs/stage-reports/1A-1.md`。
- 尚未开始：1A-2（SQLite 持久化）、1A-3（WAL/备份/恢复/可靠性）、1A-4（前端基础接入与联调）。未经确认不进入 1A-2。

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
