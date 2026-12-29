# 模块与目录结构

## 当前目录树（1A-1 实际状态）

```
2dvds/
├── .gitattributes / .gitignore
├── README.md
├── backend/
│   ├── requirements.txt / requirements-lock.txt / pytest.ini
│   ├── app/
│   │   ├── main.py                  # create_app 工厂、中间件 request_id、统一错误处理（模块导入零文件副作用）
│   │   ├── core/
│   │   │   ├── errors.py            # DomainError
│   │   │   ├── timebase.py          # 纯时间内核
│   │   │   ├── transform.py         # 纯二维变换内核
│   │   │   ├── config.py            # AppConfig 与 DVDS_HOME（1A-2）
│   │   │   ├── paths.py             # Windows 路径/保留名/junction 沙箱检查（1A-2）
│   │   │   ├── logging.py           # JSON 脱敏日志与 request_id ContextVar（1A-2）
│   │   │   └── atomic_io.py         # fsync + os.replace 原子写与规范化 SHA-256（1A-2）
│   │   ├── db/
│   │   │   ├── connection.py        # WAL/FULL 连接工厂与 BEGIN IMMEDIATE 短事务（1A-2）
│   │   │   ├── migrator.py          # 版本迁移与 SQL SHA-256 校验（1A-2）
│   │   │   └── migrations/0001_core.sql
│   │   ├── services/
│   │   │   ├── project_service.py   # 新建/打开/读取/保存/关闭、乐观锁与幂等（1A-2）
│   │   │   └── snapshot_service.py  # project.json 信封导出与一致性检查（1A-2）
│   │   ├── schemas/                 # 全部继承 BaseSchema（含 persistence.py，共 62 项导出）
│   │   ├── plugins/registry.py      # 插件注册内核
│   │   ├── renderers/               # IR 纯数据模型与 RendererBackend 接口
│   │   └── adapters/                # 外部模型接口契约与默认关闭守卫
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

## 后续阶段规划目录（1A-2 结束时仍未创建业务实现）

- 1A-3：在线备份/恢复确认、另存为、自动保存草稿与恢复分档合并、会话心跳/超时/接管、`file_operation_journal` 孤儿文件对账与隔离。
- 1B：字体解析（`fonttools`、`brotli`、`python-multipart`）与系统字体扫描/字体库面板、完整桌面工作区。角色 `parts/`、`assets/fonts/` 等项目子目录按资产规范在 1B 落盘创建，1A 不预先建立深套空目录。
