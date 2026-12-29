# 2dvds Windows 跨机引导脚本（用户显式运行才建环境/安装依赖）
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -DryRun   # 只预检并打印将执行的操作，不写文件、不建环境
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1            # 首次完整建环境 + 装依赖 + 构建前端
param(
    [switch]$DryRun,
    [string]$PythonVersion = "3.11",
    [string]$PythonExe = ""
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $repoRoot "backend"
$frontendDir = Join-Path $repoRoot "frontend"
$venvDir = Join-Path $backendDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"

# 在局部关闭 Stop 策略以捕获原生命令的 stderr 文本，避免 PS 5.1 把探测命令 stderr 当成致命 NativeCommandError
function Test-PythonCandidate([string]$exePath) {
    if (-not $exePath -or -not (Test-Path -LiteralPath $exePath)) { return $null }
    $ErrorActionPreference = "SilentlyContinue"
    $ver = (& $exePath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null)
    if ($LASTEXITCODE -eq 0 -and ($ver -eq "3.11" -or $ver -eq "3.12")) { return $exePath }
    return $null
}

function Find-PythonInterpreter {
    # 1. 用户显式指定 -PythonExe
    if ($PythonExe -ne "") {
        $r = Test-PythonCandidate $PythonExe
        if ($r) { return $r }
        throw "-PythonExe 指定的解释器不是可用 Python 3.11/3.12：$PythonExe"
    }
    # 2. 仓库已有 backend/.venv（增量重装场景直接复用）
    if (Test-Path -LiteralPath $venvPython) {
        $r = Test-PythonCandidate $venvPython
        if ($r) { return $r }
    }
    # 3. uv 已安装的 Python 3.11/3.12（不自动下载，仅查找本机已有解释器）
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) {
        $ErrorActionPreference = "SilentlyContinue"
        foreach ($v in @($PythonVersion, "3.12")) {
            $p = (& uv python find $v 2>$null)
            if ($LASTEXITCODE -eq 0 -and $p) {
                $r = Test-PythonCandidate $p.Trim()
                if ($r) { return $r }
            }
        }
    }
    # 4. Python Launcher py.exe（捕获 stderr 防 NativeCommandError）
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $ErrorActionPreference = "SilentlyContinue"
        foreach ($v in @($PythonVersion, "3.12")) {
            $p = (& py "-$v" -c "import sys; print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $p) {
                $r = Test-PythonCandidate $p.Trim()
                if ($r) { return $r }
            }
        }
    }
    # 5. PATH 中的 python.exe（排除 WindowsApps 商店空壳占位）
    $pCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pCmd -and $pCmd.Source -notlike "*WindowsApps*") {
        $r = Test-PythonCandidate $pCmd.Source
        if ($r) { return $r }
    }
    return $null
}

Write-Host "=== 2dvds Windows 环境引导（支持 Python 3.11 / 3.12 64 位）==="
$basePython = Find-PythonInterpreter
if (-not $basePython -and -not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "未找到可用的 Python 3.11 或 3.12（支持 python.org 安装版、py 启动器或 uv 已安装解释器）。"
    Write-Host "安装方式任选其一："
    Write-Host "  A. 从 https://www.python.org/downloads/release/python-311900/ 安装 64 位 Python（勾选 Add python.exe to PATH）"
    Write-Host "  B. 或安装 uv 后执行 uv python install 3.11，然后重新运行本脚本"
    Write-Host "  C. 或显式指定 -PythonExe `"C:\path\to\python.exe`""
    exit 1
}

$nodeCmd = Get-Command npm -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    Write-Host "未找到 Node.js / npm。请安装 Node.js 20 或 22 LTS（https://nodejs.org/）。"
    exit 1
}

if (Test-Path -LiteralPath $venvPython) {
    $createStep = "复用已存在的后端虚拟环境 $venvDir（如需全新重建请先删除该目录）"
} elseif ($basePython) {
    $createStep = "创建后端虚拟环境 $venvDir（命令：`"$basePython`" -m venv `"$venvDir`"）"
} else {
    $createStep = "创建后端虚拟环境 $venvDir"
}
$plan = @(
    $createStep,
    "安装 Python 依赖：优先 backend\requirements-lock.txt（无锁文件则 requirements.txt）",
    "前端安装依赖：npm ci（使用 frontend\package-lock.json）",
    "前端生产构建：npm run build（生成 frontend\dist）"
)
Write-Host "将执行以下步骤："
$plan | ForEach-Object { Write-Host "  - $_" }
if ($DryRun) {
    Write-Host "[DryRun] 预检完成，未创建虚拟环境、未安装依赖、未修改任何文件。"
    exit 0
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    & $basePython -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { Write-Error "venv 创建失败"; exit $LASTEXITCODE }
}
$ErrorActionPreference = "Stop"
$lockReq = Join-Path $backendDir "requirements-lock.txt"
& $venvPython -m pip install --upgrade pip
if (Test-Path -LiteralPath $lockReq) { & $venvPython -m pip install -r $lockReq } else { & $venvPython -m pip install -r (Join-Path $backendDir "requirements.txt") }
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Push-Location $frontendDir
try {
    npm ci
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally { Pop-Location }

Write-Host "环境准备完成！执行 scripts\start_app.ps1 后浏览器访问 http://127.0.0.1:8000"
