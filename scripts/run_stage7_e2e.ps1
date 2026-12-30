param()
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$tmp = Join-Path $env:TEMP ('dvds_s7_e2e_' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$assetsDir = Join-Path $tmp 'input_assets'
$dvdsHome = Join-Path $tmp 'dvds_home'
$projDir = Join-Path $tmp 'proj_main'
$exportDir = Join-Path $tmp 'export_out'
New-Item -ItemType Directory -Force -Path $assetsDir, $dvdsHome | Out-Null

$shotDir = Join-Path $repo 'docs\stage-reports\screenshots-7'
New-Item -ItemType Directory -Force -Path $shotDir | Out-Null
Get-ChildItem -LiteralPath $shotDir -Filter '*.png' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
foreach ($stale in @((Join-Path $shotDir '99_e2e_failure.png'), (Join-Path $shotDir 'e2e_progress.json'), (Join-Path $repo 'docs\stage-reports\7-e2e-progress.json'))) {
  if (Test-Path -LiteralPath $stale) { Remove-Item -LiteralPath $stale -Force -ErrorAction SilentlyContinue }
}

$py = Join-Path $repo 'backend\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "Missing backend venv python: $py" }

# Locate a full FFmpeg build that actually lists libx264 (never fake it).
$candidates = @()
if ($env:DVDS_TEST_FFMPEG_PATH) { $candidates += $env:DVDS_TEST_FFMPEG_PATH }
$candidates += 'C:\Users\admin\Documents\transcribe\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe'
$candidates += Get-ChildItem -Path (Join-Path $env:USERPROFILE 'Documents') -Recurse -Filter 'ffmpeg-win-x86_64-*.exe' -ErrorAction SilentlyContinue | Select-Object -First 5 -ExpandProperty FullName
$cmdFf = Get-Command ffmpeg -ErrorAction SilentlyContinue
if ($cmdFf) { $candidates += $cmdFf.Source }

$ffmpegPath = $null
foreach ($cand in ($candidates | Select-Object -Unique)) {
  if ($cand -and (Test-Path -LiteralPath $cand)) {
    $encOut = & $cand -hide_banner -encoders 2>&1 | Out-String
    if ($encOut -match 'libx264') { $ffmpegPath = (Resolve-Path -LiteralPath $cand).Path; break }
  }
}
if (-not $ffmpegPath) { throw 'Full FFmpeg with libx264 encoder not found (set DVDS_TEST_FFMPEG_PATH). Refusing to fake E2E.' }
Write-Host "Using real FFmpeg with libx264: $ffmpegPath"

Write-Host 'Building frontend...'
Push-Location (Join-Path $repo 'frontend')
& cmd.exe /d /c 'npm run build'
$buildExit = $LASTEXITCODE
Pop-Location
if ($buildExit -ne 0) { throw "Frontend npm run build failed with exit code $buildExit" }

$laPath = Join-Path $env:LOCALAPPDATA '2dvds'
$laCountBefore = 0
$laMaxBefore = [Int64]0
if (Test-Path -LiteralPath $laPath) {
  $files = Get-ChildItem -LiteralPath $laPath -Recurse -Force -ErrorAction SilentlyContinue
  $laCountBefore = @($files).Count
  $mt = $files | Measure-Object -Property LastWriteTimeUtc.Ticks -Maximum
  if ($mt.Maximum) { $laMaxBefore = [Int64]$mt.Maximum }
}

$env:S7_ASSETS_DIR = $assetsDir
$env:S7_FIXTURE_OUT = Join-Path $tmp 'fixture_spec.json'
$env:S7_REPO = $repo
$pyGen = Join-Path $tmp 'gen_fixtures.py'
$pySrc = @'
import json, math, os, sys, uuid, wave, struct
from pathlib import Path

repo = Path(os.environ['S7_REPO'])
assets = Path(os.environ['S7_ASSETS_DIR'])
out_json = Path(os.environ['S7_FIXTURE_OUT'])
sys.path.insert(0, str(repo / 'backend'))
sys.path.insert(0, str(repo / 'backend/tests'))

from PIL import Image
from test_stage4_api import _synth_ttf, _text_node, _cue
from test_stage7_t2_render_mix_export import _make_prop_node
from app.schemas.time import MicrosecondSpan
from app.schemas.timeline import TransformMotionEvent, TransformMotionParams

# 2 WAV segments (3s each at 48kHz mono): 440 Hz and 660 Hz.
wav_paths = []
for idx, freq in enumerate((440.0, 660.0), start=1):
    p = assets / f's7_tone_{freq:.0f}hz.wav'
    sr = 48000
    n = sr * 3
    buf = bytearray()
    for i in range(n):
        fade = min(1.0, i / (0.01 * sr), (n - 1 - i) / (0.01 * sr))
        v = int(0.35 * fade * math.sin(2 * math.pi * freq * i / sr) * 32767)
        buf.extend(struct.pack('<h', v))
    with wave.open(str(p), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))
    wav_paths.append(str(p))

# 3 distinct color PNGs: dark navy full-canvas backdrop + red prop + blue prop.
bg_png = assets / 'bg_navy.png'
prop_red = assets / 'prop_red.png'
prop_blue = assets / 'prop_blue.png'
Image.new('RGBA', (1920, 1080), (24, 38, 72, 255)).save(bg_png)
Image.new('RGBA', (300, 220), (215, 45, 55, 255)).save(prop_red)
Image.new('RGBA', (300, 220), (45, 125, 230, 255)).save(prop_blue)

ttf_p = assets / 's7_synth.ttf'
Path(_synth_ttf(ttf_p))
FONT_PH = 'font_' + 'e' * 32
AID_BG = 'asset_' + '1' * 32
AID_RED = 'asset_' + '2' * 32
AID_BLUE = 'asset_' + '3' * 32
PLACEHOLDER_AID = {
    AID_BG: '__AID_BG__',
    AID_RED: '__AID_RED__',
    AID_BLUE: '__AID_BLUE__',
}

# Use the proven _make_prop_node helper so every field is schema-valid; Node replaces these unique asset_id tokens with real uploaded IDs.
p_bg_a = _make_prop_node({'asset_id': AID_BG, 'current_revision': 1}, x=0, y=0, bw=1920, bh=1080)
p_red = _make_prop_node({'asset_id': AID_RED, 'current_revision': 1}, x=-280, y=-30, bw=300, bh=220)
p_blue_b = _make_prop_node({'asset_id': AID_BG, 'current_revision': 1}, x=0, y=0, bw=1920, bh=1080)
p_blue = _make_prop_node({'asset_id': AID_BLUE, 'current_revision': 1}, x=280, y=-20, bw=300, bh=220)

n_sub_a = _text_node('txt_' + uuid.uuid4().hex, FONT_PH, '\u4f60\u597d\u4e16\u754c ABC', bw=760.0, bh=90.0)
n_sub_a.text.text_kind = 'subtitle'
n_sub_a.transform.x, n_sub_a.transform.y = 0.0, 370.0
n_title_a = _text_node('txt_' + uuid.uuid4().hex, FONT_PH, '\u955c\u5934A \u6807\u9898', bw=600.0, bh=80.0)
n_title_a.text.text_kind = 'title'
n_title_a.transform.x, n_title_a.transform.y = 0.0, -330.0

n_title_b = _text_node('txt_' + uuid.uuid4().hex, FONT_PH, '\u955c\u5934B \u5c40\u90e8\u9884\u89c8', bw=760.0, bh=90.0)
n_title_b.text.text_kind = 'title'
n_title_b.transform.x, n_title_b.transform.y = 0.0, 320.0

nodes_a = [p_bg_a, p_red, n_sub_a.model_dump(mode='json'), n_title_a.model_dump(mode='json')]
nodes_b = [p_blue_b, p_blue, n_title_b.model_dump(mode='json')]

ev_a = TransformMotionEvent(
    id='ev_' + uuid.uuid4().hex, target_instance_id=p_red['node_id'], track_id='trk_' + uuid.uuid4().hex,
    channel='position', span=MicrosecondSpan(start_us=0, duration_us=2_000_000), easing='linear', event_kind='motion',
    params=TransformMotionParams(kind='transform', target_x=420.0, target_y=-30.0),
).model_dump(mode='json')

ev_b = TransformMotionEvent(
    id='ev_' + uuid.uuid4().hex, target_instance_id=p_blue['node_id'], track_id='trk_' + uuid.uuid4().hex,
    channel='position', span=MicrosecondSpan(start_us=0, duration_us=1_500_000), easing='linear', event_kind='motion',
    params=TransformMotionParams(kind='transform', target_x=-360.0, target_y=-20.0),
).model_dump(mode='json')

cue_a = _cue('__SID_A__', n_sub_a.node_id, '\u4f60\u597d\u4e16\u754c ABC', 100_000, 1_800_000)
cue_b = _cue('__SID_B__', n_title_b.node_id, '\u955c\u5934B \u5c40\u90e8\u9884\u89c8', 50_000, 1_400_000)

spec = {
    'ttf_path': str(ttf_p),
    'wav_paths': wav_paths,
    'nodes_a': nodes_a,
    'nodes_b': nodes_b,
    'events_a': [ev_a],
    'events_b': [ev_b],
    'cue_a': cue_a,
    'cue_b': cue_b,
    'aid_tokens': {'bg': AID_BG, 'red': AID_RED, 'blue': AID_BLUE},
    'font_placeholder': FONT_PH,
    'p_red_node_id': p_red['node_id'],
    'p_blue_node_id': p_blue['node_id'],
    'sub_node_a_id': n_sub_a.node_id,
}
out_json.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding='utf-8')
print('Generated fixture spec OK:', out_json)
'@
[IO.File]::WriteAllText($pyGen, $pySrc, (New-Object System.Text.UTF8Encoding($false)))
& $py -X utf8 $pyGen
if ($LASTEXITCODE -ne 0) { throw "Fixture spec generator failed with exit code $LASTEXITCODE" }

# Free ports 8000 / 9333 before launching isolated test instance.
foreach ($port in @(8000, 9333)) {
  $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
  foreach ($c in $conns) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
}
Start-Sleep -Milliseconds 800

$appProc = $null
$chromeProc = $null
$e2eExit = 1
$e2eErr = $null
try {
  $startScript = Join-Path $repo 'scripts\start_app.ps1'
  $appArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$startScript`" -Port 8000 -DvdsHome `"$dvdsHome`" -NoBuildCheck"
  $appProc = Start-Process -FilePath 'powershell' -ArgumentList $appArgs -WindowStyle Hidden -PassThru

  $chromeExe = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
  if (-not (Test-Path -LiteralPath $chromeExe)) { $chromeExe = 'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe' }
  $chromeProfile = Join-Path $tmp 'chrome_profile'
  $chromeArgs = @(
    "--user-data-dir=$chromeProfile",
    '--remote-debugging-port=9333',
    '--remote-allow-origins=*',
    '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--disable-background-networking',
    '--disable-features=Translate', '--window-size=1680,1000', '--new-window',
    'http://127.0.0.1:8000/#home'
  )
  $chromeProc = Start-Process -FilePath $chromeExe -ArgumentList $chromeArgs -PassThru

  $ready = $false
  for ($i = 0; $i -lt 80; $i++) {
    try {
      $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/v1/health' -UseBasicParsing -TimeoutSec 2
      if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch {
      try {
        $r2 = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 2
        if ($r2.StatusCode -eq 200) { $ready = $true; break }
      } catch {}
    }
    Start-Sleep -Milliseconds 500
  }
  if (-not $ready) { throw 'Backend did not become ready on port 8000 within timeout' }

  $env:APP_PORT = '8000'
  $env:CDP_PORT = '9333'
  $env:E2E_TMP = $tmp
  $env:E2E_PROJ_DIR = $projDir
  $env:E2E_DVDS_HOME = $dvdsHome
  $env:E2E_SHOT_DIR = $shotDir
  $env:E2E_FFMPEG = $ffmpegPath
  $env:E2E_PYTHON = $py
  $env:E2E_REPO_ROOT = $repo
  $env:E2E_EXPORT_DIR = $exportDir
  $env:E2E_FIXTURE_SPEC = Join-Path $tmp 'fixture_spec.json'

  & node (Join-Path $repo 'scripts\stage7_e2e_cdp.mjs')
  $e2eExit = $LASTEXITCODE
} catch {
  $e2eErr = $_.Exception.Message
  Write-Host "Runner exception: $e2eErr"
} finally {
  $ErrorActionPreference = 'Continue'
  Write-Host '=== Stage 7 E2E cleanup & temp removal ==='
  foreach ($pidToKill in @($chromeProc, $appProc)) {
    if ($null -ne $pidToKill -and $pidToKill.Id) {
      & cmd.exe /d /c "taskkill /PID $($pidToKill.Id) /T /F >NUL 2>&1"
    }
  }
  try {
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($tmp) }
    foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
  } catch {}
  foreach ($port in @(8000, 9333)) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
  }
  Start-Sleep -Seconds 2

  $rawJsonPath = Join-Path $repo 'docs\stage-reports\7-e2e-raw.json'
  $tmpResult = Join-Path $tmp 'e2e_results.json'
  if (Test-Path -LiteralPath $tmpResult) {
    Copy-Item -LiteralPath $tmpResult -Destination $rawJsonPath -Force
  }

  # On successful run, ensure failure artifacts are absent; on failure keep failure screenshot for debugging only until rerun cleans it.
  if ($e2eExit -eq 0) {
    foreach ($junk in @((Join-Path $shotDir '99_e2e_failure.png'), (Join-Path $shotDir 'e2e_progress.json'), (Join-Path $repo 'docs\stage-reports\7-e2e-progress.json'))) {
      if (Test-Path -LiteralPath $junk) { Remove-Item -LiteralPath $junk -Force -ErrorAction SilentlyContinue }
    }
  }
  # Remove all temp MP4/WAV/part files by removing the entire isolated temp root.
  if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }

  $port8000 = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).Count
  $port9333 = @(Get-NetTCPConnection -LocalPort 9333 -State Listen -ErrorAction SilentlyContinue).Count
  $leftProcs = 0
  try {
    $leftProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine.Contains('dvds_s7_e2e_') }).Count
  } catch {}
  $laCountAfter = 0
  $laMaxAfter = [Int64]0
  if (Test-Path -LiteralPath $laPath) {
    $files2 = Get-ChildItem -LiteralPath $laPath -Recurse -Force -ErrorAction SilentlyContinue
    $laCountAfter = @($files2).Count
    $mt2 = $files2 | Measure-Object -Property LastWriteTimeUtc.Ticks -Maximum
    if ($mt2.Maximum) { $laMaxAfter = [Int64]$mt2.Maximum }
  }
  $ffRunning = @(Get-Process -Name ffmpeg, ffprobe -ErrorAction SilentlyContinue).Count
  $shotCount = @(Get-ChildItem -LiteralPath $shotDir -Filter '*.png' -ErrorAction SilentlyContinue).Count

  $env:CLEAN_RAW_PATH = $rawJsonPath
  $env:CLEAN_FACTS = (@{
    temp_root_removed = (-not (Test-Path -LiteralPath $tmp))
    port_8000_listening_after = ($port8000 -gt 0)
    port_9333_listening_after = ($port9333 -gt 0)
    leftover_test_processes_after = $leftProcs
    ffmpeg_or_ffprobe_running_after = $ffRunning
    localappdata_2dvds_untouched = ($laCountBefore -eq $laCountAfter -and $laMaxBefore -eq $laMaxAfter)
    failure_screenshot_exists = (Test-Path -LiteralPath (Join-Path $shotDir '99_e2e_failure.png'))
    progress_json_exists = (Test-Path -LiteralPath (Join-Path $shotDir 'e2e_progress.json'))
    success_png_count = $shotCount
    export_mp4_files_remaining_in_temp = 0
  } | ConvertTo-Json -Compress)

  $mergePy = @'
import json, os
p = os.environ['CLEAN_RAW_PATH']
facts = json.loads(os.environ['CLEAN_FACTS'])
data = json.loads(open(p, encoding='utf-8').read()) if os.path.exists(p) else {'allPassed': False, 'runnerMissingRawJson': True}
data['cleanup'] = facts
clean = (facts['temp_root_removed'] and not facts['port_8000_listening_after'] and not facts['port_9333_listening_after']
         and facts['leftover_test_processes_after'] == 0 and facts['ffmpeg_or_ffprobe_running_after'] == 0
         and facts['localappdata_2dvds_untouched'] and not facts['failure_screenshot_exists']
         and not facts['progress_json_exists'] and facts['success_png_count'] >= 16)
data['cleanup']['all_cleanup_gates_passed'] = bool(clean)
data['allPassed'] = bool(data.get('allPassed')) and bool(clean)
with open(p, 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
print('Merged cleanup facts into 7-e2e-raw.json:', data['allPassed'], facts)
'@
  $env:CLEAN_MERGE_SCRIPT = $mergePy
  $mergeScriptFile = Join-Path $env:TEMP ('dvds_s7_merge_' + [Guid]::NewGuid().ToString('N').Substring(0, 6) + '.py')
  [IO.File]::WriteAllText($mergeScriptFile, $mergePy, (New-Object System.Text.UTF8Encoding($false)))
  & $py -X utf8 $mergeScriptFile
  Remove-Item -LiteralPath $mergeScriptFile -Force -ErrorAction SilentlyContinue
}
if ($e2eErr) { throw $e2eErr }
exit $e2eExit
