# 开发环境与测试指南

## 已固定的运行时与依赖版本

- Python：`3.11.18`（虚拟环境 `backend/.venv`）。选用 3.11 的原因：后续音频处理依赖 `librosa` 间接使用 `numba` 与 `audioop`，Python 3.13/3.14 移除了 `audioop` 且 `numba` 支持滞后，3.11 在当前生态最稳妥。
- 直接 Python 依赖 pin 见 `backend/requirements.txt`，完整传递依赖锁定见 `backend/requirements-lock.txt`（`fastapi==0.170.1`、`pydantic==2.14.4`、`starlette==1.11.2`、`uvicorn==0.58.0`、`pytest==9.2.0`、`httpx==0.29.0`；1B 按路线安装清单新增 `fonttools==4.69.1`、`brotli==1.2.1`、`python-multipart==0.0.37`，未引入 psutil/Torch/CUDA 依赖）。
- 前端运行时无新增 npm 依赖；4 个项目主页子标签（概览设置、备份恢复、字体面板、硬件配置）已做 `React.lazy` 动态拆包。
- Node.js：`v22.23.2`，npm `10.9.8`（测试仅使用 Node 内置 `node:test` 与 Vite 自带的 `esbuild`，**不新增 Vitest/Jest**）。
- Git：`2.56.1`。仅本地初始化与提交，无远程仓库、不 push。

## 安装与测试命令

```powershell
# 后端
cd C:\Users\admin\Documents\2dvds\backend
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pytest

# 前端
cd C:\Users\admin\Documents\2dvds\frontend
npm ci
npm run typecheck
npm run test:core

# 一键全量验收（推荐；5 步门禁含生产构建，兼容 Windows PowerShell 5.1 与 PowerShell 7）
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_tests.ps1
```

## 本地启动（1B 正式桌面工作区）

### 方式 A：单端口 8000 生产形态（日常运行与验收推荐）

```powershell
cd C:\Users\admin\Documents\2dvds\frontend
npm run build

cd C:\Users\admin\Documents\2dvds
# 可选：-DvdsHome 指定运行根目录（默认 %LOCALAPPDATA%\2dvds）；-Port 指定端口（默认 8000）；-NoBuildCheck 跳过 dist 检查
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_app.ps1 -Port 8000
```

浏览器直接访问 `http://127.0.0.1:8000/`。后端静态挂载只在 `frontend/dist` 与 `dist/assets` 已存在时生效，刷新前端子路由返回 `index.html`，而未知 `/api/*` 返回 JSON `404`。关闭服务请用终端 `Ctrl+C` 或结束该进程；`start_app.ps1` 用 `exec`/子进程等待并随脚本退出，验收已实测强杀监听进程后 0 残留 uvicorn、0 端口监听。

### 方式 B：前后端双端口开发联调

```powershell
# 终端 1：后端（建议显式指定 DVDS_HOME 隔离测试运行目录；默认端口对齐 Vite 代理 8765）
cd C:\Users\admin\Documents\2dvds\backend
$env:DVDS_HOME = Join-Path $env:TEMP 'dvds_dev_home'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8765

# 终端 2：前端 Vite（访问 http://127.0.0.1:5173/，/api/* 自动代理至 http://127.0.0.1:8765）
cd C:\Users\admin\Documents\2dvds\frontend
npm run dev
```
- Vite 代理目标可通过环境变量 `DVDS_BACKEND_ORIGIN` 覆盖（默认 `http://127.0.0.1:8765`），同源访问无需额外开启后端 CORS。
- 联调页位于 `http://127.0.0.1:5173/`，仅用于健康检查、项目新建/打开/保存/关闭与本地草稿名称撤销/重做验证，不是正式桌面工作区。

## 契约同步流程

修改 `backend/app/schemas/` 或核心时间/变换行为后，必须同步执行：

```powershell
.\backend\.venv\Scripts\python.exe backend\scripts\export_schemas.py
.\backend\.venv\Scripts\python.exe backend\scripts\generate_vectors.py
```

然后重跑 `scripts/run_tests.ps1`。pytest 含 JSON Schema 同步断言，漏导出会直接失败。

## Windows 特殊注意

1. **PowerShell 脚本编码**：凡含中文的 `.ps1` 文件必须保存为 **UTF-8 with BOM**（或保持纯 ASCII 内容），否则 Windows PowerShell 5.1 按系统 ANSI（GBK）解码会吞掉引号产生语法错误。`scripts/run_tests.ps1` 已存为带 BOM 格式并在 PS 5.1 与 PS 7 双环境实测通过。
2. **路径长度与保留名**：本机 `LongPathsEnabled=1`，但项目逻辑层仍需按普通 Win32 长度预算控制目录深度，并在 1A-2 实现 Windows 保留名/尾随点空格/junction 越界检查。
3. **测试隔离**：所有测试使用 `tmp_path` 或 `os.tmpdir()` 下本次创建的独立目录，结束后只清理该自建目录；绝不读写用户真实 `%LOCALAPPDATA%\2dvds` 或其他已有项目目录。
4. **源码纯净**：源码文件中不得写入原始 NUL（`\x00`）等二进制控制字符；字符串分隔符请写转义序列 `\u001f`，避免文本工具与 Git 将源码误判为二进制文件。

---

## Windows 跨机部署指南（路线 8.3 第 4 项交付）

> 目标：仅考虑 Windows 环境，换一台机器（有无独立显卡均可）能够按清晰步骤把软件跑起来，并明确项目目录和字体依赖的迁移边界。

### 1. 目标机器前置条件
- **Python 3.11 或 3.12（推荐 3.11）**：64 位 Windows 解释器。本机开发验证环境为 Python `3.11.18`（由 `uv` 管理；该机器上没有 `py -3.11` 启动器，因此部署脚本不能强依赖 `py` 命令）。**不要用 Python 3.13/3.14**（缺 `audioop` 影响后续音频生态，且依赖支持未验证）。
- **Node.js 22 LTS（如 v22.23.2）与 npm 10**：仅首次构建前端或修改前端代码时需要；若直接从另一台同架构 Windows 机器拷贝仓库时**已包含构建好的 `frontend/dist/`**，运行期可以不装 Node。
- **PowerShell**：Windows PowerShell 5.1 或 PowerShell 7 均可（所有含中文 `.ps1` 均为 UTF-8 BOM + CRLF）。
- **Git（可选）**：仅用于拉取/同步代码；软件运行本身不要求配置远程仓库。

### 2. 首次自动配置脚本（支持预演零副作用）

```powershell
cd C:\Users\admin\Documents\2dvds

# 1) 先预演：只打印解释器探测与执行计划，不创建目录、不安装包
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -DryRun

# 2) 正式执行：自动探测 Python 3.11/3.12（可用 -PythonExe 显式指定解释器路径）→ 创建 backend/.venv → 安装锁定依赖 → 构建前端
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
# 若机器已预装 Python 3.12 但自动探测未选中：
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -PythonExe "C:\Path\To\python.exe"
```

`setup_windows.ps1` 的解释器探测顺序：显式 `-PythonExe` → 仓库已有 `backend/.venv` → 本机 `uv python find`（只找已安装解释器）→ `py` 启动器（局部容错 stderr）→ PATH 中的 `python`（排除 WindowsApps 占位程序）。

### 3. 无法运行脚本时手动建环境（首次手动命令）

```powershell
cd C:\Users\admin\Documents\2dvds\backend
& "C:\完整路径\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt

cd ..\frontend
npm ci
npm run build

cd ..
.\scripts\start_app.ps1 -Port 8000
```

### 4. 跨机迁移项目文件夹规则（已实测）
1. **项目目录自包含**：`project.sqlite3` 是唯一结构化事实源，`assets/`（含 `assets/fonts/` 中用户显式导入的字体）、`characters/`、`scenes/` 与 `project.json` 都在项目文件夹内；数据库与 JSON 中**只保存项目相对路径与原始文件名 basename**，不保存源机器绝对路径或 `C:\fakepath`。
2. **直接整体移动/复制文件夹到另一台机器任意路径即可打开**（已实测 `Move-Item` 到新盘符/新路径后打开：字体依赖全部 `resolved`、6 项路径健康检查全正常）。不要手动改 `project.json` 代替编辑数据（打开时会按 SQLite 校验修复）。
3. **换机打开时的旧结构升级**：旧版 `0001` 结构项目在新版 1B 软件中首次打开会提示「确认升级并打开（先自动备份）」；取消则完全不改动旧文件；确认后先在 `backups/` 生成独立可恢复的 `pre_migrate` 备份，再执行 `0002` 迁移，原 `revision` 与媒体设置保持不变。
4. **不要把源机器的 `DVDS_HOME`（含 `app.db`、日志）当作项目一部分拷贝**：
   - `app.db` 是本机机器级状态（最近项目路径、自动保存间隔、机器级编码器偏好、系统字体扫描缓存）。
   - 目标机器用默认 `%LOCALAPPDATA%\2dvds`（或自定义 `DVDS_HOME`）启动后会自动新建本机 `app.db`，并通过打开项目把新项目登记进最近项目列表。目标机器第一次系统字体列表为空，点一次「扫描本机系统字体」即可（缓存扫描约 0.7 秒）。

### 5. 跨机系统字体缺失与导入字体许可规则
- **系统字体只引用身份、绝不复制**：项目 `project_fonts` 里系统字体的 `font_asset_id` 与 `relative_path` 均为 `NULL`，`assets/fonts/` 中不会出现系统字体文件。
- **跨机字体缺失不静默替换**：在 A 机登记的 `Agency FB` 等系统字体到 B 机后，若 B 机未安装该字体或文件哈希变化，`字体管理 → 字体依赖检查` 会明确报告 `missing`（含受影响引用位置 `project_settings.default_font_id`）或 `version_mismatch`（附内嵌/期望哈希差异提示）。软件**不会**自动换字体导出或悄悄改写 `default_font_id`；必须由用户在「显式替换」下拉框选择本机已登记字体，并在二次确认弹窗点击「确认替换并保存」（revision +1）。
- **用户导入字体随项目目录走**：导入的 `.ttf/.otf/.woff/.woff2` 位于项目 `assets/fonts/<font_asset_id>_v1.<ext>`，随文件夹一起移动后在目标机直接 `resolved`，预览接口每次核对磁盘 SHA-256。
- **字体再分发授权边界**：软件只记录字体自带的 `fsType` 技术标志（非授权证明）与 name 表许可文本/URL，以及用户自己的许可备注与 `user_reviewed_at` 操作时间戳。用户把项目拷给别人前，应自行核对导入字体的许可条款是否允许随项目分发（全局设置 `include_imported_fonts_in_package` 预留用于后续导出打包是否附带导入字体，默认 `false`）。

### 6. 性能基准脚本（可复现）
```powershell
.\backend\.venv\Scripts\python.exe backend\scripts\benchmark_1b.py --output (Join-Path $env:TEMP 'dvds_bench.json')
```
脚本使用自建临时 `DVDS_HOME` 与临时项目库，输出字体冷/热三次扫描耗时、1000 条素材/引用查询延迟与 `EXPLAIN QUERY PLAN`、扫描+流式 SHA-256 并发期间的 `/api/v1/health` 延迟分布及子进程/临时目录清理校验，运行结束后自动清理自建临时目录。

---

## 阶段 2 开发、测试与验收复现

### 环境与固定依赖
- Python 3.11 虚拟环境：`backend/.venv`。依赖安装优先使用锁文件：`pip install -r backend/requirements-lock.txt`（跨机器重建环境时同样执行该 lock；`requirements.txt` 保留直接依赖，其中新增 `pillow==13.0.0`）。
- 前端依赖：`cd frontend; npm ci`（`package-lock.json` 已固定 `konva==10.14.0`）。

### 统一五步门禁
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_tests.ps1
```
顺序为：Schema 导出与 `contracts/schemas/*.json` 一致性核对（当前共 **163** 份）→ pytest 全量（阶段 3 末实测 **131 passed, 1 warning**）→ `tsc --noEmit` → Node `test:core`（当前 **49 pass / 0 fail**，含 1 个 suite）→ `vite build`。末尾打印「阶段 1A 与阶段 1B 全部统一回归验收通过」为历史提示文案，实际同时执行了阶段 2（`test_stage2_*.py`）与阶段 3（`test_stage3_*.py`）测试。

### 阶段 2 性能基准脚本
```powershell
.\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage2.py --output docs\stage-reports\2-benchmark-raw.json
```
脚本在系统临时目录创建独立 `DVDS_HOME` 与项目库，完成 1000 素材分页/搜索（纯 SQL 与完整服务两层各 300 次采样）、200 部件角色 IR 编译（200 次）与显示尺寸换算吞吐（50,000 次）测量，退出时自动删除临时目录并在 JSON 写入 `cleanup.temp_root_removed`。

### 阶段 2 真实 Chrome CDP E2E（`scripts/stage2_e2e_cdp.mjs`）
- 零第三方依赖（Node 22 原生 `fetch` + 原生 `WebSocket` + Chrome DevTools Protocol），驱动本机真实 Google Chrome 访问单端口 `8000`（`scripts/start_app.ps1 -Port 8000 -DvdsHome <临时home>` 同时托管 `frontend/dist` 与 API）。
- 运行前置条件：已构建 `frontend/dist`；确认 8000 与 9333 端口无占用进程；准备全新空临时根 `<tmp>`（内含 `home/` 与 `assets_in/`，测试图 `red.png` 80×60、`blue.png` 120×90、`purple.png` 160×100 及伪 PNG `fake_corrupted.png` 由 Pillow 生成）；确保 `<tmp>\proj` 尚不存在（新建项目要求目录不存在或为空）。
- 启动 Chrome（路径按本机 Chrome 安装位置调整）：
  `chrome.exe --remote-debugging-port=9333 --user-data-dir=<tmp>\chrome_profile --no-first-run --no-default-browser-check --disable-backgrounding-occluded-windows --disable-renderer-backgrounding --disable-background-timer-throttling --window-size=1700,1050 http://127.0.0.1:8000/#home`
- 设置环境变量后执行：
  `APP_PORT=8000, CDP_PORT=9333, E2E_TMP=<tmp>, E2E_PROJ_DIR=<tmp>\proj, E2E_SAVEAS_DIR=<tmp>\proj_saveas, E2E_SHOT_DIR=<repo>\docs\stage-reports\screenshots-2, E2E_ASSETS_DIR=<tmp>\assets_in` → `node scripts/stage2_e2e_cdp.mjs`。
- 脚本结束时关闭自身 CDP WebSocket 并显式 `process.exit`；若 `failed>0` 或未捕获异常 `uncaughtExceptionsCount>0` 返回非零退出码。验收完成后需关闭测试 Chrome 与 8000 服务并删除临时 `<tmp>`。


## 阶段 3 开发、测试与验收复现

- **迁移与数据库**：新建项目自动为 DB v4（`schema_version=1`），旧项目打开时若未确认迁移会提示；测试/诊断脚本需在导入 `app.main` 之前设置 `DVDS_HOME` 环境变量（或 `AppConfig(dvds_home=...)` 显式传给 `create_app(cfg)`），避免 import 模块级默认实例在 `%LOCALAPPDATA%` 下建日志目录。
- **阶段 3 性能基准（纯函数层）**：
  ```powershell
  .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage3.py
  ```
  自动创建 `%TEMP%\dvds_bench3_*` 独立目录（含 `DVDS_HOME` 与临时项目）测量 4 组指标（100 条混合 mode 重叠校验 200 次、50 实例×10 部件+1 背景图+200 事件 `compile_scene_ir` 50 次、表情覆盖合并 10,000 次吞吐、20 事件模板铺入 10,000 次吞吐），覆写 `docs/stage-reports/3-benchmark-raw.json` 并在 `finally` 中删除临时根目录（`cleanup.temp_root_removed: true`）。
  - 另附服务层 HTTP 对照补充原始数据 `docs/stage-reports/3-benchmark-service-supplement.json`（100 条混合非重叠事件经完整 `PUT .../timeline`：Pydantic 解析 + SQLite 事务 + 精确分数重叠扫描 + JSON 快照原子落盘的 50 次实测），用于与纯函数扫描对比分层解释磁盘/事务开销。
- **一键真实 Chrome CDP E2E（推荐）**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_stage3_e2e.ps1
  ```
  脚本零第三方 npm 依赖（Node 22 原生 `fetch`/`WebSocket` + Chrome CDP，SQLite 断言通过 `backend/.venv` Python 只读 `mode=ro` 连接查询），自动完成：创建 `%TEMP%\dvds_s3_e2e_<8hex>` 独立根目录并用 Pillow 生成 6 张测试 PNG → 用 `scripts/start_app.ps1 -Port 8000 -DvdsHome <tmp>\dvds_home -NoBuildCheck` 启动单端口生产服务 → 用本机 Chrome（`--remote-debugging-port=9333` 独立 user-data-dir）跑 `scripts/stage3_e2e_cdp.mjs` 的 21 步全流程验收 → 将 `e2e_results.json` 拷回 `docs/stage-reports/3-e2e-raw.json` → 关闭 8000/9333 监听与测试 Chrome/服务子进程并删除临时根目录。全过时自动清理 progress 文件且不产生 `99_e2e_failure.png`；若失败退出码非 0，保留 `docs/stage-reports/3-e2e-progress.json` 供排查。
- **验收文档**：`docs/stage3-plan.md`（锁定的 A–K 标准）、`docs/stage-reports/3.md`（逐条三态验收报告）、`docs/stage-reports/screenshots-3/`（11 张实测截图）。

## 阶段 4 开发、测试与验收复现

- **迁移与数据库**：新建项目自动为 DB **v5**（业务 `schema_version=1`），导出 Schema 共 **195 份**。`0005_text_subtitles.sql` 带 `-- dvds:requires-foreign-keys-off` 标记重建 `scene_nodes`；修改迁移逻辑后务必验证 `test_db_v5_tail_failure_rolls_back_and_restores_fk_on`（事务内故障完整回滚且 `foreign_keys` 恢复 1）。
- **统一五步门禁**：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_tests.ps1`。阶段 4 末次实测（最终提交代码态）：Schema 导出 195 份且一致性通过 → pytest **161 passed, 2 warnings**（提交前同代码全量实测 48.27s；最终提交 HEAD 上另跑门禁复核退出码 0 且 161 passed。两条 warning 为 Starlette `TestClient` 的 `httpx` 弃用提示与 Pillow 14 将弃用 `Image.Image.getdata` 提示，均非失败）→ `tsc --noEmit` 0 错误 → Node `test:core` **# tests 60 / # pass 60 / # fail 0**（1 suite）→ `vite build` 成功（约 11.3–11.4s；主 chunk `index-CW4ADQiA.js` 618.24 kB 触发 >500 kB 体积警告，记 `TD-010`）。脚本末尾「阶段 1A 与阶段 1B 全部统一回归验收通过」仍是历史固定打印文案，实际 pytest 含 1A/1B/2/3/4 全部 161 项测试（见 `TD-025`）。
- **阶段 4 性能基准（纯 CPU）**：
  ```powershell
  .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage4.py
  ```
  在临时 `%TEMP%\dvds_bench4_*` 根目录（自带独立 `DVDS_HOME`）与 fontTools 现场合成测试字体上测量 6 组指标（1000 字单条排版 50 次、200 文字节点 batch layout 30 次、1000 cue 同节点重叠校验/validate/evaluate_at、1000 条 SRT 解析与序列化各 100 次、FreeType 缓存命中 200 次并核对缓存条目计数不增长、120 字带描边阴影 PNG 光栅 30 次），落盘 `docs/stage-reports/4-benchmark-raw.json` 并清理临时根目录（`cleanup.temp_root_removed=true`、`pure_cpu=true`、`gpu_used=false`）。
- **一键真实 Chrome CDP E2E（推荐）**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_stage4_e2e.ps1
  ```
  `run_stage4_e2e.ps1` 为**纯 ASCII**（中文与省略号在 Python 内用 `\uXXXX` 转义，避免 Windows PowerShell 5.1 将无 BOM UTF-8 按 GBK 解析吞引号），构建使用 `cmd.exe /d /c` 切到 `frontend` 目录。自动完成：`npm run build` 最新 dist → fontTools 在临时目录现场合成两套覆盖 ASCII 与 CJK U+4E00–U+9FFF 及常用全角标点的 TTF（`DVDS Synth Main`/`Alt`，**绝不复制系统字体**；合成字形轮廓本身为矩形块）+ PIL 道具图 + SRT 样本 → 临时 `DVDS_HOME` 启动 8000 单端口生产服务 → 启动独立 profile 的 Chrome（`--remote-debugging-port=9333`）执行 `scripts/stage4_e2e_cdp.mjs` **34 步**全链路（原 28 步 + 角色混排/占位返回/斜体/motion 播放控制/字幕本地撤销重做/三选放弃/关开清栈 6 步补充） → 落盘 `docs/stage-reports/4-e2e-raw.json` 与 `screenshots-4/`（31 张 PNG）→ 终止后端/Chrome 并删除临时根目录。
  - 外层脚本记录 `%LOCALAPPDATA%\2dvds` 运行前后最大 `LastWriteTimeUtc.Ticks` 差并写入 `cleanup.localappdata_2dvds_untouched`（实测为 `true`，且该目录未被本次测试创建）。
  - 子弹 9 会临时把项目内一个导入字体文件移到临时目录（`font_moved_from.txt` marker 记录原路径）验证缺字不静默替换，测后移回原位；CDP 脚本 `catch` 与 PS `finally` 均有崩溃兜底恢复逻辑。
  - 调试要点：无 BOM 中文 `.ps1` 在本机 PS 5.1 必踩编码坑；AntD `Upload` 的隐藏 input 需直接 `document.querySelector` 后用 CDP `DOM.setFileInputFiles`；原生可见 `<input type="file" data-testid="srt-import-input">` 同理。全过时脚本自动清除 `4-e2e-progress.json` 与 `99_e2e_failure.png`。
- **验收文档**：`docs/stage4-plan.md`（锁定 A–K 与白名单，提交 `dfdd52c`）、`docs/stage-reports/4.md`（60 核对点三态报告）、`docs/stage-reports/4-benchmark-raw.json`、`docs/stage-reports/4-e2e-raw.json`、`docs/stage-reports/screenshots-4/`。

## 阶段 5 开发、测试与验收复现

### 运行时与外部依赖边界
- 后端音频处理仅依赖 Python 标准库（`wave`、`audioop`、纯 Python MP3 帧头/Xing/VBRI 扫描、`fractions.Fraction`、`sqlite3`）与仓库锁定依赖（FastAPI、Pydantic 等），**不需要** FFmpeg、`ffprobe`、`librosa` 或 `pydub`。基准与全量 pytest 实测运行于 Windows + Python 3.11.18（`.venv`），纯 CPU。
- 浏览器播放与 MP3 波形依赖标准 Web Audio API（`AudioContext.decodeAudioData` 与 `AudioBufferSourceNode`）。现代浏览器（Chrome/Edge）可解码 WAV 与常见 MP3；后端不对 MP3 伪造 PCM 波形。
- 本机 PATH 无系统 `ffmpeg`/`ffprobe`；检出的 Trae CN 自带 `ffmpeg.exe` 为 `--disable-everything` 精简编译、不含 MP3 demuxer/decoder，阶段 5 代码绝不调用。若阶段 7 需要后端完整 MP3 PCM 波形、AAC/MP4 混流编码或字幕烧录导出，需另行部署完整版 FFmpeg 并在配置中显式指定（见 `docs/tech-debt.md`）。
- 音频相关的已知 Windows/浏览器注意点：
  - 有声预览自动播放策略：E2E 启动 Chrome 使用 `--autoplay-policy=no-user-gesture-required`；日常用户在页面点击「播放」按钮属于真实用户手势，可正常恢复 `AudioContext`。
  - 音频上传 E2E 直接通过 CDP `DOM.setFileInputFiles` 操作 `data-testid="asset-import-audio-input"` 原生文件输入框；进入「音频轨」页后点一次「刷新音频素材」可确保挂载后新导入的素材出现在下拉列表中。

### 测试与全量门禁
- 五步统一门禁（与 1A–4 相同）：`powershell -ExecutionPolicy Bypass -File scripts/run_tests.ps1`（Schema 导出一致性 212 份 → pytest → `tsc --noEmit` → `npm run test:core` → `vite build`）。
- 预期通过基数（阶段 5 最终实测）：pytest **196 passed**（0 skip/xfail，2 条第三方 DeprecationWarning）；Node `test:core` **# pass 74 / # fail 0**（既有 16 个 `.test.ts` 零改动，新增 3 个 `.test.ts`）；`tsc` 0 错误、`vite build` 成功（既有 >500 kB chunk 提示）。
- 单独跑 Node 测试：`cd frontend; npm run test:core`（编译 `src/**/*.test.ts` 到 `%TEMP%\dvds-core-tests-*` 运行后自动清理）。

### 阶段 5 性能基准复现
- 命令：`backend/.venv/Scripts/python.exe backend/scripts/benchmark_stage5.py`（临时文件写入系统 `%TEMP%\dvds_s5_bench_*`，结束后自动删除并在 JSON 记录 `cleanup.temp_root_removed=true`）。
- 已提交实测结果：`docs/stage-reports/5-benchmark-raw.json`（60s WAV `inspect_wav_bytes` mean 11.13ms、60min CBR MP3 逐帧扫描 mean 199.35ms / 274.92 MB/s、1000 片段纯校验 2.80ms、1000 事件求值 9.87ms、`preview-ir` saved GET 27.11ms / draft POST 24.86ms、Node `computePeakBuckets` 11.77ms、LRU 上限 8，`pure_cpu=true, gpu_used=false`）。

### 阶段 5 真实 Chrome CDP E2E 复现
- 命令：`powershell -ExecutionPolicy Bypass -File scripts/run_stage5_e2e.ps1`（先用 `npm run build` 构建最新 `dist`，用 fontTools/PIL 在 `%TEMP%` 生成测试字体与图片/WAV，并只读复制本机既有真实 MP3 到临时目录作为 `real_voice.mp3`——第三方版权音频绝不入 Git；随后启动 `start_app.ps1` 单端口 8000 与独立 Chrome 9333 CDP）。
- 覆盖 19 步：左导航与「视频制作」占位、UI 建项目 DB v6/schema v1、角色 `viseme` UI 往返、I.1 上传与波形播放、I.2 音轨编辑/撤销重做/关开持久化、I.3 乐观锁冲突三选与重叠 409、I.4 字幕与时间轴 `audio_relative` 绑定/预检/关开与 `AUDIO_CLIP_IN_USE` 解锚、I.5 `lip_sync` UI 添加/seek 视素切换与 `REST` 回落/AudioContext 时钟播放暂停恢复停止节点清理/TTS 503 状态卡、I.6 零异常与零 console 错误。
- 输出与清理核验：全绿产出 `docs/stage-reports/5-e2e-raw.json` 与 `docs/stage-reports/screenshots-5/`（15 张 PNG），无 `5-e2e-progress.json` 或 `99_e2e_failure.png`；自动确认 `temp_root_removed=true`、`localappdata_2dvds_untouched=true`、8000/9333 端口释放、`leftover_test_processes_after=0`、`source_mp3_readonly_unmodified=true`。

### 验收文档与基准版本
- 锁定方案：`docs/stage5-plan.md`（commit `df2ad15`，A–K 共 61 编号验收点、7 个后端白名单文件、5 小阶段顺序）。
- 阶段报告与原始数据：`docs/stage-reports/5.md`、`5-e2e-raw.json`、`5-benchmark-raw.json`、`screenshots-5/`。
## 阶段 6 开发、测试、基准与真实 Chrome E2E 复现

- **环境与版本不变**：继续使用既有 Python 3.11 虚拟环境 `backend/.venv`（Pydantic v2）与前端既有依赖，阶段 6 **未新增任何 pip 或 npm 第三方依赖**，未引入网络客户端、模型推理框架或 GPU SDK。
- **五步统一门禁**（在仓库根目录执行，最终 HEAD 提交后复跑应保持 `git status --short` 为空）：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_tests.ps1
  ```
  阶段 6 完成后五步依次为：① `export_schemas.py` 导出 **242** 份 JSON Schema 且与仓库文件零 diff；② pytest 全量 **270 passed**（2 个既有 warning：Starlette `TestClient` 弃用提示、Pillow `Image.getdata` 弃用提示，0 skip / 0 xfail）；③ `tsc --noEmit` 0 错误；④ Node `test:core` **82 pass / 0 fail**；⑤ `vite build` 成功（主 chunk >500 kB 提示仍为既有 TD-010）。
  - 单独运行新增后端测试：`backend\.venv\Scripts\python.exe -m pytest backend\tests\test_stage6_t1_models.py backend\tests\test_stage6_t2_dsl.py backend\tests\test_stage6_t3_ai.py`（在 `backend` 目录下运行 `.venv\Scripts\python.exe -m pytest tests/test_stage6_t1_models.py tests/test_stage6_t2_dsl.py tests/test_stage6_t3_ai.py`）。
  - 注意：单独第一个跑 `pytest tests/test_schemas.py` 会触发 1A 既有初始化顺序循环导入（见 `tech-debt.md` TD-034）；全量门禁或先跑任一 `app.main` 测试均正常。
- **共享向量再生成（确定性）**：`backend\.venv\Scripts\python.exe backend\scripts\generate_stage6_vectors.py` 重新生成 `contracts/vectors/dsl_compiler_vectors.json`（27 条向量）；向量一致性由 pytest 与 Node `dslCompiler.test.ts` 直接读取同一 JSON 文件断言，不依赖 `run_tests.ps1` 自动生成。
- **纯 CPU 性能基准**：
  ```powershell
  .\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage6.py
  ```
  自动在 `%TEMP%` 建独立 `DVDS_HOME` 与项目库，测量 6 组指标并校验门槛（200 项混合编译+语义预检 mean<200ms、1000 项纯编译 mean<150ms、propose 服务调用 mean<300ms、Mock 256×256 PNG mean<50ms、DPAPI 加解密与配置 get/put 50 次、HTTP `TestClient` propose mean/p95），写入 `docs/stage-reports/6-benchmark-raw.json` 并在退出前关闭项目连接与日志文件句柄、删除临时根目录（`temp_root_removed=true`）。
- **真实 Chrome CDP E2E（单端口 8000 + 9333）**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\admin\Documents\2dvds\scripts\run_stage6_e2e.ps1
  ```
  脚本为纯 ASCII（兼容 Windows PowerShell 5.1），先执行 `npm run build`，再用 Pillow/fontTools 在 `%TEMP%\dvds_s6_e2e_<8hex>` 合成 WAV（48kHz 2.0s 440Hz 正弦）、PNG 图片与合成 TTF 字体（绝不复制系统字体），并对阶段 6 模型/配置/DPAPI/DSL/planner 共 12 个源文件做 AST 网络库与子进程导入/调用静态审计；随后启动 `scripts/start_app.ps1 -Port 8000 -DvdsHome <tmp>\dvds_home -NoBuildCheck` 与本机 Chrome（`--remote-debugging-port=9333` 独立 profile），运行 `scripts/stage6_e2e_cdp.mjs` 覆盖锁定方案 **I.1–I.8** 全流程（含 UI 新建项目、DPAPI 磁盘字节无密钥明文核验、Mock 文本/PNG 与 503 外部桩、未启用 503→启用→提案零写库→草稿撤销重做→手动保存落生成记录并核验、DSL 溢出/硬重叠/合法音频锚点与帧模式、外部桩提案 503、关开恢复与 UI 手动备份/恢复回退生成记录）。
  - 输出文件：`docs/stage-reports/6-e2e-raw.json`（含 `results`、`interactionAudit`（区分 `real_ui_mouse_keyboard_input` 与 `api_fixture_preset_disclosed`）、`uncaughtExceptions`、`consoleErrors` 和 runner 合并的 `cleanup` 字段）与截图目录 `docs/stage-reports/screenshots-6/`（≥10 张 PNG；全过时无 `99_e2e_failure.png`、无 `6-e2e-progress.json`）。
  - `finally` 清理：强制结束本次 8000/9333 监听与属于 `$tmp` 的 Chrome/python 进程，删除 `$tmp` 临时根，核对 `%LOCALAPPDATA%\2dvds` 最大修改时间与存在性前后不变、无残留 `ffmpeg/ffprobe` 进程，并把 cleanup 结果写回 raw JSON。
  - 不修改既有 `scripts/run_tests.ps1`、`scripts/run_stage5_e2e.ps1` 或 `scripts/stage5_e2e_cdp.mjs`；E2E 测试阶段 5 回归时可继续单独运行原阶段 5 脚本。

## 阶段 7 开发、测试、基准与真实 Chrome E2E 复现

### 1. 五步门禁（统一全量回归）
在仓库根目录执行（与阶段 1～6 同一入口，脚本零改动）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_tests.ps1
```

门禁依次覆盖：①Schema 生成/一致性测试（当前契约断言共 **258** 份）；②后端 pytest 全量（含阶段 7 T1/T2/T3 共 **72** 个测试函数及旧库 v6→v7 迁移回归）；③前端 `tsc --noEmit`；④前端纯模型 Node 测试（`test:core` 共 **89 pass / 0 fail**，自动发现 `frontend/src/**/__tests__/*.test.ts` 中的 `videoExportModel.test.ts` 7 个用例）；⑤Vite `npm run build` 生产构建。门禁会重导 `contracts/schemas/*.json`，正常应无 git diff 残留。

### 2. 阶段 7 定向测试与纯 CPU 基准

```powershell
# 阶段 7 后端三个测试文件定向复测（共 28 + 26 + 18 = 72 个测试函数）
Set-Location C:\Users\admin\Documents\2dvds\backend
.\.venv\Scripts\python.exe -m pytest tests\test_stage7_t1_storyboard_ffmpeg.py tests\test_stage7_t2_render_mix_export.py tests\test_stage7_t3_api.py -q
Set-Location ..

# 阶段 7 纯 CPU 性能与确定性基准（约 1~2 分钟，写 docs/stage-reports/7-benchmark-raw.json）
.\backend\.venv\Scripts\python.exe backend\scripts\benchmark_stage7.py
```

基准脚本在 `%TEMP%\dvds_bench7_*` 独立 `DVDS_HOME` 与项目中运行（不触碰本机 `%LOCALAPPDATA%\2dvds`），通过 `_ps_mod.SaveProjectRequest` 将测试项目帧率设为精确 24/1，使 2.0s 恰为 48 帧；强制 `video_encoder_mode='cpu'`（libx264）测量 1080p 光栅 100 帧 mean/p95、RGBA 字节数与 LRU 容量上限、20 次重复渲染 SHA256 一致性、960×540 48 帧真实导出 wall/fps/帧数/音视频时长、30s 4 轨 48kHz 混音耗时、50 镜头分镜保存/读取与 50 条历史查询延迟。所有门槛通过（`all_gates_passed=true`）且退出码为 0 才合格；脚本 `finally` 关闭日志 FileHandler 与所有 SQLite 连接并删除临时根（`cleanup.temp_root_removed=true`）。

### 3. 任意 Windows 机器配置完整 FFmpeg（导出与 E2E 前置）

导出不内置、不下载、不复制 FFmpeg 二进制（外部 gyan essentials 等为 **GPLv3** 许可，本软件只引用用户本机已有的可执行文件路径，严禁打包或分发其二进制；「只引用路径」同时适用于 `ffmpeg.exe` 与同目录的可选 `ffprobe.exe`——有 `ffprobe` 可作补充，无 `ffprobe` 自动使用内置 MP4 box 解析 + `ffmpeg -f null -` 全片解码双核验）。要求是可执行文件且 `ffmpeg -encoders` 列表包含 **`libx264`**（软件 H.264 编码兜底）；`include_audio=true` 时还需 FFmpeg 含 **`aac`** 音频编码器（若缺 `aac`，预检报 `FFMPEG_AAC_MISSING` 阻断，可在界面关闭「包含音频」导出纯视频）。

三种配置方式（优先级：界面已保存的 `app.db` 配置 / 显式请求 `ffmpeg_path` 参数 → `DVDS_FFMPEG_PATH` 环境变量 → `PATH`）：

1. **界面配置（推荐，持久化到当前用户 `%LOCALAPPDATA%\2dvds\app.db` 或自定义 `DVDS_HOME`）**：打开左导航第 5 项「视频制作 → FFmpeg 与编码器自检」，把本机 `ffmpeg.exe` 完整路径粘贴到路径输入框（如 `C:\Tools\ffmpeg\bin\ffmpeg.exe`），点「保存配置」保存路径，再点「保存并运行自检」真实跑 `-version`、编码器/解码器列表和 4 种编码器 1 帧试编码。
2. **环境变量**：在当前用户环境变量或启动终端中设置 `DVDS_FFMPEG_PATH=C:\Tools\ffmpeg\bin\ffmpeg.exe`（无需重启机器，重开应用生效）。E2E runner 查找测试 FFmpeg 时还会优先读取 **`DVDS_TEST_FFMPEG_PATH`**（仅供测试脚本定位用，普通运行软件用 `DVDS_FFMPEG_PATH`）。
3. **PATH**：把 `ffmpeg.exe` 所在目录加入系统或用户 `PATH`；「FFmpeg 与编码器自检」页的候选下拉（`GET /api/v1/system/ffmpeg-candidates`）会列出 `app_settings`、`env:DVDS_FFMPEG_PATH`、`PATH` 与用户指定目录来源的候选路径供选择（候选只列出、不自动保存或执行）。

注意：部分工具链自带的精简 `ffmpeg`（如 `--disable-everything` 构建或只有解码无编码器的版本）虽然能播放/转码特定格式，但不含 `libx264`，会在自检或预检阶段报不可用。请使用完整发行版（例如 gyan.dev `release-full` 或 `essentials` 含 `libx264`/`aac` 的构建），软件不会把仅含解码器的精简二进制误报为可用。

### 4. 阶段 7 真实 Chrome CDP E2E 复现

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_stage7_e2e.ps1
```

- runner `scripts/run_stage7_e2e.ps1` 为**纯 ASCII**（0 非 ASCII 字节，Windows PowerShell 5.1 兼容）。流程：定位含 `libx264` 的真实 FFmpeg（找不到直接报错退出，绝不伪造）→ `npm run build` → 记录 `%LOCALAPPDATA%\2dvds` 文件数与最大修改时间 → 在 `%TEMP%\dvds_s7_e2e_<8hex>` 下生成 2 段 WAV（440Hz/660Hz 48kHz 3s）、3 张不同颜色 PNG（背景深蓝/红道具/蓝道具）与 fontTools 合成 TTF（绝不复制系统字体）及分镜/时间轴夹具 JSON → 启动隔离 `start_app.ps1 -Port 8000 -DvdsHome <tmp>\dvds_home -NoBuildCheck` 与本机 Chrome（`--remote-debugging-port=9333` 独立 profile）。
- `scripts/stage7_e2e_cdp.mjs` 覆盖锁定方案 **I0–I.8**：无项目真实工作台与 FFmpeg 面板（I0）→ 真实 4 编码器自检表与 CPU 模式 `libx264` 决策（I.1）→ UI 新建项目验 `db_schema_version=7` + API 预置夹具（已用 `markFixture` 显式披露）后 UI 关开（I.2）→ UI 分镜增删/改时长入点/上下移/保存 revision=1/整片时间轴点击游标与局部预览画布（I.3）→ UI 预检 105 帧 640×360 与真实 libx264 导出、UI 核验和外部 Python MP4 box + FFmpeg `-xerror` 全片解码复核（I.4）→ `EXPORT_DIR_FORBIDDEN` 与 `EXPORT_OUTPUT_EXISTS` 负向预检阻断（I.5）→ 1080p 导出中关闭项目 409 `EXPORT_JOB_RUNNING` 保护弹窗、取消无 `.part.mp4` 残留、再关闭成功（I.6）→ 重开恢复、UI 手动备份、备份后改分镜并新增导出记录、UI 恢复备份 + SQLite 只读核对账本回滚并再次 UI 关开验证（I.7）→ `uncaughtExceptions=0`、`consoleErrors=0`、交互审计计数与截图数量门槛（I.8）。
- 输出：`docs/stage-reports/7-e2e-raw.json` 与 `docs/stage-reports/screenshots-7/`（≥16 张成功截图，预期 23 张）。成功时 runner `finally` 强制清理测试 Chrome/后端进程与 `$tmp` 整个临时根（含测试产出的 MP4 与 WAV，磁盘核验事实已先写入 `boundaryFacts.exportedFile`），删除 `99_e2e_failure.png` 与 `e2e_progress.json`，并核对 8000/9333 无监听、无残留 `ffmpeg/ffprobe` 进程、`%LOCALAPPDATA%\2dvds` 未变，把 `cleanup` 合并进 raw JSON 且 `allPassed` 同步受 cleanup 结果约束。
- 保护纪律：不运行、不修改 `run_stage5_e2e.ps1` / `stage5_e2e_cdp.mjs` / `run_stage6_e2e.ps1` / `stage6_e2e_cdp.mjs`；绝不覆盖 `screenshots-5/` 与 `screenshots-6/`。
