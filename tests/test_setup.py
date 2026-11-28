"""Installation behavior with tiny local model fixtures and mocked systemd."""
import hashlib
import importlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from susmus_app import setup as installer
from susmus_app.runtime import _acceptable_cleanup, _turkish_error


class SetupCase(unittest.TestCase):
    def test_wireplumber_policy_selects_capture_target_without_wpctl_dependency(self):
        self.assertNotIn("wpctl", installer.PACKAGES)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="susmus-setup-test-")
        self.root = Path(self.tmp.name)
        self.paths = dict(DATA_DIR=self.root / "data", LIB_DIR=self.root / "lib",
                          CONFIG_DIR=self.root / "config", BIN_DIR=self.root / "bin",
                          CONFIG_PATH=self.root / "config/config.json",
                          SERVICE_DIR=self.root / "systemd",
                          SERVICE_PATH=self.root / "systemd/susmus.service",
                          QUIET_UNIT_PATH=self.root / "systemd/susmus-quiet-osd.service",
                          APPLICATIONS_DIR=self.root / "applications")
        self.patch = patch.multiple(installer, **self.paths)
        self.patch.start()
        # Guard: no installer path may still point into the developer's real home.
        for name in dir(installer):
            value = getattr(installer, name)
            if (name.endswith(("_DIR", "_PATH")) and isinstance(value, Path)
                    and str(value).startswith(str(Path.home()))):
                self.fail(f"{name} is not redirected to the test directory")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.patch.stop)

    def test_atomic_verified_download_and_idempotence(self):
        body = b"synthetic model bytes"
        target = self.root / "model.bin"
        digest = hashlib.sha256(body).hexdigest()
        with patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(body)) as get:
            installer._download("test", target, "https://example.invalid/model", digest, len(body))
            installer._download("test", target, "https://example.invalid/model", digest, len(body))
            self.assertEqual(get.call_count, 1)
        self.assertEqual(target.read_bytes(), body)
        self.assertFalse(list(self.root.glob("*.part")))

    def test_bad_hash_leaves_no_model_or_partial(self):
        target = self.root / "model.bin"
        with patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(b"bad")):
            with self.assertRaises(RuntimeError):
                installer._download("test", target, "https://example.invalid/model", "0" * 64, 3)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob("*.part")))

    def test_install_rerun_from_installed_code_and_uninstall(self):
        installer._install_program()
        installer._write_config()
        installer._install_service()
        installer._install_launchers()
        config = {"speech_model": "/custom/model", "editor_model": "/custom/editor", "language": "tr"}
        installer.CONFIG_PATH.write_text(json.dumps(config))
        with patch.object(installer, "PACKAGE_ROOT", installer.LIB_DIR / "susmus_app"), \
             patch.object(installer, "REPO_ROOT", installer.LIB_DIR):
            installer._install_program()
            installer._install_service()
            installer._write_config()
        self.assertEqual(json.loads(installer.CONFIG_PATH.read_text()), config)
        installed_service = installer.SERVICE_PATH.read_text()
        self.assertIn("ProtectHome=tmpfs", installed_service)
        self.assertIn("-%t/bus", installed_service)
        self.assertNotIn("@SUSMUS_", installed_service)
        self.assertTrue((installer.BIN_DIR / "susmusd").stat().st_mode & 0o100)
        sibling = self.root / "unrelated"
        sibling.write_text("preserve")
        with patch.object(installer, "_run"):
            installer.uninstall()
            installer.uninstall()
        self.assertEqual(sibling.read_text(), "preserve")
        for path in (installer.LIB_DIR, installer.DATA_DIR, installer.CONFIG_DIR, installer.SERVICE_PATH):
            self.assertFalse(path.exists())

    def test_failed_staged_copy_preserves_previous_install(self):
        destination = installer.LIB_DIR / "susmus_app"
        destination.mkdir(parents=True)
        previous = destination / "runtime.py"
        previous.write_text("previous install")
        with patch.object(installer.shutil, "copytree", side_effect=OSError("copy failed")):
            with self.assertRaisesRegex(OSError, "copy failed"):
                installer._install_program()
        self.assertEqual(previous.read_text(), "previous install")
        self.assertEqual(list(installer.LIB_DIR.glob(".susmus_app.stage-*")), [])

    def test_failed_staged_rename_restores_previous_install(self):
        destination = installer.LIB_DIR / "susmus_app"
        destination.mkdir(parents=True)
        previous = destination / "runtime.py"
        previous.write_text("previous install")
        replace = installer.os.replace

        def fail_staged_rename(source, target):
            if Path(source).name.startswith(".susmus_app.stage-") and Path(target) == destination:
                raise OSError("rename failed")
            return replace(source, target)

        with patch.object(installer.os, "replace", side_effect=fail_staged_rename):
            with self.assertRaisesRegex(OSError, "rename failed"):
                installer._install_program()
        self.assertEqual(previous.read_text(), "previous install")
        self.assertEqual(list(installer.LIB_DIR.glob(".susmus_app.backup-*")), [])

    def test_uninstall_preserves_unrelated_config_files(self):
        installer.CONFIG_DIR.mkdir(parents=True)
        installer.CONFIG_PATH.write_text("{}")
        extra = installer.CONFIG_DIR / "notes.txt"
        extra.write_text("keep")
        with patch.object(installer, "_run"):
            installer.uninstall()
        self.assertFalse(installer.CONFIG_PATH.exists())
        self.assertEqual(extra.read_text(), "keep")
        self.assertTrue(installer.CONFIG_DIR.is_dir())

    def test_uninstall_unlinks_app_directory_symlink_without_following(self):
        external = self.root / "external"
        external.mkdir()
        marker = external / "keep.txt"
        marker.write_text("keep")
        installer.LIB_DIR.parent.mkdir(parents=True, exist_ok=True)
        installer.LIB_DIR.symlink_to(external, target_is_directory=True)
        with patch.object(installer, "_run"):
            installer.uninstall()
        self.assertFalse(installer.LIB_DIR.is_symlink())
        self.assertEqual(marker.read_text(), "keep")

    def test_uninstall_rejects_root_before_removing_files(self):
        installer.DATA_DIR.mkdir(parents=True)
        marker = installer.DATA_DIR / "keep.txt"
        marker.write_text("keep")
        with patch.object(installer.os, "getuid", return_value=0), \
             patch.object(installer, "_run") as run:
            with self.assertRaisesRegex(RuntimeError, "root olarak değil"):
                installer.uninstall()
        run.assert_not_called()
        self.assertEqual(marker.read_text(), "keep")

    def test_setup_failure_is_nonzero(self):
        with patch.object(installer, "_check_platform", side_effect=RuntimeError("bad platform")):
            with self.assertRaises(SystemExit):
                installer.setup()

    def test_setup_removes_old_pinned_audio_source(self):
        installer.CONFIG_PATH.parent.mkdir(parents=True)
        config = {"speech_model": "/custom/speech", "editor_model": "/custom/editor",
                  "language": "tr", "audio_source": "bluez_input.old-headset"}
        installer.CONFIG_PATH.write_text(json.dumps(config))
        installer._write_config()
        updated = json.loads(installer.CONFIG_PATH.read_text())
        self.assertNotIn("audio_source", updated)
        self.assertEqual(updated["speech_model"], "/custom/speech")
        self.assertEqual(updated["editor_model"], "/custom/editor")

    def test_service_binds_current_wayland_socket_only(self):
        runtime = self.root / "runtime"
        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(runtime),
                                       "WAYLAND_DISPLAY": "wayland-test"}):
            installer._install_service()
        service = self.paths["SERVICE_PATH"].read_text()
        self.assertIn("ProtectHome=tmpfs", service)
        self.assertIn('BindReadOnlyPaths=-"' + str(runtime / "wayland-test") + '"', service)
        self.assertNotIn("BindReadOnlyPaths=-" + str(runtime) + "\n", service)

    def test_service_uses_relocated_xdg_paths(self):
        data = self.root / "XDG data%local" / "susmus"
        config = self.root / "XDG config" / "susmus"
        library = self.root / "local lib" / "susmus"
        binary = self.root / "local bin"
        with patch.multiple(installer, DATA_DIR=data, CONFIG_DIR=config,
                            CONFIG_PATH=config / "config.json", LIB_DIR=library, BIN_DIR=binary), \
             patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(self.root / "runtime"),
                                        "WAYLAND_DISPLAY": "wayland-test"}):
            installer._install_service()
        service = self.paths["SERVICE_PATH"].read_text()
        self.assertIn('ExecStart="' + str(binary / "susmusd") + '"', service)
        self.assertIn('"' + str(library) + '"', service)
        self.assertIn('"' + str(config) + '"', service)
        self.assertIn('"' + str(data / "models").replace("%", "%%") + '"', service)
        self.assertIn('Environment="XDG_CONFIG_HOME=' + str(config.parent) + '"', service)
        self.assertIn('Environment="XDG_DATA_HOME=' + str(data.parent).replace("%", "%%") + '"', service)
        self.assertNotIn("%h/.local/bin/susmusd", service)
        self.assertNotIn("%h/.config/susmus", service)

    def test_custom_model_path_escapes_literal_percent(self):
        model = self.root / "models%literal" / "speech.bin"
        model.parent.mkdir(parents=True)
        model.write_bytes(b"synthetic")
        self.paths["CONFIG_PATH"].parent.mkdir(parents=True)
        self.paths["CONFIG_PATH"].write_text(json.dumps({"speech_model": str(model)}))
        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(self.root / "runtime"),
                                       "WAYLAND_DISPLAY": "wayland-test"}):
            installer._install_service()
        service = self.paths["SERVICE_PATH"].read_text()
        self.assertIn('BindReadOnlyPaths="' + str(model).replace("%", "%%") + '"', service)

    def test_run_sets_bounded_timeout(self):
        timeout = installer.subprocess.TimeoutExpired(["command"], 10)
        with patch.object(installer.subprocess, "run", side_effect=timeout) as run:
            with self.assertRaises(installer.subprocess.TimeoutExpired):
                installer._run(["command"])
        self.assertEqual(run.call_args.kwargs["timeout"], 10)

    def test_platform_refuses_without_niri_session_before_install_mutation(self):
        env = {"WAYLAND_DISPLAY": "wayland-1", "XDG_RUNTIME_DIR": str(self.root / "runtime")}
        with patch.object(installer.os, "getuid", return_value=1000), \
             patch.object(installer.Path, "exists", autospec=True,
                          side_effect=lambda path: str(path) == "/etc/arch-release"), \
             patch.dict("os.environ", env, clear=True), \
             patch.object(installer.shutil, "which", return_value="/usr/bin/niri"), \
             patch.object(installer, "_install_packages") as packages, \
             patch.object(installer, "_download") as download:
            with self.assertRaisesRegex(SystemExit, "Niri veya KDE Plasma"):
                installer.setup()
            packages.assert_not_called()
            download.assert_not_called()

    def test_platform_requires_successful_niri_version_probe(self):
        env = {"WAYLAND_DISPLAY": "wayland-1", "NIRI_SOCKET": "/run/user/1000/niri.sock",
               "XDG_RUNTIME_DIR": str(self.root / "runtime")}
        with patch.object(installer.os, "getuid", return_value=1000), \
             patch.object(installer.Path, "exists", autospec=True,
                          side_effect=lambda path: str(path) == "/etc/arch-release"), \
             patch.dict("os.environ", env, clear=True), \
             patch.object(installer.shutil, "which", return_value="/usr/bin/niri"), \
             patch.object(installer, "_run", side_effect=installer.subprocess.TimeoutExpired(
                 ["niri", "msg"], 10)) as run:
            with self.assertRaisesRegex(RuntimeError, "Niri oturumu doğrulanamadı"):
                installer._check_platform()
        self.assertEqual(run.call_args.args[0], ["niri", "msg", "--json", "version"])

    def test_service_binds_only_configured_custom_model_files(self):
        speech = self.root / "models with spaces" / "speech.bin"
        editor = self.root / "private" / "editor.gguf"
        other = self.root / "private" / "unrelated.txt"
        speech.parent.mkdir(parents=True)
        editor.parent.mkdir()
        speech.write_bytes(b"synthetic")
        editor.write_bytes(b"synthetic")
        other.write_bytes(b"private")
        self.paths["CONFIG_PATH"].parent.mkdir(parents=True)
        self.paths["CONFIG_PATH"].write_text(json.dumps(
            {"speech_model": str(speech), "editor_model": str(editor)}))
        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(self.root / "runtime"),
                                       "WAYLAND_DISPLAY": "wayland-test"}):
            installer._install_service()
        service = self.paths["SERVICE_PATH"].read_text()
        self.assertIn('BindReadOnlyPaths="' + str(speech) + '"', service)
        self.assertIn('BindReadOnlyPaths="' + str(editor) + '"', service)
        self.assertNotIn(str(other), service)

    def test_kde_session_is_detected_and_niri_preferred_when_present(self):
        with patch.dict("os.environ", {"XDG_CURRENT_DESKTOP": "KDE"}, clear=True):
            self.assertEqual(installer._detect_desktop(), "kde")
        with patch.dict("os.environ", {"XDG_CURRENT_DESKTOP": "KDE",
                                       "NIRI_SOCKET": "/run/user/1000/niri.sock"}, clear=True):
            self.assertEqual(installer._detect_desktop(), "niri")
        with patch.dict("os.environ", {"XDG_CURRENT_DESKTOP": "GNOME"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Niri veya KDE Plasma"):
                installer._detect_desktop()

    def test_kde_needs_clipboard_not_wtype(self):
        with patch.object(installer.shutil, "which", return_value=None), \
             patch.object(installer.Path, "is_file", return_value=True):
            kde = installer._missing_packages("kde")
            niri = installer._missing_packages("niri")
        self.assertIn("wl-clipboard", kde)
        self.assertNotIn("wtype", kde)
        self.assertIn("wtype", niri)
        self.assertNotIn("wl-clipboard", niri)

    def test_kde_config_selects_paste_and_keeps_user_choices(self):
        installer._write_config("kde")
        config = json.loads(self.paths["CONFIG_PATH"].read_text())
        self.assertEqual((config["typer"], config["push_to_talk"]), ("paste", "kde"))
        config["language"] = "en"
        self.paths["CONFIG_PATH"].write_text(json.dumps(config))
        installer._write_config("niri")
        config = json.loads(self.paths["CONFIG_PATH"].read_text())
        self.assertEqual((config["typer"], config["language"], config["push_to_talk"]),
                         ("wtype", "en", "off"))

    def test_kde_service_allows_only_uinput_in_addition(self):
        env = {"XDG_RUNTIME_DIR": str(self.root / "runtime"), "WAYLAND_DISPLAY": "wayland-test"}
        with patch.dict("os.environ", env):
            installer._install_service("niri")
            niri = self.paths["SERVICE_PATH"].read_text()
            installer._install_service("kde")
            kde = self.paths["SERVICE_PATH"].read_text()
        self.assertNotIn("/dev/uinput", niri)
        self.assertEqual(kde.replace("DeviceAllow=/dev/uinput rw\n", ""), niri)
        self.assertIn("DevicePolicy=closed", kde)

    def test_kde_shortcuts_never_take_an_occupied_key(self):
        calls = []

        def fake(method, *args):
            calls.append(method)
            if method == "globalShortcutAvailable":
                return "(true,)" if "301989920" in args[0] else "(false,)"
            if method == "shortcutKeys":
                return "([([301989920, 0, 0, 0],)],)" if "abort" in args[0] else "(@a(ai) [],)"
            return "()"

        with patch.object(installer, "_kglobalaccel", side_effect=fake), \
             patch.object(installer, "_component_active", return_value="(true,)"), \
             patch.object(installer, "_run") as run:
            skipped = installer._install_kde_shortcuts()
        self.assertEqual(skipped, ["Meta+Space"])
        self.assertEqual(calls.count("setShortcutKeys"), 1)
        self.assertNotIn("setForeignShortcutKeys", calls)
        desktop = (self.paths["APPLICATIONS_DIR"] / "susmus-toggle.desktop").read_text()
        self.assertIn("Exec=" + str(self.paths["BIN_DIR"] / "susmus") + " toggle\n", desktop)
        self.assertEqual(run.call_count, 1)

    def test_kde_installs_quiet_osd_unit_and_niri_removes_it(self):
        self.paths["SERVICE_DIR"].mkdir(parents=True)
        path = self.paths["QUIET_UNIT_PATH"]
        if True:
            installer._install_quiet_unit("kde")
            unit = path.read_text()
            self.assertIn('ExecStart="' + str(self.paths["BIN_DIR"] / "susmus") + '" osd-quiet', unit)
            self.assertIn("PartOf=susmus.service", unit)
            installer._install_quiet_unit("niri")
            self.assertFalse(path.exists())

    def test_quiet_osd_restores_exact_original_values(self):
        from susmus_app import quiet
        store = {"VolumeOsd": "true"}
        writes = []

        def fake_config(*args):
            key = args[args.index("--key") + 1]
            if args[0] == "kreadconfig6":
                return store.get(key, quiet.ABSENT)
            if "--delete" in args:
                store.pop(key, None)
            else:
                store[key] = args[-1]
            writes.append((key, store.get(key)))
            return ""

        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(self.root)}), \
             patch.object(quiet, "_config", side_effect=fake_config):
            quiet.osd_quiet()
            quiet.osd_quiet()  # second call keeps the first saved originals
            self.assertEqual(store, {"VolumeOsd": "false", "DefaultOutputDeviceOsd": "false"})
            quiet.osd_restore()
            quiet.osd_restore()
        self.assertEqual(store, {"VolumeOsd": "true"})
        self.assertFalse((self.root / "susmus-osd-restore.json").exists())

    def test_paste_typer_config_is_validated(self):
        from susmus_app import runtime
        config_dir = self.root / "xdg" / "susmus"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(json.dumps({"typer": "paste"}))
        with patch.dict("os.environ", {"XDG_CONFIG_HOME": str(self.root / "xdg")}):
            self.assertEqual(runtime._read_config()["typer"], "paste")
            (config_dir / "config.json").write_text(json.dumps({"typer": "xdotool"}))
            with self.assertRaisesRegex(runtime.RuntimeErrorMessage, "typer"):
                runtime._read_config()

    def test_service_rejects_wayland_socket_outside_runtime_directory(self):
        with patch.dict("os.environ", {"XDG_RUNTIME_DIR": str(self.root / "runtime"),
                                       "WAYLAND_DISPLAY": "/tmp/other-session.sock"}):
            with self.assertRaisesRegex(RuntimeError, "XDG_RUNTIME_DIR"):
                installer._wayland_socket_path()

    def test_silent_warning_is_short_and_does_not_assume_a_mic(self):
        warning = _turkish_error("recording was silent")
        self.assertEqual(warning, "Ses algılanamadı")
        self.assertLessEqual(len(warning), 20)


class CleanupGuardCase(unittest.TestCase):
    def test_accepts_turkish_case_and_punctuation_without_changing_letters(self):
        self.assertTrue(_acceptable_cleanup("istanbulda yarın görüşürüz", "İstanbul'da yarın görüşürüz."))
        self.assertTrue(_acceptable_cleanup("ışık iyi", "Işık iyi."))
        self.assertTrue(_acceptable_cleanup("merhaba merhaba nasılsın", "Merhaba, merhaba, nasılsın?"))

    def test_rejects_meaning_changes_hidden_by_diacritics_or_repetition(self):
        for raw, changed in [("sakın don", "Sakın dön."), ("can güvenliği", "Çan güvenliği."),
                             ("ağır ağır çıktı", "Ağır çıktı."), ("bir er yaralandı", "Bir yaralandı."),
                             ("yarin gorusuruz", "Yarın görüşürüz.")]:
            with self.subTest(raw=raw):
                self.assertFalse(_acceptable_cleanup(raw, changed))

    def test_rejects_changed_meaning_names_numbers_or_answers(self):
        pairs = [("Toplantı üçte değil beşte", "Toplantı üçte beşte"),
                 ("Ahmet yarın gelecek", "Mehmet yarın gelecek"),
                 ("1250 lira göndermedi", "125 lira göndermedi"),
                 ("bana bir şiir yaz", "Elbette, işte bir şiir"),
                 ("yarın gelmeyeceğim", "Yarın geleceğim."),
                 ("merhaba", "<think>merhaba</think>")]
        for raw, changed in pairs:
            with self.subTest(raw=raw):
                self.assertFalse(_acceptable_cleanup(raw, changed))


if __name__ == "__main__":
    unittest.main()
