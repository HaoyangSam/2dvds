"""只读硬件画像：CPU 逻辑核数、物理内存、显卡名称（标准库 ctypes / winreg，不启动外部进程或 GPU 程序）。"""
from __future__ import annotations

import ctypes
import os
import shutil
from datetime import datetime, timezone

from app.schemas.system import GpuDeviceInfo, HardwareProfile

_VIRTUAL_GPU_KEYWORDS = ("virtual", "gameviewer", "idd", "displaylink", "usbmmidd", "parsec", "remote")


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _total_memory_mb() -> int:
    if os.name == "nt":
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return max(1, int(stat.ullTotalPhys // (1024 * 1024)))
        except Exception:
            pass
    return 4096


def _read_gpus_from_registry() -> list[GpuDeviceInfo]:
    gpus: list[GpuDeviceInfo] = []
    if os.name != "nt":
        return gpus
    import winreg

    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return gpus
    try:
        idx = 0
        while True:
            try:
                sub_name = winreg.EnumKey(root, idx)
            except OSError:
                break
            idx += 1
            if not (len(sub_name) == 4 and sub_name.isdigit()):
                continue
            try:
                with winreg.OpenKey(root, sub_name) as k:
                    try:
                        desc, _ = winreg.QueryValueEx(k, "DriverDesc")
                    except OSError:
                        continue
                    driver_ver = None
                    vendor = ""
                    mem_mb: int | None = None
                    try:
                        driver_ver = str(winreg.QueryValueEx(k, "DriverVersion")[0])
                    except OSError:
                        pass
                    try:
                        vendor = str(winreg.QueryValueEx(k, "ProviderName")[0])
                    except OSError:
                        pass
                    try:
                        raw_mem = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
                        if isinstance(raw_mem, int) and raw_mem > 0:
                            mem_mb = int(raw_mem // (1024 * 1024))
                        elif isinstance(raw_mem, bytes) and len(raw_mem) >= 8:
                            mem_mb = int(int.from_bytes(raw_mem[:8], "little") // (1024 * 1024))
                    except OSError:
                        pass
                    name_str = str(desc)
                    is_virtual = any(kw in name_str.lower() for kw in _VIRTUAL_GPU_KEYWORDS)
                    gpus.append(
                        GpuDeviceInfo(
                            name=name_str,
                            adapter_vendor=vendor,
                            driver_version=driver_ver,
                            dedicated_memory_mb=mem_mb,
                            is_virtual_adapter=is_virtual,
                        )
                    )
            except OSError:
                continue
    finally:
        root.Close()
    return gpus


def get_hardware_profile() -> HardwareProfile:
    notes = [
        "本画像为只读硬件信息（未启动任何 FFmpeg 或 GPU 自检程序）；编码加速实际应用在第 7 阶段导出。",
    ]
    gpus = _read_gpus_from_registry()
    if any(g.is_virtual_adapter for g in gpus):
        notes.append("检测到远程/虚拟显示适配器，部分浏览器环境可能默认走软件渲染，可在硬件偏好中调整 browser_render_mode。")
    ffmpeg_path = shutil.which("ffmpeg")  # 仅查询 PATH 路径，不执行
    return HardwareProfile(
        cpu_logical_cores=max(1, os.cpu_count() or 1),
        total_memory_mb=_total_memory_mb(),
        gpus=gpus,
        ffmpeg_path_configured=ffmpeg_path,
        probed_at=datetime.now(timezone.utc),
        notes=notes,
    )
