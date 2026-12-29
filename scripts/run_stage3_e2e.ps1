# 阶段 3 真实 Chrome（CDP）+ 单端口 8000 全流程验收驱动。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_stage3_e2e.ps1
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$tmp = Join-Path $env:TEMP ('dvds_s3_e2e_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
$assetsDir = Join-Path $tmp 'input_assets'
New-Item -ItemType Directory -Path $assetsDir -Force | Out-Null
$shotDir = Join-Path $repo 'docs\stage-reports\screenshots-3'
New-Item -ItemType Directory -Path $shotDir -Force | Out-Null
$projDir = Join-Path $tmp 'proj_main'
$saveasDir = Join-Path $tmp 'proj_copy'
$py = Join-Path $repo 'backend\.venv\Scripts\python.exe'

$env:PNG_OUT_DIR = $assetsDir
@'
from PIL import Image, ImageDraw
import os
d = os.environ['PNG_OUT_DIR']
def save(name, size, bg, fn):
    im = Image.new('RGBA', size, bg)
    dr = ImageDraw.Draw(im)
    fn(dr, size)
    im.save(os.path.join(d, name))
save('scene_bg_sky.png', (1280, 720), (70, 145, 235, 255), lambda dr, s: (dr.rectangle([0, 560, s[0], s[1]], fill=(60, 175, 85, 255)), dr.ellipse([90, 60, 230, 200], fill=(255, 230, 90, 255))))
save('char_body_blue.png', (110, 150), (0, 0, 0, 0), lambda dr, s: dr.rounded_rectangle([5, 5, s[0]-6, s[1]-6], radius=18, fill=(40, 90, 220, 255), outline=(15, 30, 90, 255), width=4))
save('face_normal_yellow.png', (80, 60), (0, 0, 0, 0), lambda dr, s: (dr.ellipse([4, 2, s[0]-4, s[1]-2], fill=(245, 215, 50, 255), outline=(90, 70, 10, 255), width=3), dr.ellipse([22, 20, 30, 28], fill=(10, 10, 10, 255)), dr.ellipse([50, 20, 58, 28], fill=(10, 10, 10, 255)), dr.line([28, 44, 52, 44], fill=(10, 10, 10, 255), width=3)))
save('face_happy_pink.png', (84, 62), (0, 0, 0, 0), lambda dr, s: (dr.ellipse([4, 2, s[0]-4, s[1]-2], fill=(245, 110, 180, 255), outline=(120, 20, 70, 255), width=3), dr.arc([24, 28, 60, 52], start=10, end=170, fill=(60, 10, 40, 255), width=4)))
save('prop_orange_box.png', (90, 90), (0, 0, 0, 0), lambda dr, s: dr.rectangle([6, 6, s[0]-7, s[1]-7], fill=(235, 130, 25, 255), outline=(110, 50, 5, 255), width=5))
save('prop_purple_box.png', (90, 90), (0, 0, 0, 0), lambda dr, s: dr.polygon([(45, 4), (85, 84), (5, 84)], fill=(140, 50, 220, 255), outline=(50, 10, 90, 255)))
'@ | & $py -X utf8 -

$appProc = $null
$chromeProc = $null
$exitCode = 1
try {
    $appOut = Join-Path $tmp 'app.out.log'
    $appErr = Join-Path $tmp 'app.err.log'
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
    $env:E2E_PYTHON = $py

    Set-Location $repo
    & node (Join-Path $repo 'scripts\stage3_e2e_cdp.mjs')
    $exitCode = $LASTEXITCODE
} catch {
    Write-Host "RUNNER EXCEPTION: $_"
} finally {
    if (Test-Path (Join-Path $tmp 'e2e_results.json')) {
        Copy-Item -Force (Join-Path $tmp 'e2e_results.json') (Join-Path $repo 'docs\stage-reports\3-e2e-raw.json')
    } elseif (Test-Path (Join-Path $tmp 'e2e_progress.json')) {
        Copy-Item -Force (Join-Path $tmp 'e2e_progress.json') (Join-Path $repo 'docs\stage-reports\3-e2e-progress.json')
    }
    if ($exitCode -ne 0) {
        if (Test-Path $appOut) { Write-Host "--- APP OUT TAIL ---"; Get-Content $appOut -Tail 25 }
        if (Test-Path $appErr) { Write-Host "--- APP ERR TAIL ---"; Get-Content $appErr -Tail 15 }
        Remove-Item -LiteralPath (Join-Path $shotDir '99_e2e_failure.png') -Force -ErrorAction SilentlyContinue
    } else {
        Remove-Item -LiteralPath (Join-Path $repo 'docs\stage-reports\3-e2e-progress.json') -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $shotDir '99_e2e_failure.png') -Force -ErrorAction SilentlyContinue
    }
    $ports = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 8000, 9333 }
    foreach ($p in $ports) { Stop-Process -Id $p.OwningProcess -Force -ErrorAction SilentlyContinue }
    if ($chromeProc) { Stop-Process -Id $chromeProc.Id -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*$tmp*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($appProc) { Stop-Process -Id $appProc.Id -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "CLEANUP tmp_exists=$(Test-Path $tmp) localappdata_2dvds=$(Test-Path "$env:LOCALAPPDATA\2dvds") port8000_listening=$((Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count)"
}
exit $exitCode
