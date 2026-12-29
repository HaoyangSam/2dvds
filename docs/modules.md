# 模块与目录结构（截至阶段 1B）

## 当前目录树（1B 实际落盘结构）

```
2dvds/
├── .gitattributes / .gitignore / README.md
├── backend/
│   ├── requirements.txt / requirements-lock.txt / pytest.ini
│   ├── app/
│   │   ├── main.py                        # create_app 工厂、41 个 API 路由（含 2 个 include_router）、统一 DomainError 映射、dist 静态与 SPA fallback（导入零副作用）
│   │   ├── core/                          # errors / timebase / transform / config / paths / logging / atomic_io（1A 纯底层）
│   │   ├── api/v1/
│   │   │   ├── fonts.py                   # 12 个字体管理/系统字体扫描/导入/预览/许可 PATCH 接口
│   │   │   └── system.py                  # 7 个硬件画像、运行设置、最近项目、项目健康检查接口
│   │   ├── db/
│   │   │   ├── connection.py              # WAL/FULL 连接与 BEGIN IMMEDIATE 事务
│   │   │   ├── migrator.py                # 语句切分 + 单文件事务迁移器（非 executescript）
│   │   │   ├── migrations/0001_core.sql   # 冻结的 1A 迁移目录（仅 0001）
│   │   │   ├── project_migrations/        # 1B 项目库迁移目录（0001_core.sql + 0002_assets_fonts.sql）
│   │   │   └── app_migrations/            # app.db 迁移目录（0001_app_core.sql + 0002_system_fonts.sql）
│   │   ├── repositories/asset_repo.py     # assets / asset_revisions / asset_references SQL 查询与索引操作
│   │   ├── schemas/                       # 全部继承 BaseSchema（当前共 108 份 JSON Schema 导出）
│   │   ├── services/
│   │   │   ├── project_service.py         # 项目 CRUD/保存/乐观锁/旧版 0001 确认升级（allow_migration）与打开对账
│   │   │   ├── snapshot_service.py        # project.json 信封导出、快照状态查询与重试修复
│   │   │   ├── backup_service.py          # 在线备份、恢复确认与 pre_restore/pre_migrate 保护备份
│   │   │   ├── recovery_service.py        # 自动保存草稿、恢复分档、差异预览合并与放弃/导出
│   │   │   ├── file_journal_service.py    # file_operation_journal 孤儿扫描与隔离/恢复对账
│   │   │   ├── app_db_service.py          # DVDS_HOME/app.db 初始化、最近项目、系统设置与硬件偏好读写
│   │   │   ├── asset_index_service.py     # 统一素材索引业务接口（写入、引用方查询）
│   │   │   ├── font_metadata.py           # fontTools 元数据解析（TTF/OTF/TTC face/fvar/fsType/name 许可）
│   │   │   ├── font_service.py            # 系统字体扫描缓存、流式导入去重、缺失检测、默认字体、预览哈希校验
│   │   │   ├── system_service.py          # 只读硬件画像（注册表/ctypes/CIM 超时读取，不跑 FFmpeg）
│   │   │   ├── encoder_policy.py          # 编码器 auto 回退与自检规则纯函数
│   │   │   └── health_check_service.py    # 项目目录/权限/DB/快照/账本/磁盘 6 项健康检查
│   │   ├── plugins/registry.py / renderers/ / adapters/   # 1A 插件内核、渲染 IR 与默认关闭外部模型接口
│   ├── scripts/
│   │   ├── export_schemas.py / generate_vectors.py / benchmark_kernels.py
│   │   └── benchmark_1b.py                # 1B 性能与安全基准（字体扫描、1000 条索引、并发健康检查、进程清理）
│   └── tests/                             # 13 个测试文件（10 个 1A 原测试零改动 + 3 个 1B 新测试文件），共 71 项 pytest
├── frontend/
│   ├── package.json / tsconfig.json / vite.config.ts / index.html
│   ├── scripts/run-core-tests.mjs         # Node 内置 node:test 运行纯内核与导航/许可契约测试（共 29 项）
│   └── src/
│       ├── App.tsx                        # 1B 桌面工作区：顶部菜单、6 项左导航、左右可折叠侧栏、状态栏、项目会话与恢复/关闭/409 弹窗
│       ├── api/client.ts / types.ts       # 统一 API 客户端（X-Request-ID、ApiClientError、字体 multipart 上传等）
│       ├── core/ / editor/                # 时间/变换纯内核 + patch.ts / history.ts（500ms merge_key 合并撤销栈）
│       ├── workspace/                     # navConfig.ts（6 项导航常量）、draftModel.ts（草稿比较与偶数尺寸校验）、workspaceModel.test.ts
│       └── modules/
│           ├── project/OverviewSettingsTab.tsx   # 概览与媒体规格强类型表单（React.lazy）
│           ├── project/BackupAutosaveTab.tsx     # 快照状态卡/手动备份恢复/自动保存设置（React.lazy）
│           ├── system/HealthHardwareTab.tsx      # 路径健康 6 项 + 硬件画像 + 机器级加速偏好（React.lazy）
│           ├── font/FontPanel.tsx                # 项目字体列表/系统扫描/预览/缺失显式替换/详情抽屉（React.lazy）
│           ├── font/FontImportModal.tsx          # 许可勾选前置门禁 + AntD multipart Upload 导入弹窗
│           ├── font/licenseText.ts               # 锁定勾选文案与 fsType 免责声明常量
│           └── placeholder/ModulePlaceholderPage.tsx # 5 个未实现模块诚实占位页（未实现 · 计划阶段 X）
├── contracts/
│   ├── schemas/                           # 108 份 JSON Schema
│   └── vectors/                           # 前后端共享黄金测试向量
├── docs/                                  # 设计文档、跨机部署指南（development.md）、技术债务与阶段报告
└── scripts/                               # 全部 UTF-8 BOM + CRLF，兼容 Windows PowerShell 5.1 与 pwsh 7
    ├── run_tests.ps1                      # 5 步统一回归门禁（Schema、pytest、tsc、Node test、vite build）
    ├── start_app.ps1                      # 单端口 8000 启动（参数 -HostAddress/-Port/-DvdsHome/-NoBuildCheck）
    ├── setup_windows.ps1                  # 跨机一键环境配置（-DryRun 零副作用、-PythonExe 指定解释器）
    ├── dev_backend.ps1 / dev_frontend.ps1 # 开发模式后端（8765）与前端 Vite（5173）启动脚本
```

## 未提前创建的后续阶段业务目录说明
- 角色部件素材子目录 `characters/parts/`、字体目录 `assets/fonts/`、`scenes/` 与 `cache/.incoming/` 在**新建/迁移打开项目时**由 `ProjectService` 创建（不预建无意义深层目录）。
- `assets/images`、`assets/svg`、`assets/audio`、`assets/effects` 等业务目录留待对应阶段按需创建，避免为每种素材提前生成深层空目录树。

---

## 阶段 2 新增模块索引

### 后端
- `backend/app/db/project_migrations/0003_characters.sql`：`characters`、`character_components` 表与外键/索引；`backend/app/db/migrator.py` 支持 `atomic_batch`。
- `backend/app/schemas/character.py`：`CharacterComponent`、`CharacterDefinition`、`SaveCharacterRequest`、`SaveCharacterResult`、`CharacterSnapshotFile`、LOD 派生与快照状态 Schema。
- `backend/app/schemas/asset_library.py`：素材分页项、版本项、引用项、完整性报告、替换/更新/移除响应 Schema。
- `backend/app/renderers/character_ir.py`：部件树校验 `validate_component_tree`、层序 `component_draw_order`、纯函数 IR 编译 `compile_character_ir`（输出 1A `RenderSceneSnapshot`，`RenderNode.kind='character_part'`）。
- `backend/app/repositories/asset_repo.py`、`character_repo.py`：SQL 访问层（SQL 参数绑定、引用计数与版本行读写）。
- `backend/app/services/asset_service.py`：Pillow 解码校验、SHA-256 去重、不可变版本替换、引用保护、完整性检查、ETag 内容读取。
- `backend/app/services/character_service.py`：角色 CRUD/保存（乐观锁、幂等、引用同步）、LOD 派生、删除与 `asset_references` 清理。
- `backend/app/services/character_snapshot_service.py`：角色 JSON 快照原子导出、`snapshot-retry` 与打开对账 `reconcile_character_snapshots`。
- `backend/app/api/v1/assets.py`、`characters.py`：REST 路由。
- `backend/scripts/benchmark_stage2.py`：阶段 2 可复现性能基准脚本（自动清理临时 `DVDS_HOME` 与项目库）。

### 前端
- `frontend/src/workspace/navConfig.ts`：新增 `WORKSPACE_NAV_ITEMS`（保留 1B `LEFT_NAV_ITEMS` 不动以满足标准 A 零改动测试）。
- `frontend/src/editor/scopeHistory.ts`：`HistoryScopeManager` 多作用域撤销栈容器。
- `frontend/src/modules/character/characterDraftModel.ts`：角色草稿纯函数操作（添加/删除/移动部件、显示尺寸换算 `scale`、镜像、锁定比例、钉住版本升级），只改本地草稿不动 `base_width/base_height`。
- `frontend/src/modules/library/previewCache.ts` + `useAssetPreviewBlob.ts`：以 `(asset_id, asset_revision)` 内容版本为键的模块级 LRU `Blob` 缓存（默认 `32MB / 256` 条，超预算或超条数自动淘汰；各 React 实例独立 `URL.createObjectURL` 并在卸载时 `revokeObjectURL`）。
- `frontend/src/modules/library/AssetLibraryPage.tsx`：上传、搜索分页、替换新版本、历史版本、引用弹窗、移除登记、完整性检查。
- `frontend/src/modules/character/CharacterAssemblyPage.tsx`（默认导出）：角色列表/新建/派生 LOD/删除、Konva `Stage/Layer/Group/Image/Transformer` 画布、部件树与属性面板、素材版本钉住与升级、快照状态与重试、未保存切换三选守卫、409 冲突弹窗，暴露 `CharacterEditorHandle` 供全局快捷键分发。

### 目录落盘规则说明
- 1B 遗留的根级空目录 `characters/parts/` 与 `assets/fonts/` 保持原样不删；阶段 2 **不**在 `characters/parts/` 或 `assets/characters/parts/` 存图片二进制，避免与角色 JSON 快照混放或创建多余空目录。所有光栅素材图片统一落 `assets/images/<asset_id>_v<rev>.<ext>`。

