"""Exercise the shipped single file outside the checkout; no host deployment."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from tools.build_standalone import FILES, build


# The real bundled/installed code runs. Only platform, dependencies, downloads
# and systemd are replaced; source copying, config, service and removal are real.
LIFECYCLE_HARNESS = '''
import builtins, importlib, pathlib, runpy, sys
original_import = builtins.__import__
def fixture_import(name, *args, **kwargs):
    module = original_import(name, *args, **kwargs)
    if name == "susmus_app.runtime":
        installer = importlib.import_module("susmus_app.setup")
        installer._check_platform = lambda: "niri"
        installer._missing_packages = lambda *args: []
        def download(label, target, url, digest, size):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"synthetic model")
        installer._download = download
    return module
builtins.__import__ = fixture_import
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''


class StandaloneCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="susmus-single-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "commands"
        self.bin.mkdir()
        systemctl = self.bin / "systemctl"
        systemctl.write_text(
            "#!/usr/bin/python3\nimport json, os, sys\n"
            "with open(os.environ['TEST_SYSTEMCTL_LOG'], 'a') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        systemctl.chmod(0o700)
        self.env = dict(os.environ, HOME=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / ".config"),
                        XDG_DATA_HOME=str(self.home / ".local/share"),
                        XDG_RUNTIME_DIR=str(self.root / "runtime"),
                        WAYLAND_DISPLAY="wayland-fixture",
                        PATH=str(self.bin) + os.pathsep + os.defpath,
                        PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1",
                        TEST_SYSTEMCTL_LOG=str(self.root / "systemctl.jsonl"))
        self.artifact = build(self.root / "delivery" / "susmus.py")

    def run_file(self, path, *args, lifecycle=False):
        command = [sys.executable]
        if lifecycle:
            command += ["-c", LIFECYCLE_HARNESS]
        command += [str(path), *args]
        return subprocess.run(command, cwd=self.root, env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)

    def test_only_reviewed_source_and_license_are_bundled_reproducibly(self):
        with zipfile.ZipFile(self.artifact) as bundle:
            self.assertEqual(set(bundle.namelist()), set(FILES) | {"__main__.py"})
            self.assertIn(b"GNU AFFERO GENERAL PUBLIC LICENSE", bundle.read("LICENSE"))
        other = build(self.root / "second.py")
        self.assertEqual(hashlib.sha256(self.artifact.read_bytes()).digest(),
                         hashlib.sha256(other.read_bytes()).digest())

    def test_relocated_executable_help_needs_no_checkout_or_installed_modules(self):
        moved = self.root / "a different directory" / "susmus.py"
        moved.parent.mkdir()
        shutil.move(self.artifact, moved)
        result = subprocess.run([str(moved), "--help"], cwd=self.root, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uninstall", result.stdout)
        self.assertFalse((self.home / ".local/lib/susmus").exists())

    def test_invalid_command_does_not_install(self):
        result = self.run_file(self.artifact, "unexpected")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.home / ".local/lib/susmus").exists())

    def test_output_symlink_does_not_overwrite_unrelated_target(self):
        sentinel = self.root / "unrelated.txt"
        sentinel.write_text("preserve")
        output = self.root / "linked.py"
        output.symlink_to(sentinel)
        build(output)
        self.assertEqual(sentinel.read_text(), "preserve")
        self.assertFalse(output.is_symlink())
        self.assertTrue(zipfile.is_zipfile(output))

    def test_install_rerun_and_remove_without_original_bundle(self):
        moved = self.root / "renamed delivery" / "installer.py"
        moved.parent.mkdir()
        shutil.move(self.artifact, moved)
        self.artifact = moved
        installed = self.run_file(self.artifact, lifecycle=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        launcher = self.home / ".local/bin/susmus"
        package = self.home / ".local/lib/susmus/susmus_app"
        data = self.home / ".local/share/susmus"
        config = self.home / ".config/susmus"
        unit = self.home / ".config/systemd/user/susmus.service"
        with zipfile.ZipFile(self.artifact) as bundle:
            self.assertEqual((package / "runtime.py").read_bytes(),
                             bundle.read("susmus_app/runtime.py"))
            self.assertEqual((data / "LICENSE").read_bytes(), bundle.read("LICENSE"))
        self.assertNotIn("@SUSMUS_", unit.read_text())
        self.assertNotIn(str(self.root / "delivery"), launcher.read_text())
        self.artifact.unlink()
        settings = json.loads((config / "config.json").read_text())
        settings["language"] = "en"
        (config / "config.json").write_text(json.dumps(settings))
        rerun = self.run_file(launcher, "setup", lifecycle=True)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(json.loads((config / "config.json").read_text())["language"], "en")
        unrelated = config / "user-notes.txt"
        unrelated.write_text("preserve")
        removed = self.run_file(launcher, "uninstall", lifecycle=True)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(unrelated.read_text(), "preserve")
        self.assertFalse(launcher.exists())
        self.assertFalse(unit.exists())
        self.assertFalse(data.exists())
        self.assertFalse(package.parent.exists())
        commands = [json.loads(line) for line in
                    (self.root / "systemctl.jsonl").read_text().splitlines()]
        self.assertIn(["--user", "restart", "susmus.service"], commands)
        self.assertIn(["--user", "stop", "susmus.service"], commands)
        self.assertFalse(list(self.root.rglob("*.wav")))
        self.assertFalse(list(self.root.rglob("__pycache__")))

    def test_bundle_can_remove_install_and_remove_again(self):
        installed = self.run_file(self.artifact, "setup", lifecycle=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for _ in range(2):
            removed = self.run_file(self.artifact, "uninstall", lifecycle=True)
            self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse((self.home / ".local/lib/susmus").exists())


if __name__ == "__main__":
    unittest.main()
