# Stage 6 real Chrome (CDP) + single-port 8000 E2E runner (I.1 - I.8).
# Pure ASCII so Windows PowerShell 5.1 parses without BOM issues.
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$frontendDir = Join-Path $repo 'frontend'
$tmp = Join-Path $env:TEMP ('dvds_s6_e2e_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$assetsDir = Join-Path $tmp 'input_assets'
$dvdsHome = Join-Path $tmp 'dvds_home'
New-Item -ItemType Directory -Path $assetsDir -Force | Out-Null
$shotDir = Join-Path $repo 'docs\stage-reports\screenshots-6'
New-Item -ItemType Directory -Path $shotDir -Force | Out-Null
Get-ChildItem -LiteralPath $shotDir -Filter '*.png' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
$projDir = Join-Path $tmp 'proj_main'
$py = Join-Path $repo 'backend\.venv\Scripts\python.exe'

$laPath = Join-Path $env:LOCALAPPDATA '2dvds'
$laBeforeMax = 0
if (Test-Path $laPath) {
    $laBeforeMax = (Get-ChildItem -LiteralPath $laPath -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property LastWriteTimeUtc -Maximum).Maximum.Ticks
}

& cmd.exe /d /c "cd /d `"$frontendDir`" && npm run build"
$buildExit = $LASTEXITCODE
if ($buildExit -ne 0) {
    Write-Host "FRONTEND BUILD FAILED exit=$buildExit"
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    exit $buildExit
}
$distIndexMtime = (Get-Item (Join-Path $repo 'frontend\dist\index.html')).LastWriteTimeUtc.ToString('o')
$gitHead = (& git -C $repo rev-parse HEAD 2>$null)
$gitBranch = (& git -C $repo rev-parse --abbrev-ref HEAD 2>$null)

$env:ASSETS_DIR = $assetsDir
$env:FACTS_OUT = (Join-Path $tmp 'preflight_facts.json')
$env:REPO_ROOT_AUDIT = $repo
$env:E2E_REPO_ROOT = $repo
@'
import ast, json, math, os, shutil, struct, sys, wave
from pathlib import Path
from PIL import Image

assets = Path(os.environ['ASSETS_DIR'])
assets.mkdir(parents=True, exist_ok=True)

sr, ch, dur_s = 48000, 1, 2.0
n = int(sr * dur_s)
wav_path = assets / 'tone_wav.wav'
with wave.open(str(wav_path), 'wb') as wf:
    wf.setnchannels(ch); wf.setsampwidth(2); wf.setframerate(sr)
    buf = bytearray()
    for i in range(n):
        v = int(math.sin(2 * math.pi * 440 * i / sr) * 24000)
        buf.extend(struct.pack('<h', v))
    wf.writeframes(bytes(buf))

Image.new('RGBA', (120, 120), (180, 120, 90, 255)).save(assets / 'body.png', format='PNG')
Image.new('RGBA', (40, 20), (220, 40, 40, 255)).save(assets / 'mouth.png', format='PNG')
Image.new('RGBA', (60, 60), (90, 150, 210, 255)).save(assets / 'prop.png', format='PNG')

repo = Path(os.environ['REPO_ROOT_AUDIT'])
sys.path.insert(0, str(repo / 'backend'))
sys.path.insert(0, str(repo / 'backend' / 'tests'))
from test_stage4_api import _synth_ttf
ttf_path = Path(_synth_ttf(assets / 's6_synth.ttf'))

audit_files = [
    'backend/app/core/dpapi.py',
    'backend/app/core/dsl_compiler.py',
    'backend/app/core/mock_dsl_planner.py',
    'backend/app/services/model_config_service.py',
    'backend/app/services/ai_timeline_service.py',
    'backend/app/api/v1/model_adapters.py',
    'backend/app/api/v1/ai_timeline.py',
]
audit_files += sorted(str(p.relative_to(repo)).replace('\\', '/') for p in (repo / 'backend/app/adapters/model').glob('*.py'))
net_roots = {'requests', 'httpx', 'aiohttp', 'urllib', 'http.client', 'socket', 'websockets', 'websocket', 'urllib.request'}
bad_imports = []
bad_calls = []
for rel in audit_files:
    tree = ast.parse((repo / rel).read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split('.')[0] in {r.split('.')[0] for r in net_roots} or a.name in net_roots:
                    bad_imports.append({'file': rel, 'module': a.name, 'line': node.lineno})
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            if mod.split('.')[0] in {r.split('.')[0] for r in net_roots}:
                bad_imports.append({'file': rel, 'module': mod, 'line': node.lineno})
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else '')
            if name in ('run', 'Popen', 'check_output', 'system', 'popen', 'spawn', 'spawnSync', 'execSync'):
                bad_calls.append({'file': rel, 'func': name, 'line': node.lineno})

facts = {
    'wav_path': str(wav_path),
    'font_path': str(ttf_path),
    'body_png': str(assets / 'body.png'),
    'mouth_png': str(assets / 'mouth.png'),
    'prop_png': str(assets / 'prop.png'),
    'ast_files_count': len(audit_files),
    'ast_no_network_or_subprocess_ok': len(bad_imports) == 0 and len(bad_calls) == 0,
    'ast_bad_imports': bad_imports,
    'ast_bad_calls': bad_calls,
    'ffmpeg_on_path': shutil.which('ffmpeg') is not None,
}
Path(os.environ['FACTS_OUT']).write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding='utf-8')
print('S6 E2E fixtures prepared; ast_ok=', facts['ast_no_network_or_subprocess_ok'], 'files=', len(audit_files))
'@ | & $py -X utf8 -
if ($LASTEXITCODE -ne 0) { Write-Host 'FIXTURE SYNTH FAILED'; Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue; exit 2 }

$prePorts = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 8000, 9333 }
foreach ($p in $prePorts) { Stop-Process -Id $p.OwningProcess -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 800

$appProc = $null
$chromeProc = $null
$exitCode = 1
$appOut = Join-Path $tmp 'app.out.log'
$appErr = Join-Path $tmp 'app.err.log'
$runErrorText = ''
try {
    $appProc = Start-Process -FilePath 'powershell' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $repo 'scripts\start_app.ps1'), '-Port', '8000', '-DvdsHome', $dvdsHome, '-NoBuildCheck') -PassThru -WindowStyle Hidden -RedirectStandardOutput $appOut -RedirectStandardError $appErr

    $chromeExe = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
    if (-not (Test-Path -LiteralPath $chromeExe)) {
        $alt = 'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe'
        if (Test-Path -LiteralPath $alt) { $chromeExe = $alt } else { throw 'Google Chrome not found in standard paths' }
    }
    $chromeArgs = @(
        '--remote-debugging-port=9333',
        ('--user-data-dir=' + (Join-Path $tmp 'chrome_profile')),
        '--no-first-run', '--no-default-browser-check', '--remote-allow-origins=*',
        '--disable-features=Translate', '--disable-backgrounding-occluded-windows',
        '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
        '--window-size=1700,1050', '--window-position=0,0',
        'http://127.0.0.1:8000/#home'
    )
    $chromeProc = Start-Process -FilePath $chromeExe -ArgumentList $chromeArgs -PassThru

    $ready = $false
    for ($i = 0; $i -lt 80; $i++) {
        try {
            $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 2
            if ($r.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
        Start-Sleep -Milliseconds 400
    }
    if (-not $ready) {
        if (Test-Path $appOut) { Get-Content $appOut -Tail 30 }
        if (Test-Path $appErr) { Get-Content $appErr -Tail 30 }
        throw 'app server not ready'
    }

    $env:APP_PORT = '8000'
    $env:CDP_PORT = '9333'
    $env:E2E_TMP = $tmp
    $env:E2E_PROJ_DIR = $projDir
    $env:E2E_DVDS_HOME = $dvdsHome
    $env:E2E_SHOT_DIR = $shotDir
    $env:E2E_ASSETS_DIR = $assetsDir
    $env:E2E_PYTHON = $py

    & node (Join-Path $repo 'scripts\stage6_e2e_cdp.mjs')
    $exitCode = $LASTEXITCODE
} catch {
    $runErrorText = [string]$_
    Write-Host "RUNNER EXCEPTION: $_"
} finally {
    $rawOut = Join-Path $repo 'docs\stage-reports\6-e2e-raw.json'
    $rawJson = Join-Path $tmp 'e2e_results.json'
    if (Test-Path $rawJson) {
        Copy-Item -Force $rawJson $rawOut
    } elseif (Test-Path (Join-Path $tmp 'e2e_progress.json')) {
        Copy-Item -Force (Join-Path $tmp 'e2e_progress.json') (Join-Path $repo 'docs\stage-reports\6-e2e-progress.json')
    }
    if ($exitCode -ne 0) {
        if (Test-Path $appOut) { Write-Host "--- APP OUT TAIL ---"; Get-Content $appOut -Tail 25 }
        if (Test-Path $appErr) { Write-Host "--- APP ERR TAIL ---"; Get-Content $appErr -Tail 20 }
        Write-Host 'FAILURE SCREENSHOT RETAINED (if written): docs/stage-reports/screenshots-6/99_e2e_failure.png'
    } else {
        Remove-Item -LiteralPath (Join-Path $repo 'docs\stage-reports\6-e2e-progress.json') -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $shotDir '99_e2e_failure.png') -Force -ErrorAction SilentlyContinue
    }

    $ports = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 8000, 9333 }
    foreach ($p in $ports) { Stop-Process -Id $p.OwningProcess -Force -ErrorAction SilentlyContinue }
    if ($chromeProc) { Stop-Process -Id $chromeProc.Id -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*$tmp*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($appProc) { Stop-Process -Id $appProc.Id -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*start_app*" -or $_.CommandLine -like "*$tmp*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    $leftoverTestProcs = (Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*$tmp*" -and $_.Name -in @('chrome.exe','python.exe','node.exe') } | Measure-Object).Count
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue

    $p8000 = (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count
    $p9333 = (Get-NetTCPConnection -LocalPort 9333 -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count
    $tmpExists = Test-Path $tmp
    $la2dvds = Test-Path $laPath
    $laAfterMax = 0
    if ($la2dvds) {
        $laAfterMax = (Get-ChildItem -LiteralPath $laPath -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property LastWriteTimeUtc -Maximum).Maximum.Ticks
    }
    $laUntouched = ($la2dvds -eq (Test-Path $laPath)) -and ($laAfterMax -eq $laBeforeMax)
    $ffNow = (Get-Process -Name 'ffmpeg','ffprobe' -ErrorAction SilentlyContinue | Measure-Object).Count
    $failShotExists = Test-Path (Join-Path $shotDir '99_e2e_failure.png')
    Write-Host "CLEANUP tmp_exists=$tmpExists localappdata_2dvds_untouched=$laUntouched port8000=$p8000 port9333=$p9333 leftover_test_procs=$leftoverTestProcs"

    if (Test-Path $rawOut) {
        $env:CLEANUP_META = (@{
            temp_root = $tmp
            temp_root_removed = (-not $tmpExists)
            port_8000_listening_after = ($p8000 -gt 0)
            port_9333_listening_after = ($p9333 -gt 0)
            localappdata_2dvds_exists_after = $la2dvds
            localappdata_2dvds_untouched = $laUntouched
            leftover_test_processes_after = $leftoverTestProcs
            ffmpeg_or_ffprobe_running_after = ($ffNow -gt 0)
            failure_screenshot_exists = $failShotExists
            dist_index_mtime_utc = $distIndexMtime
            git_head_before_run = $gitHead
            git_branch = $gitBranch
            runner_exit_code = $exitCode
            runner_error = $runErrorText
        } | ConvertTo-Json -Compress)
        $env:RAW_JSON_PATH = $rawOut
        @'
import json, os
p = os.environ['RAW_JSON_PATH']
with open(p, 'r', encoding='utf-8') as f:
    d = json.load(f)
d['cleanup'] = json.loads(os.environ['CLEANUP_META'])
with open(p, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(d, f, ensure_ascii=False, indent=2)
'@ | & $py -X utf8 -
    }
}
exit $exitCode
