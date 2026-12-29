# 2dvds 单端口生产启动脚本（1B）：单进程同时服务前端构建产物与 /api
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8000,
    [string]$DvdsHome = "",
    [switch]$NoBuildCheck
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $repoRoot "backend"
$pythonExe = Join-Path $backendDir ".venv\Scripts\python.exe"
$distIndex = Join-Path $repoRoot "frontend\dist\index.html"

if (-not (Test-Path -LiteralPath $pythonExe)) {
    Write-Error "未找到后端虚拟环境 Python：$pythonExe。请先按《Windows 跨机部署指南》执行首次手动建环境命令，或运行 scripts/setup_windows.ps1。"
    exit 1
}
if (-not $NoBuildCheck -and -not (Test-Path -LiteralPath $distIndex)) {
    Write-Host "未找到前端构建产物 frontend/dist/index.html，正在执行 npm run build ..."
    Push-Location (Join-Path $repoRoot "frontend")
    try { npm run build; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } } finally { Pop-Location }
}
if ($DvdsHome -ne "") {
    $env:DVDS_HOME = $DvdsHome
    Write-Host "使用自定义 DVDS_HOME：$DvdsHome"
}
Write-Host "启动 2dvds 单端口服务：http://${HostAddress}:$Port （Ctrl+C 停止服务）"
Set-Location $backendDir
& $pythonExe -m uvicorn app.main:app --host $HostAddress --port $Port
exit $LASTEXITCODE
