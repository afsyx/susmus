"""Tests for unified shortcuts, KDE sync, and daemon shortcut handling."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from susmus_app import runtime, shortcuts


class ShortcutSchemaCase(unittest.TestCase):
    def test_parse_and_format_roundtrip_examples(self) -> None:
        cases = [
            ("Meta+Space", 0x10000020),
            ("Menu", 0x01000055),
            ("Meta+Shift+Space", 0x12000020),
            ("Ctrl+Alt+F9", 0x0D000038),
            ("Ctrl+K", 0x0400004B),
        ]
        for label, expected in cases:
            qt_val = shortcuts.parse_shortcut_to_qt(label)
            self.assertEqual(qt_val, expected)
            self.assertEqual(shortcuts.format_qt_key(qt_val), label)

    def test_parse_rejects_invalid_and_modifier_only(self) -> None:
        for bad in ("", "Meta", "Ctrl+Shift", "Meta+UnknownKeyName", "Space+Meta"):
            with self.assertRaises(ValueError):
                shortcuts.parse_shortcut_to_qt(bad)

    def test_normalize_preserves_disabled_builtins_and_rejects_active_collision(self) -> None:
        raw = [
            {
                "id": "default-toggle",
                "label": "Kaydı başlat / bitir",
                "mode": "toggle",
                "key": "Meta+Space",
                "enabled": False,
            },
            {
                "id": "custom-1",
                "label": "Özel bas-konuş",
                "mode": "hold",
                "key": "F9",
                "enabled": True,
            },
        ]
        normalized = shortcuts.normalize_shortcuts(raw)
        by_id = {entry["id"]: entry for entry in normalized}
        self.assertIn("default-toggle", by_id)
        self.assertFalse(by_id["default-toggle"]["enabled"])
        self.assertTrue(by_id["default-toggle"]["builtin"])
        self.assertNotIn("default-ptt", by_id)
        self.assertIn("default-abort", by_id)
        self.assertEqual(by_id["custom-1"]["qt_key"], shortcuts.parse_shortcut_to_qt("F9"))

        colliding = [
            {"id": "a", "label": "A", "mode": "toggle", "key": "F8", "enabled": True},
            {"id": "b", "label": "B", "mode": "hold", "key": "F8", "enabled": True},
        ]
        with self.assertRaises(ValueError):
            shortcuts.normalize_shortcuts(colliding)

    def test_normalize_accepts_kde_portable_keys_like_arrows_turkish_and_media(self) -> None:
        raw = [
            {"id": "k1", "label": "Ok", "mode": "toggle", "key": "Alt+Left", "qt_key": 0x08000012, "enabled": True},
            {"id": "k2", "label": "TR", "mode": "hold", "key": "Meta+Ö", "qt_key": 0x100000D6, "enabled": True},
            {"id": "k3", "label": "Medya", "mode": "abort", "key": "Media Play", "qt_key": 0x01000080, "enabled": True},
        ]
        by_id = {e["id"]: e for e in shortcuts.normalize_shortcuts(raw)}
        self.assertEqual(by_id["k1"]["key"], "Alt+Left")
        self.assertEqual(by_id["k2"]["key"], "Meta+Ö")
        self.assertEqual(by_id["k3"]["key"], "Media Play")

    def test_sync_kde_shortcuts_skips_occupied_and_unregisters_disabled(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            joined = " ".join(cmd)
            if "globalShortcutAvailable" in joined and str(shortcuts.parse_shortcut_to_qt("F8")) in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout="(false,)\n", stderr="")
            if "globalShortcutAvailable" in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout="(true,)\n", stderr="")
            if "shortcutKeys" in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout="(@a(ai) [],)\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        entries = [
            {"id": "default-toggle", "label": "Toggle", "mode": "toggle", "key": "Meta+Space",
             "qt_key": shortcuts.parse_shortcut_to_qt("Meta+Space"), "enabled": False, "builtin": True},
            {"id": "occupied", "label": "Dolu", "mode": "hold", "key": "F8",
             "qt_key": shortcuts.parse_shortcut_to_qt("F8"), "enabled": True, "builtin": False},
            {"id": "free", "label": "Serbest", "mode": "hold", "key": "F9",
             "qt_key": shortcuts.parse_shortcut_to_qt("F9"), "enabled": True, "builtin": False},
        ]
        skipped = shortcuts.sync_kde_shortcuts(entries, runner=fake_run)
        self.assertEqual(skipped, ["F8"])
        joined_all = "\n".join(" ".join(c) for c in calls)
        self.assertIn("unregister susmus default-toggle", joined_all)
        self.assertIn("doRegister", joined_all)
        self.assertIn("free", joined_all)

    def test_register_kde_actions_sets_defaults_and_empty_ptt(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            joined = " ".join(cmd)
            if "globalShortcutAvailable" in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout="(true,)\n", stderr="")
            if "shortcutKeys" in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout="(@a(ai) [],)\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        skipped = shortcuts.register_kde_actions(runner=fake_run)
        self.assertEqual(skipped, [])
        joined_all = "\n".join(" ".join(c) for c in calls)
        self.assertIn("toggle", joined_all)
        self.assertIn("abort", joined_all)
        self.assertIn("push-to-talk", joined_all)
        # Default flags=10 (SetPresent|IsDefault) and autoload flags=2 must both be used.
        self.assertTrue(any("setShortcutKeys" in " ".join(c) and c[-1] == "10" for c in calls))
        self.assertTrue(any("setShortcutKeys" in " ".join(c) and c[-1] == "2" for c in calls))
        self.assertTrue(any("push-to-talk" in " ".join(c) and "@a(ai) []" in c and c[-1] == "10" for c in calls))


class DaemonUnifiedShortcutCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
        self.old_xdg_rt = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "cfg")
        rt = self.root / "rt"
        rt.mkdir(mode=0o700)
        os.environ["XDG_RUNTIME_DIR"] = str(rt)
        self.daemon = runtime.SusmusDaemon()

    def tearDown(self) -> None:
        if self.old_xdg_cfg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_xdg_cfg
        if self.old_xdg_rt is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_xdg_rt
        self.tmp.cleanup()

    def test_daemon_handles_toggle_hold_abort_and_ignores_disabled(self) -> None:
        cfg_dir = self.root / "cfg/susmus"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.json").write_text(json.dumps({
            "typer": "paste",
            "push_to_talk": "kde",
            "quiet_osd": "kde",
            "shortcuts": [
                {"id": "default-toggle", "label": "T", "mode": "toggle", "key": "Meta+Space", "enabled": False},
                {"id": "custom-toggle", "label": "CT", "mode": "toggle", "key": "F9", "enabled": True},
                {"id": "custom-hold", "label": "CH", "mode": "hold", "key": "F10", "enabled": True},
                {"id": "default-abort", "label": "A", "mode": "abort", "key": "Meta+Shift+Space", "enabled": True},
            ],
        }), encoding="utf-8")

        commands: list[str] = []

        def fake_cmd(cmd: str) -> str:
            commands.append(cmd)
            if cmd == "toggle":
                self.daemon.state = "recording" if self.daemon.state == "idle" else "idle"
            elif cmd == "abort":
                self.daemon.state = "idle"
            return "ok"

        with patch.object(self.daemon, "_handle_command", side_effect=fake_cmd):
            # Disabled default-toggle must do nothing
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutPressed ('susmus', 'default-toggle', int64 0)")
            self.assertEqual(commands, [])

            # Custom toggle
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutPressed ('susmus', 'custom-toggle', int64 0)")
            # Abort
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutPressed ('susmus', 'default-abort', int64 0)")
            # Custom hold press + release
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutPressed ('susmus', 'custom-hold', int64 0)")
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutReleased ('susmus', 'custom-hold', int64 0)")

        self.assertEqual(commands, ["toggle", "abort", "toggle", "toggle"])
