# Stage 4 real Chrome (CDP) + single-port 8000 E2E runner (J.1 / J.2 / J.3 / K.2 / K.4).
# Pure ASCII script so Windows PowerShell 5.1 (ANSI default) parses it without BOM issues.
# Always rebuilds frontend/dist via cmd.exe cd /d before testing.
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$frontendDir = Join-Path $repo 'frontend'
$tmp = Join-Path $env:TEMP ('dvds_s4_e2e_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
$assetsDir = Join-Path $tmp 'input_assets'
New-Item -ItemType Directory -Path $assetsDir -Force | Out-Null
$downloadDir = Join-Path $tmp 'downloads'
New-Item -ItemType Directory -Path $downloadDir -Force | Out-Null
$shotDir = Join-Path $repo 'docs\stage-reports\screenshots-4'
New-Item -ItemType Directory -Path $shotDir -Force | Out-Null
$projDir = Join-Path $tmp 'proj_main'
$saveasDir = Join-Path $tmp 'proj_copy'
$py = Join-Path $repo 'backend\.venv\Scripts\python.exe'

# Snapshot %LOCALAPPDATA%\2dvds mtime state before run to prove we did not touch it
$laPath = Join-Path $env:LOCALAPPDATA '2dvds'
$laBeforeMax = 0
if (Test-Path $laPath) {
    $laBeforeMax = (Get-ChildItem -LiteralPath $laPath -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property LastWriteTimeUtc -Maximum).Maximum.Ticks
}

# 0) Build latest frontend/dist in a real child cmd with explicit CWD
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

# 1) Synthesize two test TTF fonts via fontTools in temp dir (never copy system fonts) and SRT sample
$env:FONT_OUT_DIR = $assetsDir
@'
import os
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

out_dir = os.environ['FONT_OUT_DIR']
cps = set(range(0x20, 0x7F))
cps.update(range(0x3000, 0x3040))
cps.update(range(0x4E00, 0xA000))
cps.update(range(0xFF00, 0xFF60))
for ch in '\uff0c\u3002\uff01\uff1f\uff1b\uff1a\u300c\u300d\u300e\u300f\uff08\uff09\u3010\u3011\u2014\u2026\u00b7\uff5e\u300a\u300b\u3008\u3009\u3001':
    cps.add(ord(ch))
cps = sorted(cps)
chars = {chr(c): (1000 if c >= 0x2E80 else 620) for c in cps}
chars['\u2026'] = 900

def make_font(filename, family, psname, bold_factor=1.0):
    glyph_order = ['.notdef'] + [f'g{i}' for i in range(len(chars))]
    glyphs = {'.notdef': TTGlyphPen(None).glyph()}
    metrics = {'.notdef': (600, 0)}
    cmap = {}
    for i, (ch, adv) in enumerate(chars.items()):
        gname = glyph_order[i + 1]
        cmap[ord(ch)] = gname
        pen = TTGlyphPen(None)
        if ord(ch) < 128:
            w = max(20, int(adv * 0.72 * bold_factor))
            pen.moveTo((24, 0)); pen.lineTo((24, 700)); pen.lineTo((w, 700)); pen.lineTo((w, 0)); pen.closePath()
            pen.moveTo((w + 30, 120)); pen.lineTo((w + 30, 560)); pen.lineTo((w + 70, 560)); pen.lineTo((w + 70, 120)); pen.closePath()
            adv_use = int(adv * 1.15 * bold_factor)
        else:
            w = min(adv - 60, int(880 * bold_factor))
            pen.moveTo((40, 0)); pen.lineTo((40, 760)); pen.lineTo((40 + w, 760)); pen.lineTo((40 + w, 0)); pen.closePath()
            pen.moveTo((460, 40)); pen.lineTo((460, 420)); pen.lineTo((505, 420)); pen.lineTo((505, 40)); pen.closePath()
            adv_use = int(adv * bold_factor)
        glyphs[gname] = pen.glyph()
        metrics[gname] = (adv_use, 0)
    fb = FontBuilder(1000)
    fb.setupGlyphOrder(glyph_order)
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(cmap)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=820, descent=-200)
    fb.setupOS2(sTypoAscender=820, sTypoDescender=-200, usWinAscent=820, usWinDescent=200)
    fb.setupNameTable({'familyName': family, 'styleName': 'Regular', 'psName': psname, 'fullName': family + ' Regular'})
    p = os.path.join(out_dir, filename)
    fb.save(p)
    return p

make_font('synth_main.ttf', 'DVDS Synth Main', 'DVDS-Synth-Main-Regular', 1.0)
make_font('synth_alt.ttf', 'DVDS Synth Alt', 'DVDS-Synth-Alt-Regular', 0.95)
srt_text = (
    '1\n00:00:12,000 --> 00:00:13,500\n\u5bfc\u5165\u7b2c\u4e00\u53e5 \u4f60\u597d\u4e16\u754c\n\n'
    '2\n00:00:14,000 --> 00:00:15,500\n\u5bfc\u5165\u7b2c\u4e8c\u53e5 Second SRT Line\n'
)
with open(os.path.join(out_dir, 'import_sample.srt'), 'w', encoding='utf-8', newline='\n') as f:
    f.write(srt_text)
from PIL import Image
im = Image.new('RGBA', (64, 48), (200, 40, 40, 255))
im.save(os.path.join(out_dir, 'prop_sample.png'), format='PNG')
print('synthetic fonts and srt written to', out_dir)
'@ | & $py -X utf8 -
if ($LASTEXITCODE -ne 0) { Write-Host 'FONT SYNTH FAILED'; Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue; exit 2 }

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
    $env:E2E_SAVEAS_DIR = $saveasDir
    $env:E2E_SHOT_DIR = $shotDir
    $env:E2E_ASSETS_DIR = $assetsDir
    $env:E2E_DOWNLOAD_DIR = $downloadDir
    $env:E2E_PYTHON = $py

    & node (Join-Path $repo 'scripts\stage4_e2e_cdp.mjs')
    $exitCode = $LASTEXITCODE
} catch {
    $runErrorText = [string]$_
    Write-Host "RUNNER EXCEPTION: $_"
} finally {
    $rawOut = Join-Path $repo 'docs\stage-reports\4-e2e-raw.json'
    $rawJson = Join-Path $tmp 'e2e_results.json'
    if (Test-Path $rawJson) {
        Copy-Item -Force $rawJson $rawOut
    } elseif (Test-Path (Join-Path $tmp 'e2e_progress.json')) {
        Copy-Item -Force (Join-Path $tmp 'e2e_progress.json') (Join-Path $repo 'docs\stage-reports\4-e2e-progress.json')
    }
    if ($exitCode -ne 0) {
        if (Test-Path $appOut) { Write-Host "--- APP OUT TAIL ---"; Get-Content $appOut -Tail 25 }
        if (Test-Path $appErr) { Write-Host "--- APP ERR TAIL ---"; Get-Content $appErr -Tail 20 }
        Write-Host 'FAILURE SCREENSHOT RETAINED (if written): docs/stage-reports/screenshots-4/99_e2e_failure.png'
    } else {
        Remove-Item -LiteralPath (Join-Path $repo 'docs\stage-reports\4-e2e-progress.json') -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $shotDir '99_e2e_failure.png') -Force -ErrorAction SilentlyContinue
    }

    $movedMarker = Join-Path $tmp 'font_moved_from.txt'
    if (Test-Path $movedMarker) {
        $origFontPath = (Get-Content $movedMarker -Raw -Encoding utf8).Trim()
        $bakFont = Join-Path $tmp 'moved_font_backup.ttf'
        if ($origFontPath -and (Test-Path $bakFont) -and -not (Test-Path $origFontPath)) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $origFontPath) -Force | Out-Null
            Copy-Item -Force $bakFont $origFontPath
            Write-Host "EMERGENCY FONT RESTORED to $origFontPath"
        }
    }

    $ports = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 8000, 9333 }
    foreach ($p in $ports) { Stop-Process -Id $p.OwningProcess -Force -ErrorAction SilentlyContinue }
    if ($chromeProc) { Stop-Process -Id $chromeProc.Id -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*$tmp*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($appProc) { Stop-Process -Id $appProc.Id -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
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
    Write-Host "CLEANUP tmp_exists=$tmpExists localappdata_2dvds=$la2dvds la_untouched=$laUntouched port8000_listening=$p8000 port9333_listening=$p9333"

    if (Test-Path $rawOut) {
        $env:CLEANUP_META = (@{
            temp_root = $tmp
            temp_root_removed = (-not $tmpExists)
            port_8000_listening_after = ($p8000 -gt 0)
            port_9333_listening_after = ($p9333 -gt 0)
            localappdata_2dvds_exists_after = $la2dvds
            localappdata_2dvds_untouched = $laUntouched
            dist_index_mtime_utc = $distIndexMtime
            git_head_before_run = $gitHead
            git_branch = $gitBranch
            runner_exit_code = $exitCode
            runner_error = $runErrorText
        } | ConvertTo-Json -Compress)
        @'
import json, os
p = r'C:\Users\admin\Documents\2dvds\docs\stage-reports\4-e2e-raw.json'
with open(p, 'r', encoding='utf-8') as f:
    d = json.load(f)
d['cleanup'] = json.loads(os.environ['CLEANUP_META'])
with open(p, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(d, f, ensure_ascii=False, indent=2)
'@ | & $py -X utf8 -
    }
}
exit $exitCode
