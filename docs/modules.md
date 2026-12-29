# 模块与目录结构

## 当前目录树（1A-1 实际状态）

```
2dvds/
├── .gitattributes / .gitignore
├── README.md
├── backend/
│   ├── requirements.txt / requirements-lock.txt / pytest.ini
│   ├── app/
│   │   ├── core/
│   │   │   ├── errors.py          # DomainError（code/category/message/source/suggestion/details）
│   │   │   ├── timebase.py        # 纯时间内核（Fraction 精确计算 + 整数刻度重叠加速）
│   │   │   └── transform.py       # 纯二维变换与父子层级矩阵内核
│   │   ├── schemas/               # 全部继承 BaseSchema 的强类型契约
│   │   │   ├── base.py            # BaseSchema / EntityMeta / new_id / utc_now
│   │   │   ├── geometry.py        # GeometrySize / Transform2D / LayerState / DisplaySize / Affine2D / HierarchyNode
│   │   │   ├── time.py            # MicrosecondSpan / FrameSpan / SampleSpan / AudioAnchor / RationalValue / Overlap*
│   │   │   ├── timeline.py        # event_kind 判别联合事件与强类型 params
│   │   │   ├── project.py         # ProjectEntity / ProjectMediaSettings / VideoColorSettings / ProjectProvenance
│   │   │   ├── asset.py           # AssetEntity / AssetVersion / ResourceRef / AssetReference 与路径校验
│   │   │   ├── font.py            # FontEntity / FontRef / FontLicenseInfo / FontDependency*
│   │   │   ├── text.py            # TextEntity / TextStyle / ColorValue / StrokeStyle / ShadowStyle
│   │   │   ├── system.py          # HardwareProfile / HardwareAccelerationSettings / GpuDeviceInfo / PluginInfo
│   │   │   ├── api.py             # ErrorResponse / ApiErrorPayload / ApiWarning / AdapterSwitchConfig
│   │   │   └── __init__.py        # SCHEMA_EXPORTS（52 项）与 build_json_schemas()
│   │   ├── plugins/registry.py    # PluginRegistry / PluginRegistration
│   │   ├── renderers/
│   │   │   ├── ir.py              # RenderNode / RenderSceneSnapshot（纯数据 IR）
│   │   │   └── base.py            # RendererBackend 抽象接口（渲染器不接触 DB）
│   │   └── adapters/
│   │       ├── ai/base.py         # 文本/多模态/生图抽象接口 + ensure_adapter_enabled
│   │       ├── tts/base.py        # TTSAdapter 接口 + VoiceConfig（device: cpu/cuda/auto）
│   │       └── alignment/base.py  # AlignmentAdapter 接口
│   ├── scripts/
│   │   ├── export_schemas.py      # 导出 JSON Schema 到 contracts/schemas
│   │   ├── generate_vectors.py    # 生成共享黄金向量到 contracts/vectors
│   │   └── benchmark_kernels.py   # 纯内核基准测试
│   └── tests/                     # pytest（test_timebase / test_transform / test_schemas / test_plugin_and_interfaces）
├── frontend/
│   ├── package.json / tsconfig.json
│   ├── scripts/run-core-tests.mjs # esbuild 编译到系统临时目录 + Node 内置 node:test 运行，测后清理临时目录
│   └── src/
│       ├── types/core.ts          # 前端核心 TS 类型与 Affine2D
│       └── core/
│           ├── errors.ts          # DomainError
│           ├── timebase.ts        # BigInt 精确分数时间内核
│           ├── transform.ts       # Matrix6 与层级/重挂载/显示尺寸内核
│           └── __tests__/         # Node 测试（消费共享黄金向量）
├── contracts/
│   ├── schemas/                   # 52 份 JSON Schema（由 export_schemas.py 生成）
│   └── vectors/                   # time_vectors.json / transform_vectors.json
├── docs/                          # 设计文档、技术债务与阶段报告
└── scripts/run_tests.ps1          # 1A-1 一键验收脚本（UTF-8 BOM）
```

## 后续阶段规划目录（1A-1 未创建业务实现）

- 1A-2：`app/core/config.py`、`app/core/logging.py`、`app/core/paths.py`、`app/db/`（连接、迁移器、`migrations/0001_core.sql`）、`app/services/project_service.py`、最小 `app/main.py` 与 `/api/v1/health` + 项目 CRUD 路由。
- 1A-3：备份/另存为/恢复、自动保存草稿与分档合并、会话管理、`file_operation_journal` 对账隔离。
- 1B：字体解析（`fonttools`、`brotli`、`python-multipart`）与系统字体扫描/字体库面板、完整桌面工作区。角色 `parts/`、`assets/fonts/` 等项目子目录按资产规范在 1B 落盘创建，1A 不预先建立深套空目录。
