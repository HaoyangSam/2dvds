# 开发模式后端（仅 API，热重载；默认 8765 端口，配合 Vite 代理）
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8765,
    [string]$DvdsHome = ""
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $repoRoot "backend"
$pythonExe = Join-Path $backendDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) { Write-Error "未找到 $pythonExe"; exit 1 }
if ($DvdsHome -ne "") { $env:DVDS_HOME = $DvdsHome }
Set-Location $backendDir
& $pythonExe -m uvicorn app.main:app --host $HostAddress --port $Port --reload
exit $LASTEXITCODE
