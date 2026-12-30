"""阶段 7 FFmpeg 路径解析、版本/编码器探测与 4 编码器真实 1 帧试编码自检。

纪律：
- 绝不复制/打包/分发第三方 ffmpeg.exe，仅按路径调用；
- 所有进程调用均使用列表参数 + shell=False + 超时；
- 编码器是否可用以真实 1 帧试编码为准，调用未改动的 1B `select_video_encoder` 纯函数决策；
- 自检临时目录创建于 %TEMP%，测后 finally 强制清理。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from app.core.errors import DomainError
from app.schemas.management import EncoderProbeResult
from app.schemas.system import HardwareAccelerationSettings
from app.schemas.video_export import FfmpegCandidateItem, FfmpegCapabilityReport, FfmpegMachineConfig
from app.services.encoder_policy import select_video_encoder

ENCODER_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")
CACHE_TTL_SECONDS = 30.0

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, str], tuple[float, FfmpegCapabilityReport]] = {}


def clear_ffmpeg_probe_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def validate_ffmpeg_executable(path_str: str) -> Path:
    s = (path_str or "").strip().strip('"')
    if not s or "\x00" in s:
        raise DomainError("FFMPEG_PATH_INVALID", "FFmpeg 路径为空或含非法空字符", source="ffmpeg_runtime")
    p = Path(s)
    if not p.is_absolute():
        raise DomainError("FFMPEG_PATH_INVALID", f"FFmpeg 路径必须是绝对路径：{s}", source="ffmpeg_runtime")
    if p.suffix.lower() != ".exe":
        raise DomainError("FFMPEG_PATH_INVALID", f"Windows 下 FFmpeg 必须是 .exe 文件：{s}", source="ffmpeg_runtime")
    if not p.is_file():
        raise DomainError("FFMPEG_PATH_INVALID", f"指定的 FFmpeg 可执行文件不存在：{p}", source="ffmpeg_runtime")
    try:
        proc = subprocess.run(
            [str(p), "-hide_banner", "-version"],
            capture_output=True,
            timeout=15,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DomainError(
            "FFMPEG_PATH_INVALID",
            f"无法执行该 FFmpeg 可执行文件：{type(exc).__name__}",
            source="ffmpeg_runtime",
        ) from exc
    if proc.returncode != 0:
        raise DomainError(
            "FFMPEG_PATH_INVALID",
            f"FFmpeg -version 返回非零退出码 {proc.returncode}，文件可能损坏或不是有效的 FFmpeg 构建",
            source="ffmpeg_runtime",
        )
    return p.resolve()


def resolve_ffmpeg_path(app_db, explicit_path: str | None = None) -> Path:
    """优先级：显式参数 > app.db 已保存配置 > 环境变量 DVDS_FFMPEG_PATH > PATH 中的 ffmpeg。"""
    candidates: list[str] = []
    if explicit_path and explicit_path.strip():
        candidates.append(explicit_path.strip())
    else:
        try:
            saved = app_db.get_ffmpeg_machine_config().ffmpeg_path
        except Exception:
            saved = None
        if saved:
            candidates.append(saved)
        env_p = os.environ.get("DVDS_FFMPEG_PATH", "").strip()
        if env_p:
            candidates.append(env_p)
        which_p = shutil.which("ffmpeg")
        if which_p:
            candidates.append(which_p)
    if not candidates:
        raise DomainError(
            "FFMPEG_UNAVAILABLE",
            "未配置 FFmpeg：请在「视频制作 → FFmpeg 与编码器自检」中指定本机完整 ffmpeg.exe 路径，或设置环境变量 DVDS_FFMPEG_PATH / PATH",
            source="ffmpeg_runtime",
            suggestion="请使用包含 libx264 编码器的完整 Windows FFmpeg 构建",
        )
    return validate_ffmpeg_executable(candidates[0])


def list_ffmpeg_candidates(app_db, extra_dir: str | None = None) -> list[FfmpegCandidateItem]:
    out: list[FfmpegCandidateItem] = []
    seen: set[str] = set()

    def add(raw: str | None, source: str) -> None:
        if not raw:
            return
        p = Path(raw.strip().strip('"'))
        if p.is_dir() and p.suffix.lower() != ".exe":
            p = p / "ffmpeg.exe"
        if not p.is_file() or p.suffix.lower() != ".exe":
            return
        key = str(p.resolve()).lower()
        if key in seen:
            return
        seen.add(key)
        out.append(FfmpegCandidateItem(path=str(p.resolve()), source=source))

    try:
        add(app_db.get_ffmpeg_machine_config().ffmpeg_path, "app_settings")
    except Exception:
        pass
    add(os.environ.get("DVDS_FFMPEG_PATH"), "env:DVDS_FFMPEG_PATH")
    add(shutil.which("ffmpeg"), "PATH")
    if extra_dir and extra_dir.strip():
        add(extra_dir.strip(), "user_directory")
    return out


def _parse_encoder_or_decoder_names(stdout_text: str) -> list[str]:
    names: list[str] = []
    for line in stdout_text.splitlines():
        # 编码器行形如 " V....D libx264 ..." 或 " A....D aac ..."；解码器行形如 " VFS..D h264 ..."
        m = re.match(r"^\s*[VAS][A-Z.]{5}\s+([A-Za-z0-9_]+)\s+", line)
        if m:
            names.append(m.group(1))
    return sorted(set(names))


def probe_ffmpeg(
    app_db,
    *,
    explicit_path: str | None = None,
    hw_settings: HardwareAccelerationSettings | None = None,
    timeout_sec: int = 20,
    use_cache: bool = True,
) -> FfmpegCapabilityReport:
    exe = resolve_ffmpeg_path(app_db, explicit_path)
    eff_hw = hw_settings or app_db.get_hardware_settings()
    cache_key = (str(exe), eff_hw.video_encoder_mode, eff_hw.preferred_encoder)
    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None and now - hit[0] < CACHE_TTL_SECONDS:
                return hit[1]

    t0 = time.perf_counter()

    def run_capture(args: list[str], timeout: float = timeout_sec) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(args, capture_output=True, timeout=timeout, shell=False)

    try:
        ver_p = run_capture([str(exe), "-hide_banner", "-version"], timeout=15)
        ver_text = ver_p.stdout.decode("utf-8", errors="replace")
        version_line = next((ln.strip() for ln in ver_text.splitlines() if ln.strip()), "ffmpeg")
        enc_p = run_capture([str(exe), "-hide_banner", "-encoders"])
        enc_list = _parse_encoder_or_decoder_names(enc_p.stdout.decode("utf-8", errors="replace")) if enc_p.returncode == 0 else []
        dec_p = run_capture([str(exe), "-hide_banner", "-decoders"])
        dec_list = _parse_encoder_or_decoder_names(dec_p.stdout.decode("utf-8", errors="replace")) if dec_p.returncode == 0 else []
    except subprocess.TimeoutExpired as exc:
        raise DomainError("FFMPEG_PATH_INVALID", "执行 FFmpeg 信息探测超时", source="ffmpeg_runtime") from exc

    enc_set = set(enc_list)
    probes: list[EncoderProbeResult] = []
    tmpdir = Path(tempfile.mkdtemp(prefix="dvds_ffprobe_"))
    try:
        for enc in ENCODER_CANDIDATES:
            listed = enc in enc_set
            passed = False
            note = ""
            if not listed:
                note = "该编码器未出现在当前 FFmpeg -encoders 列表中"
            else:
                out_file = tmpdir / f"{enc}.mp4"
                cmd = [
                    str(exe), "-hide_banner", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=128x72:r=25",
                    "-frames:v", "1", "-c:v", enc, "-pix_fmt", "yuv420p",
                    "-y", str(out_file),
                ]
                try:
                    r = subprocess.run(cmd, capture_output=True, timeout=timeout_sec, shell=False)
                    if r.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
                        passed = True
                        note = "1 帧试编码自检通过"
                    else:
                        err_tail = r.stderr.decode("utf-8", errors="replace").strip().splitlines()
                        detail = err_tail[-1][:240] if err_tail else f"returncode={r.returncode}"
                        note = f"编码器在列表中但 1 帧试编码失败（已按回退处理）：{detail}"
                except subprocess.TimeoutExpired:
                    note = f"1 帧试编码超过 {timeout_sec}s 超时，判定当前不可用"
            probes.append(
                EncoderProbeResult(
                    encoder=enc,  # type: ignore[arg-type]
                    listed_in_ffmpeg=listed,
                    one_frame_self_check_passed=passed,
                    note=note,
                )
            )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    selection = select_video_encoder(eff_hw, probes)
    ffprobe_sibling = exe.parent / "ffprobe.exe"
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    report = FfmpegCapabilityReport(
        ffmpeg_path=str(exe),
        version_line=version_line,
        encoders_listed=enc_list,
        decoders_listed=dec_list,
        aac_listed="aac" in enc_set,
        mp3_decoder_listed="mp3" in set(dec_list),
        ffprobe_path=str(ffprobe_sibling.resolve()) if ffprobe_sibling.is_file() else None,
        probes=probes,
        selection=selection,
        probed_duration_ms=elapsed_ms,
        notes=[
            "编码器列表存在不代表硬件可用，auto 决策严格以真实 1 帧试编码自检结果为准（NVENC → QSV → AMF → libx264）。",
            "FFmpeg 二进制仅按路径调用，不复制、不打包、不分发进项目或安装目录。",
        ],
    )
    with _CACHE_LOCK:
        _CACHE[cache_key] = (time.monotonic(), report)
    return report
