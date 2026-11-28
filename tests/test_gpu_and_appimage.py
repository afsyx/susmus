"""Tests for GPU detection, version comparison, and AppImage integration."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from susmus_app import __version__, gpu, setup


class GpuDetectionCase(unittest.TestCase):
    def test_parse_nvidia_smi(self) -> None:
        parsed = gpu._parse_nvidia_smi("NVIDIA GeForce RTX 4060, 8188\n")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertTrue(parsed["capable"])
        self.assertEqual(parsed["vendor"], "nvidia")
        self.assertEqual(parsed["backend"], "cuda")
        self.assertEqual(parsed["vram_mb"], 8188)

    def test_parse_vulkaninfo_discrete_vs_llvmpipe(self) -> None:
        vk_ok = """
        deviceName = AMD Radeon RX 7800 XT
        deviceType = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU
        deviceName = llvmpipe (LLVM 18.1.8, 256 bits)
        deviceType = PHYSICAL_DEVICE_TYPE_CPU
        """
        parsed = gpu._parse_vulkaninfo(vk_ok)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertTrue(parsed["capable"])
        self.assertEqual(parsed["vendor"], "amd")

        vk_cpu_only = """
        deviceName = llvmpipe (LLVM 18.1.8, 256 bits)
        deviceType = PHYSICAL_DEVICE_TYPE_CPU
        """
        self.assertIsNone(gpu._parse_vulkaninfo(vk_cpu_only))

    def test_detect_gpu_returns_non_capable_when_no_gpu_tools_or_drm(self) -> None:
        with patch.object(gpu.shutil, "which", return_value=None), \
             patch.object(gpu, "_detect_drm_gpu", return_value=None):
            res = gpu.detect_gpu()
        self.assertFalse(res["capable"])
        self.assertEqual(res["backend"], "none")
        self.assertIn("GPU", res["reason"])


class AppImageAndVersionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
        self.old_xdg_data = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "cfg")
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")

        self.patches = [
            patch.object(setup, "DATA_DIR", self.root / "data/susmus"),
            patch.object(setup, "LIB_DIR", self.root / "lib/susmus"),
            patch.object(setup, "CONFIG_DIR", self.root / "cfg/susmus"),
            patch.object(setup, "BIN_DIR", self.root / "bin"),
            patch.object(setup, "SERVICE_DIR", self.root / "cfg/systemd/user"),
            patch.object(setup, "SERVICE_PATH", self.root / "cfg/systemd/user/susmus.service"),
            patch.object(setup, "QUIET_UNIT_PATH", self.root / "cfg/systemd/user/susmus-quiet-osd.service"),
            patch.object(setup, "CONFIG_PATH", self.root / "cfg/susmus/config.json"),
            patch.object(setup, "APPLICATIONS_DIR", self.root / "data/applications"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        if self.old_xdg_cfg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_xdg_cfg
        if self.old_xdg_data is None:
            os.environ.pop("XDG_DATA_HOME", None)
        else:
            os.environ["XDG_DATA_HOME"] = self.old_xdg_data
        self.tmp.cleanup()

    def test_compare_versions(self) -> None:
        self.assertEqual(setup.compare_versions("0.3.0", "0.2.0"), 1)
        self.assertEqual(setup.compare_versions("0.2.0", "0.2.0"), 0)
        self.assertEqual(setup.compare_versions("0.1.9", "0.2.0"), -1)

    def test_inspect_system_detects_update_and_appimage_integration_and_uninstall(self) -> None:
        setup.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (setup.DATA_DIR / "version.json").write_text(json.dumps({"version": "0.1.0"}), encoding="utf-8")
        setup.BIN_DIR.mkdir(parents=True, exist_ok=True)
        (setup.BIN_DIR / "susmus").write_text("#!/bin/sh\n", encoding="utf-8")

        with patch.object(setup, "_detect_desktop", return_value="kde"), \
             patch.object(setup, "detect_gpu", return_value={"capable": True, "vendor": "nvidia", "backend": "cuda", "name": "RTX 4060", "vram_mb": 8188, "reason": None}), \
             patch.object(setup, "_missing_packages", return_value=[]):
            info = setup.inspect_system()
        self.assertTrue(info["is_installed"])
        self.assertTrue(info["update_available"])
        self.assertEqual(info["installed_version"], "0.1.0")
        self.assertEqual(info["running_version"], __version__)

        fake_img = self.root / "Susmus-new.AppImage"
        fake_img.write_bytes(b"APPIMAGE-FAKE")
        installed_img = setup.integrate_appimage(fake_img)
        self.assertTrue(installed_img.is_file())
        self.assertTrue((setup.APPLICATIONS_DIR / "susmus.desktop").is_file())
        self.assertIn(str(installed_img), (setup.APPLICATIONS_DIR / "susmus.desktop").read_text(encoding="utf-8"))

        with patch.object(setup, "_run"):
            setup.uninstall()
        self.assertFalse(installed_img.exists())
        self.assertFalse((setup.APPLICATIONS_DIR / "susmus.desktop").exists())

    def test_custom_editor_prompt_persists_and_keeps_no_think(self) -> None:
        from susmus_app import runtime

        rendered = runtime._editor_prompt("deneme", "Kısa ve öz Türkçe düzelt.")
        self.assertIn("/no_think Kısa ve öz Türkçe düzelt.", rendered)

        with patch.object(setup, "_detect_desktop", return_value="kde"), \
             patch.object(setup, "register_kde_actions", return_value=[]):
            res = setup.apply_gui_config({
                "language": "tr",
                "quiet_osd": "kde",
                "editor_prompt": "Özel prompt metni.",
            })
        self.assertTrue(res["ok"])
        cfg = runtime._read_config()
        self.assertEqual(cfg["editor_prompt"], "Özel prompt metni.")

    def test_download_reports_byte_progress_callback(self) -> None:
        import hashlib
        import io

        payload = b"a" * 2048
        digest = hashlib.sha256(payload).hexdigest()
        target = self.root / "model.bin"
        events: list[tuple[int, int | None]] = []

        class FakeResp(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}
            def __enter__(self): return self
            def __exit__(self, *args): pass

        with patch.object(setup.urllib.request, "urlopen", return_value=FakeResp(payload)):
            setup._download("Test modeli", target, "https://example.invalid/m.bin", digest, len(payload),
                            on_progress=lambda d, t: events.append((d, t)))
        self.assertTrue(target.is_file())
        self.assertEqual(events[-1], (2048, 2048))

    def test_install_service_finds_systemd_units_inside_appdir(self) -> None:
        appdir = self.root / "AppDir"
        unit_dir = appdir / "usr/share/susmus/systemd"
        unit_dir.mkdir(parents=True)
        real_root = Path(__file__).resolve().parent.parent
        (unit_dir / "susmus.service").write_text(
            (real_root / "systemd/susmus.service").read_text(encoding="utf-8"), encoding="utf-8"
        )
        (unit_dir / "susmus-quiet-osd.service").write_text(
            (real_root / "systemd/susmus-quiet-osd.service").read_text(encoding="utf-8"), encoding="utf-8"
        )
        empty_repo = self.root / "empty_repo"
        empty_repo.mkdir()

        old_appdir = os.environ.get("APPDIR")
        os.environ["APPDIR"] = str(appdir)
        try:
            with patch.object(setup, "REPO_ROOT", empty_repo):
                setup._install_service("kde")
                setup._install_quiet_unit("kde")
        finally:
            if old_appdir is None:
                os.environ.pop("APPDIR", None)
            else:
                os.environ["APPDIR"] = old_appdir

        self.assertTrue(setup.SERVICE_PATH.is_file())
        self.assertTrue(setup.QUIET_UNIT_PATH.is_file())
