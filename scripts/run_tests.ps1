# 阶段 1A-1～1A-4 一键验收脚本：任何一步失败即非零退出
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到后端虚拟环境 Python：$python"
}

Write-Host "=== [1/5] 导出 Schema 与向量一致性检查 ==="
& $python (Join-Path $repoRoot "backend\scripts\export_schemas.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [2/5] 后端 pytest ==="
Push-Location (Join-Path $repoRoot "backend")
try {
    & $python -m pytest
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Push-Location (Join-Path $repoRoot "frontend")
try {
    Write-Host "=== [3/5] 前端 TypeScript 类型检查 ==="
    npm run typecheck
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "=== [4/5] 前端纯内核与客户端 Node 测试 ==="
    npm run test:core
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "=== [5/5] 前端 Vite 生产构建验证 ==="
    npm run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "阶段 1A（1A-1～1A-4）全部统一回归验收通过。"
exit 0
