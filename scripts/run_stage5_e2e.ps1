# Stage 5 real Chrome (CDP) + single-port 8000 E2E runner (I.1 - I.6).
# Pure ASCII so Windows PowerShell 5.1 parses without BOM issues.
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$frontendDir = Join-Path $repo 'frontend'
$tmp = Join-Path $env:TEMP ('dvds_s5_e2e_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$assetsDir = Join-Path $tmp 'input_assets'
New-Item -ItemType Directory -Path $assetsDir -Force | Out-Null
$shotDir = Join-Path $repo 'docs\stage-reports\screenshots-5'
New-Item -ItemType Directory -Path $shotDir -Force | Out-Null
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

# Synthesize test WAV (non-silent 48kHz stereo 3s), copy real MP3 read-only to temp, synth TTF & PNGs, AST external-process audit
$env:ASSETS_DIR = $assetsDir
$env:FACTS_OUT = (Join-Path $tmp 'preflight_facts.json')
$env:REPO_ROOT_AUDIT = $repo
$env:E2E_REPO_ROOT = $repo
@'
import ast, hashlib, json, math, os, shutil, struct, wave
from pathlib import Path
from PIL import Image
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

assets = Path(os.environ['ASSETS_DIR'])
assets.mkdir(parents=True, exist_ok=True)

# 1) WAV 48kHz stereo 16-bit 3.0s non-silent 440Hz sine
sr, ch, dur_s = 48000, 2, 3.0
n = int(sr * dur_s)
wav_path = assets / 'tone_wav.wav'
with wave.open(str(wav_path), 'wb') as wf:
    wf.setnchannels(ch); wf.setsampwidth(2); wf.setframerate(sr)
    buf = bytearray()
    for i in range(n):
        v = int(math.sin(2 * math.pi * 440 * i / sr) * 26000)
        buf.extend(struct.pack('<h', v))
        buf.extend(struct.pack('<h', int(v * 0.8)))
    wf.writeframes(bytes(buf))

# 2) Locate real human voice MP3 under user Documents read-only and copy into temp dir
doc_root = Path(os.environ['USERPROFILE']) / 'Documents'
cands = []
if doc_root.is_dir():
    for mp in doc_root.rglob('*.mp3'):
        try:
            sz = mp.stat().st_size
            if not (8000 <= sz <= 30_000_000):
                continue
            with open(mp, 'rb') as f:
                head = f.read(64)
            if head[:3] == b'ID3' or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
                score = 0
                if '\u6d41\u8424' in str(mp): score += 10
                if '\u5b8c\u5168\u71c3\u70e7' in mp.name: score += 20
                cands.append((score, mp))
        except Exception:
            pass
cands.sort(key=lambda x: -x[0])
mp3_info = None
if cands:
    src_mp3 = cands[0][1]
    raw = src_mp3.read_bytes()
    dst_mp3 = assets / 'real_voice.mp3'
    dst_mp3.write_bytes(raw)
    mp3_info = {
        'source_path': str(src_mp3),
        'source_filename': src_mp3.name,
        'size_bytes': len(raw),
        'sha256_before': hashlib.sha256(raw).hexdigest(),
        'dst_filename': 'real_voice.mp3',
    }

# 3) PNG fixtures for character body/mouth/prop
Image.new('RGBA', (100, 100), (180, 120, 90, 255)).save(assets / 'body.png', format='PNG')
Image.new('RGBA', (40, 20), (220, 40, 40, 255)).save(assets / 'ma.png', format='PNG')
Image.new('RGBA', (40, 20), (40, 200, 60, 255)).save(assets / 'mo.png', format='PNG')
Image.new('RGBA', (40, 20), (60, 90, 220, 255)).save(assets / 'mrest.png', format='PNG')
Image.new('RGBA', (60, 60), (90, 150, 210, 255)).save(assets / 'prop.png', format='PNG')

# 4) Synthetic TTF via fontTools (never copy system fonts)
cps = sorted(set(range(0x20, 0x7F)) | set(range(0x4E00, 0xA000)) | {0x00B7, 0xFF0C, 0x3002})
chars = {chr(c): (1000 if c >= 0x2E80 else 620) for c in cps}
glyph_order = ['.notdef'] + [f'g{i}' for i in range(len(chars))]
glyphs = {'.notdef': TTGlyphPen(None).glyph()}
metrics = {'.notdef': (600, 0)}
cmap = {}
for i, (ch_c, adv) in enumerate(chars.items()):
    gname = glyph_order[i + 1]
    cmap[ord(ch_c)] = gname
    pen = TTGlyphPen(None)
    w = int(adv * 0.7)
    pen.moveTo((30, 0)); pen.lineTo((30, 700)); pen.lineTo((w, 700)); pen.lineTo((w, 0)); pen.closePath()
    glyphs[gname] = pen.glyph()
    metrics[gname] = (int(adv), 0)
fb = FontBuilder(1000)
fb.setupGlyphOrder(glyph_order); fb.setupGlyf(glyphs); fb.setupCharacterMap(cmap)
fb.setupHorizontalMetrics(metrics); fb.setupHorizontalHeader(ascent=820, descent=-200)
fb.setupOS2(sTypoAscender=820, sTypoDescender=-200, usWinAscent=820, usWinDescent=200)
fb.setupNameTable({'familyName': 'DVDS S5 E2E Synth', 'styleName': 'Regular', 'psName': 'DVDS-S5-E2E-Synth', 'fullName': 'DVDS S5 E2E Synth Regular'})
fb.save(str(assets / 'synth_e2e.ttf'))

# 5) Static AST audit: backend audio modules never spawn external processes or call shell
repo = Path(os.environ.get('REPO_ROOT_AUDIT') or Path.cwd())
audit_targets = [
    'backend/app/core/audio_inspect.py',
    'backend/app/core/audio_timeline.py',
    'backend/app/core/audio_adapters.py',
    'backend/app/services/audio_service.py',
    'backend/app/api/v1/audio.py',
    'backend/app/api/v1/audio_adapters.py',
]
bad_calls = []
for rel in audit_targets:
    tree = ast.parse((repo / rel).read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else '')
            if name in ('run', 'Popen', 'call', 'check_output', 'system', 'popen', 'spawn'):
                bad_calls.append({'file': rel, 'func': name, 'line': node.lineno})
ffmpeg_on_path = shutil.which('ffmpeg') is not None
ffprobe_on_path = shutil.which('ffprobe') is not None

facts = {
    'wav_path': str(wav_path),
    'mp3': mp3_info,
    'mp3_available': mp3_info is not None,
    'ast_no_external_process_calls_ok': len(bad_calls) == 0,
    'ast_bad_calls': bad_calls,
    'system_path_ffmpeg_present': ffmpeg_on_path,
    'system_path_ffprobe_present': ffprobe_on_path,
}
Path(os.environ['FACTS_OUT']).write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding='utf-8')
print('S5 E2E fixtures prepared; mp3_available=', facts['mp3_available'], 'ast_ok=', facts['ast_no_external_process_calls_ok'])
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
$srcMp3Unmodified = $false
try {
    $appProc = Start-Process -FilePath 'powershell' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $repo 'scripts\start_app.ps1'), '-Port', '8000', '-DvdsHome', (Join-Path $tmp 'dvds_home'), '-NoBuildCheck') -PassThru -WindowStyle Hidden -RedirectStandardOutput $appOut -RedirectStandardError $appErr

    $chromeExe = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
    if (-not (Test-Path -LiteralPath $chromeExe)) {
        $alt = 'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe'
        if (Test-Path -LiteralPath $alt) { $chromeExe = $alt } else { throw 'Google Chrome not found in standard paths' }
    }
    $chromeArgs = @(
        '--remote-debugging-port=9333',
        ('--user-data-dir=' + (Join-Path $tmp 'chrome_profile')),
        '--no-first-run', '--no-default-browser-check', '--remote-allow-origins=*',
        '--autoplay-policy=no-user-gesture-required',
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
        Write-Host 'APP SERVER FAILED TO BECOME READY'
        if (Test-Path $appOut) { Get-Content $appOut -Tail 30 }
        if (Test-Path $appErr) { Get-Content $appErr -Tail 30 }
        throw 'app server not ready'
    }

    $env:APP_PORT = '8000'
    $env:CDP_PORT = '9333'
    $env:E2E_TMP = $tmp
    $env:E2E_PROJ_DIR = $projDir
    $env:E2E_SHOT_DIR = $shotDir
    $env:E2E_ASSETS_DIR = $assetsDir
    $env:E2E_PYTHON = $py

    & node (Join-Path $repo 'scripts\stage5_e2e_cdp.mjs')
    $exitCode = $LASTEXITCODE
} catch {
    $runErrorText = [string]$_
    Write-Host "RUNNER EXCEPTION: $_"
} finally {
    $rawOut = Join-Path $repo 'docs\stage-reports\5-e2e-raw.json'
    $rawJson = Join-Path $tmp 'e2e_results.json'
    $factsFile = Join-Path $tmp 'preflight_facts.json'
    $srcMp3Unmodified = $false
    if (Test-Path $factsFile) {
        $factsObj = Get-Content $factsFile -Raw -Encoding utf8 | ConvertFrom-Json
        if ($factsObj.mp3 -and $factsObj.mp3.source_path -and (Test-Path -LiteralPath $factsObj.mp3.source_path)) {
            $hashNow = (Get-FileHash -LiteralPath $factsObj.mp3.source_path -Algorithm SHA256).Hash.ToLower()
            $srcMp3Unmodified = ($hashNow -eq $factsObj.mp3.sha256_before)
        }
    }
    if (Test-Path $rawJson) {
        Copy-Item -Force $rawJson $rawOut
    } elseif (Test-Path (Join-Path $tmp 'e2e_progress.json')) {
        Copy-Item -Force (Join-Path $tmp 'e2e_progress.json') (Join-Path $repo 'docs\stage-reports\5-e2e-progress.json')
    }
    if ($exitCode -ne 0) {
        if (Test-Path $appOut) { Write-Host "--- APP OUT TAIL ---"; Get-Content $appOut -Tail 25 }
        if (Test-Path $appErr) { Write-Host "--- APP ERR TAIL ---"; Get-Content $appErr -Tail 20 }
        Write-Host 'FAILURE SCREENSHOT RETAINED (if written): docs/stage-reports/screenshots-5/99_e2e_failure.png'
    } else {
        Remove-Item -LiteralPath (Join-Path $repo 'docs\stage-reports\5-e2e-progress.json') -Force -ErrorAction SilentlyContinue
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
    Write-Host "CLEANUP tmp_exists=$tmpExists localappdata_2dvds=$la2dvds la_untouched=$laUntouched port8000=$p8000 port9333=$p9333 leftover_test_procs=$leftoverTestProcs source_mp3_unmodified=$srcMp3Unmodified"

    if (Test-Path $rawOut) {
        $env:CLEANUP_META = (@{
            temp_root = $tmp
            temp_root_removed = (-not $tmpExists)
            port_8000_listening_after = ($p8000 -gt 0)
            port_9333_listening_after = ($p9333 -gt 0)
            localappdata_2dvds_exists_after = $la2dvds
            localappdata_2dvds_untouched = $laUntouched
            leftover_test_processes_after = $leftoverTestProcs
            source_mp3_readonly_unmodified = $srcMp3Unmodified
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
