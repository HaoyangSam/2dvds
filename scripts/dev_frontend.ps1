# 开发模式前端（Vite dev server，5173 端口，代理 /api 到 DVDS_BACKEND_ORIGIN）
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $repoRoot "frontend")
if (-not (Test-Path -LiteralPath "node_modules")) {
    Write-Host "首次运行，正在 npm ci ..."
    npm ci
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
if (-not $env:DVDS_BACKEND_ORIGIN) { $env:DVDS_BACKEND_ORIGIN = "http://127.0.0.1:8765" }
npm run dev
exit $LASTEXITCODE
