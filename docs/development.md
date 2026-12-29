# 开发环境与测试指南

## 已固定的运行时与依赖版本

- Python：`3.11.18`（虚拟环境 `backend/.venv`）。选用 3.11 的原因：后续音频处理依赖 `librosa` 间接使用 `numba` 与 `audioop`，Python 3.13/3.14 移除了 `audioop` 且 `numba` 支持滞后，3.11 在当前生态最稳妥。
- 直接 Python 依赖 pin 见 `backend/requirements.txt`，完整传递依赖锁定见 `backend/requirements-lock.txt`（如 `pydantic==2.14.4`、`starlette==1.11.2`、`fastapi==0.170.1`、`uvicorn==0.58.0`、`pytest==9.2.0`、`httpx==0.29.0`）。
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

## 本地启动前后端联调（1A-4）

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
