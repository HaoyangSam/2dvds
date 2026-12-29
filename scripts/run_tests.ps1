# 阶段 1A-1 一键验收脚本：任何一步失败即非零退出
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到后端虚拟环境 Python：$python"
}

Write-Host "=== [1/4] 导出 Schema 与向量一致性检查 ==="
& $python (Join-Path $repoRoot "backend\scripts\export_schemas.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [2/4] 后端 pytest ==="
Push-Location (Join-Path $repoRoot "backend")
try {
    & $python -m pytest
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [3/4] 前端 TypeScript 类型检查 ==="
Push-Location (Join-Path $repoRoot "frontend")
try {
    npm run typecheck
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "=== [4/4] 前端纯内核 Node 测试（共享向量） ==="
    npm run test:core
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "全部底层回归验收测试通过（含 1A-1 与 1A-2）。"
exit 0
