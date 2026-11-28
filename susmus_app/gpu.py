"""GPU capability detection for Susmus (CUDA / Vulkan)."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from typing import Any


_DRM_VENDORS = {
    "0x10de": ("nvidia", "NVIDIA GPU"),
    "0x1002": ("amd", "AMD GPU"),
    "0x8086": ("intel", "Intel GPU"),
}
_SOFTWARE_RENDERERS = ("llvmpipe", "lavapipe", "swiftshader", "softpipe")


def _parse_nvidia_smi(output: str) -> dict[str, Any] | None:
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2 and parts[0]:
            try:
                vram_mb = int(float(parts[1]))
            except ValueError:
                vram_mb = None
            return {
                "capable": True,
                "vendor": "nvidia",
                "backend": "cuda",
                "name": parts[0],
                "vram_mb": vram_mb,
                "reason": None,
            }
    return None


def _parse_vulkaninfo(output: str) -> dict[str, Any] | None:
    devices: list[tuple[str, str]] = []
    current_name = ""
    current_type = ""
    for raw in output.splitlines():
        line = raw.strip()
        if line.startswith("deviceName"):
            if current_name or current_type:
                devices.append((current_name, current_type))
            current_name = line.split("=", 1)[1].strip() if "=" in line else ""
            current_type = ""
        elif line.startswith("deviceType"):
            current_type = line.split("=", 1)[1].strip() if "=" in line else ""
    if current_name or current_type:
        devices.append((current_name, current_type))

    for priority in ("PHYSICAL_DEVICE_TYPE_DISCRETE_GPU", "PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU"):
        for name, dtype in devices:
            lowered = name.lower()
            if any(sw in lowered for sw in _SOFTWARE_RENDERERS):
                continue
            if dtype == priority and name:
                vendor = "nvidia" if "nvidia" in lowered else ("amd" if "amd" in lowered or "radeon" in lowered else ("intel" if "intel" in lowered else "vulkan"))
                return {
                    "capable": True,
                    "vendor": vendor,
                    "backend": "vulkan",
                    "name": name,
                    "vram_mb": None,
                    "reason": None,
                }
    return None


def _detect_drm_gpu(drm_root: Path = Path("/sys/class/drm")) -> dict[str, Any] | None:
    if not drm_root.is_dir():
        return None
    for vendor_file in sorted(drm_root.glob("card*/device/vendor")):
        try:
            code = vendor_file.read_text(encoding="ascii").strip().lower()
        except OSError:
            continue
        if code in _DRM_VENDORS:
            vendor, label = _DRM_VENDORS[code]
            return {
                "capable": True,
                "vendor": vendor,
                "backend": "vulkan",
                "name": label,
                "vram_mb": None,
                "reason": None,
            }
    return None


def detect_gpu() -> dict[str, Any]:
    """Detect whether this host has a hardware GPU suitable for local inference."""
    if shutil.which("nvidia-smi"):
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if res.returncode == 0:
                parsed = _parse_nvidia_smi(res.stdout)
                if parsed is not None:
                    return parsed
        except (OSError, subprocess.TimeoutExpired):
            pass

    if shutil.which("vulkaninfo"):
        try:
            res = subprocess.run(
                ["vulkaninfo", "--summary"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if res.returncode == 0:
                parsed = _parse_vulkaninfo(res.stdout)
                if parsed is not None:
                    return parsed
        except (OSError, subprocess.TimeoutExpired):
            pass

    drm = _detect_drm_gpu()
    if drm is not None:
        return drm

    return {
        "capable": False,
        "vendor": "none",
        "backend": "none",
        "name": "GPU bulunamadı",
        "vram_mb": None,
        "reason": "Bu uygulama GPU hızlandırmalı sistemler için tasarlanmıştır; uyumlu Vulkan/CUDA GPU tespit edilemedi.",
    }
