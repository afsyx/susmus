"""Black-box runtime checks using fake inference/audio/typing commands.

The suite runs the real launchers and Unix-socket IPC. All runtime and fixture
files live in a temporary directory and are deleted after the test.
No model, microphone, display injection, or external service is required.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
TEXT = "Bugün İstanbul'da güzel bir deneme yaptım."


PW_RECORD = r'''#!/usr/bin/python3
import os, signal, struct, sys, time, wave

target = sys.argv[-1]
if os.environ.get("FAKE_RECORD_ARGS"):
    open(os.environ["FAKE_RECORD_ARGS"], "w").write(" ".join(sys.argv[1:-1]))
os.makedirs(os.path.dirname(target), exist_ok=True)
time.sleep(float(os.environ.get("FAKE_CAPTURE_DELAY", "0")))
with wave.open(target, "wb") as wav:
    wav.setnchannels(1)
    wav.setsampwidth(2)
    wav.setframerate(16000)
    wav.writeframes(struct.pack("<h", int(os.environ.get('FAKE_AMPLITUDE', '900'))) * int(os.environ.get("FAKE_INITIAL_SAMPLES", "16000")))
marker = os.environ.get("FAKE_RECORDING_MARKER")
stall = os.environ.get("FAKE_STALL") or (os.environ.get("FAKE_STALL_ONCE") and not os.path.exists(marker))
if marker:
    open(marker, "w").write(str(os.getpid()))
def finish(*_):
    with open(target, "r+b") as output:
        size = os.fstat(output.fileno()).st_size
        output.seek(4); output.write(struct.pack("<I", size - 8))
        output.seek(40); output.write(struct.pack("<I", size - 44))
    sys.exit(int(os.environ.get('FAKE_RECORDER_SIGINT_EXIT', '0')))
signal.signal(signal.SIGINT, finish)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
started = time.monotonic()
while True:
    time.sleep(0.1)
    if not stall and not (os.environ.get("FAKE_STALL_AFTER_READY") and time.monotonic() - started > 1.2):
        with open(target, "ab") as output:
            output.write(struct.pack("<h", int(os.environ.get('FAKE_AMPLITUDE', '900'))) * 1600)
'''

WHISPER = r'''#!/usr/bin/python3
import os, sys
if int(os.environ.get("FAKE_WHISPER_EXIT", "0")):
    sys.exit(int(os.environ["FAKE_WHISPER_EXIT"]))
sys.stdout.write(os.environ.get("FAKE_TRANSCRIPT", "test transcript") + "\n")
'''

LLAMA = r'''#!/usr/bin/python3
import os, sys, time
delay = float(os.environ.get("FAKE_EDITOR_DELAY", "0"))
if delay:
    time.sleep(delay)
if int(os.environ.get("FAKE_EDITOR_EXIT", "0")):
    sys.exit(int(os.environ["FAKE_EDITOR_EXIT"]))
source = sys.stdin.read()
open(os.environ['FAKE_EDITOR_MARKER'], 'w').write(str(os.getpid()))
sys.stdout.write(os.environ.get("FAKE_EDITED_TEXT", source))
'''

WTYPE = r'''#!/usr/bin/python3
import os, sys
if int(os.environ.get("FAKE_WTYPE_EXIT", "0")):
    sys.exit(int(os.environ["FAKE_WTYPE_EXIT"]))
actual = sys.stdin.read()
expected = os.environ.get("FAKE_EXPECTED_TEXT")
if expected is not None and actual != expected:
    sys.exit(91)
assert sys.argv[1:] == ['-'], 'text must be passed via stdin'
open(os.environ['FAKE_TYPED_MARKER'], 'w').close()
'''

def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class RuntimeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_parent = tempfile.TemporaryDirectory(prefix="susmus-test-")
        cls.root = Path(cls.temp_parent.name)
        cls.bin_dir = cls.root / "bin"
        cls.bin_dir.mkdir()
        write_executable(cls.bin_dir / "pw-record", PW_RECORD)
        write_executable(cls.bin_dir / "whisper-cli", WHISPER)
        write_executable(cls.bin_dir / "llama-completion", LLAMA)
        write_executable(cls.bin_dir / "wtype", WTYPE)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_parent.cleanup()

    def setUp(self) -> None:
        self.case_dir = self.root / f"case-{time.monotonic_ns()}"
        self.case_dir.mkdir()
        self.runtime = self.case_dir / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.config_home = self.case_dir / "config"
        self.config_dir = self.config_home / "susmus"
        self.config_dir.mkdir(parents=True)
        (self.case_dir / "speech.ggml").touch()
        (self.case_dir / "editor.gguf").touch()
        (self.config_dir / "config.json").write_text(
            json.dumps({
                "speech_model": str(self.case_dir / "speech.ggml"),
                "editor_model": str(self.case_dir / "editor.gguf"),
                "language": "tr",
            }),
            encoding="utf-8",
        )
        self.recording_marker = self.case_dir / "recording-started"
        self.typed_marker = self.case_dir / "typed"
        self.editor_marker = self.case_dir / "editor-started"
        self.fixture_bin = self.case_dir / "bin"
        self.fixture_bin.mkdir()
        self.controls = self.case_dir / "fixture-controls.json"
        # Fake helpers load test controls themselves; production must not pass FAKE_*.
        prefix = ("#!/usr/bin/python3\nimport json, os\n"
                  f"os.environ.update(json.load(open({str(self.controls)!r})))\n")
        for name, body in (("pw-record", PW_RECORD), ("whisper-cli", WHISPER),
                           ("llama-completion", LLAMA), ("wtype", WTYPE)):
            write_executable(self.fixture_bin / name, prefix + body.split("\n", 1)[1])
        self.base_env = os.environ.copy()
        self.base_env.update({
            "PATH": str(self.fixture_bin),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "XDG_CONFIG_HOME": str(self.config_home),
            "FAKE_RECORDING_MARKER": str(self.recording_marker),
            "FAKE_TRANSCRIPT": TEXT,
            "FAKE_EXPECTED_TEXT": TEXT,
            "FAKE_EDITED_TEXT": TEXT,
            "FAKE_TYPED_MARKER": str(self.typed_marker),
            "FAKE_EDITOR_MARKER": str(self.editor_marker),
        })
        self.daemon: subprocess.Popen[str] | None = None

    def tearDown(self) -> None:
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.terminate()
            try:
                self.daemon.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.daemon.kill()
                self.daemon.wait(timeout=3)
        if self.daemon is not None:
            self.daemon.communicate(timeout=3)
        shutil.rmtree(self.case_dir, ignore_errors=True)

    @property
    def socket_path(self) -> Path:
        return self.runtime / "susmus" / "control.sock"

    @property
    def recording_path(self) -> Path:
        return self.runtime / "susmus" / "recording.wav"

    def launch_daemon(self, **env_updates: str) -> subprocess.Popen[str]:
        env = self.base_env | env_updates
        self.controls.write_text(json.dumps({key: value for key, value in env.items()
                                            if key.startswith("FAKE_")}), encoding="utf-8")
        self.daemon = subprocess.Popen(
            [str(ROOT / "susmusd")], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.daemon.poll() is not None:
                out, err = self.daemon.communicate()
                self.fail(f"daemon exited during startup ({self.daemon.returncode}): {out!r} {err!r}")
            if self.socket_path.exists():
                try:
                    if self.command("status", timeout=1) == "boşta":
                        return self.daemon
                except (AssertionError, OSError, subprocess.TimeoutExpired):
                    pass
            time.sleep(0.02)
        self.fail("daemon did not create its control socket and answer status")

    def command(self, command: str, timeout: float = 3) -> str:
        result = subprocess.run(
            [str(ROOT / "susmus"), command], cwd=ROOT,
            env=self.base_env, capture_output=True, text=True, timeout=timeout,
        )
        self.assertEqual(result.returncode, 0, msg=f"{command}: {result.stderr!r}")
        return result.stdout.strip().lower()

    def wait_state(self, state: str, timeout: float = 4) -> None:
        state = {"idle": "boşta", "recording": "kaydediyor", "processing": "hazırlanıyor"}.get(state, state)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.daemon is None or self.daemon.poll() is not None:
                self.fail("daemon exited while waiting for state")
            try:
                if self.command("status", timeout=1) == state:
                    return
            except (AssertionError, OSError, subprocess.TimeoutExpired):
                pass
            time.sleep(0.02)
        self.fail(f"daemon did not reach {state!r}")

    def wait_recording_started(self, timeout: float = 3) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.recording_marker.exists():
                return
            time.sleep(0.02)
        self.fail("fake recorder was not started")

    def stop_and_process(self) -> None:
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        self.wait_recording_started()
        self.assertEqual(self.command("toggle"), "hazırlanıyor")

    def test_cli_daemon_ipc_recording_processing_unicode_and_cleanup(self) -> None:
        self.launch_daemon()
        self.assertEqual(self.command("status"), "boşta")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        self.wait_recording_started()
        self.assertTrue(self.recording_path.exists())
        self.assertEqual(self.command("toggle"), "hazırlanıyor")
        self.wait_state("idle")
        self.assertFalse(self.recording_path.exists(), "audio WAV must be removed after processing")
        self.assertTrue(self.typed_marker.exists(), "wtype must receive exact Turkish text on stdin")
        self.assertIsNone(self.daemon.poll())

    def test_delayed_capture_reports_wait_then_recording(self) -> None:
        self.launch_daemon(FAKE_CAPTURE_DELAY="0.8")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.assertEqual(self.command("status"), "bekleyin")
        self.wait_recording_started()
        self.wait_state("recording")
        self.assertEqual(self.command("abort"), "iptal edildi")
        self.assertFalse(self.recording_path.exists())

    def test_capture_never_ready_returns_to_idle_without_typing(self) -> None:
        self.launch_daemon(FAKE_CAPTURE_DELAY="20")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("idle", timeout=7)
        self.assertFalse(self.recording_path.exists())
        self.assertFalse(self.typed_marker.exists())

    def test_toggle_during_start_cancels_without_processing(self) -> None:
        self.launch_daemon(FAKE_CAPTURE_DELAY="20")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.assertEqual(self.command("toggle"), "iptal edildi")
        self.assertEqual(self.command("status"), "boşta")
        self.assertFalse(self.typed_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_capture_stall_after_ready_stops_without_typing(self) -> None:
        self.launch_daemon(FAKE_STALL_AFTER_READY="1")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        pid = self.recording_marker.read_text()
        self.wait_state("idle", timeout=5)
        self.assertEqual(self.recording_marker.read_text(), pid, "must not retry after inviting speech")
        self.assertFalse(self.recording_path.exists())
        self.assertFalse(self.typed_marker.exists())

    def test_stalled_start_reopens_capture_once_and_recovers(self) -> None:
        self.launch_daemon(FAKE_STALL_ONCE="1")
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording", timeout=5)
        self.assertEqual(self.command("toggle"), "hazırlanıyor")
        self.wait_state("idle")
        self.assertTrue(self.typed_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_prefilled_stalled_capture_never_becomes_ready(self) -> None:
        self.launch_daemon(FAKE_STALL="1", FAKE_AMPLITUDE="0", FAKE_INITIAL_SAMPLES="9000")
        self.assertEqual(self.command("toggle"), "bekleyin")
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            state = self.command("status")
            self.assertNotEqual(state, "kaydediyor")
            if state == "boşta":
                break
            time.sleep(0.1)
        else:
            self.fail("stalled capture did not stop")
        self.assertFalse(self.recording_path.exists())
        self.assertFalse(self.typed_marker.exists())

    def test_pipewire_leaves_default_source_selection_to_wireplumber(self) -> None:
        args_path = self.case_dir / "recorder-args"
        self.launch_daemon(FAKE_RECORD_ARGS=str(args_path))
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        self.wait_recording_started()
        args = args_path.read_text().split()
        self.assertNotIn("--target", args)
        self.assertEqual(args[args.index("--media-category") + 1], "Capture")
        self.assertEqual(args[args.index("--media-role") + 1], "Communication")
        self.assertEqual(self.command("toggle"), "hazırlanıyor")
        self.wait_state("idle")

    def test_abort_drops_recording_without_typing(self) -> None:
        self.launch_daemon()
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        self.wait_recording_started()
        self.assertEqual(self.command("abort"), "iptal edildi")
        self.assertEqual(self.command("status"), "boşta")
        self.assertFalse(self.recording_path.exists())
        self.assertFalse(self.typed_marker.exists())

    def test_abort_during_processing_prevents_typing(self) -> None:
        self.launch_daemon(FAKE_EDITOR_DELAY="0.5")
        self.stop_and_process()
        self.assertEqual(self.command("abort"), "iptal edildi")
        self.wait_state("idle")
        self.assertFalse(self.typed_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_processing_rejects_another_recording_and_does_not_overlap(self) -> None:
        self.launch_daemon(FAKE_EDITOR_DELAY="0.5")
        self.stop_and_process()
        deadline = time.monotonic() + 2
        state = ""
        while time.monotonic() < deadline:
            state = self.command("status")
            if state == "hazırlanıyor":
                break
            time.sleep(0.01)
        self.assertEqual(state, "hazırlanıyor")
        response = subprocess.run([str(ROOT / "susmus"), "toggle"], env=self.base_env,
                                  capture_output=True, text=True, timeout=2)
        self.assertNotEqual(response.returncode, 0)
        self.assertEqual(self.command("status"), "hazırlanıyor")
        self.wait_state("idle")

    def test_second_daemon_cannot_replace_live_socket(self) -> None:
        self.launch_daemon()
        second = subprocess.run(
            [str(ROOT / "susmusd")], cwd=ROOT, env=self.base_env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
        )
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual(self.command("status"), "boşta")
        self.assertIsNone(self.daemon.poll())

    def test_idle_shutdown_and_recording_shutdown_remove_runtime_audio(self) -> None:
        self.launch_daemon()
        self.daemon.terminate()
        self.daemon.communicate(timeout=3)
        self.assertFalse(self.socket_path.exists())
        self.assertFalse(self.recording_path.exists())

        self.daemon = None
        self.launch_daemon()
        self.assertEqual(self.command("toggle"), "bekleyin")
        self.wait_state("recording")
        self.wait_recording_started()
        self.assertTrue(self.recording_path.exists())
        self.daemon.terminate()
        self.daemon.wait(timeout=3)
        self.assertFalse(self.recording_path.exists(), "shutdown must remove an in-progress WAV")

    def test_child_failures_return_to_idle_and_remove_audio(self) -> None:
        self.launch_daemon(FAKE_WHISPER_EXIT="7")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertFalse(self.recording_path.exists())
        self.assertIsNone(self.daemon.poll())
        self.assertFalse(self.typed_marker.exists())

    def test_pipewire_recorder_sigint_exit_one_is_normal(self) -> None:
        self.launch_daemon(FAKE_RECORDER_SIGINT_EXIT="1")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertTrue(self.typed_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_editor_failure_keeps_original_text(self) -> None:
        self.launch_daemon(FAKE_EDITOR_EXIT="7")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertTrue(self.typed_marker.exists())

    def test_editor_rewrite_keeps_original_text(self) -> None:
        self.launch_daemon(FAKE_EDITED_TEXT="Elbette, işte size bir şiir. [end of text]")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertTrue(self.typed_marker.exists())

    def test_silence_never_reaches_typing(self) -> None:
        self.launch_daemon(FAKE_AMPLITUDE="0")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertFalse(self.typed_marker.exists())
        self.assertFalse(self.editor_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_typing_failure_does_not_retry_or_retain_audio(self) -> None:
        self.launch_daemon(FAKE_WTYPE_EXIT="7")
        self.stop_and_process()
        self.wait_state("idle")
        self.assertFalse(self.typed_marker.exists())
        self.assertFalse(self.recording_path.exists())

    def test_stale_audio_and_socket_are_removed_on_start(self) -> None:
        self.socket_path.parent.mkdir(mode=0o700)
        self.socket_path.write_text("stale endpoint")
        self.recording_path.write_bytes(b"stale recording")
        self.launch_daemon()
        self.assertFalse(self.recording_path.exists())

    def test_shutdown_during_processing_leaves_no_children_or_audio(self) -> None:
        self.launch_daemon(FAKE_EDITOR_DELAY="10")
        self.stop_and_process()
        time.sleep(0.15)
        self.daemon.terminate()
        self.daemon.communicate(timeout=4)
        self.assertFalse(self.recording_path.exists())
        self.assertFalse(self.typed_marker.exists())
        recorder_pid = int(self.recording_marker.read_text())
        self.assertFalse(Path(f"/proc/{recorder_pid}").exists())

    def test_slow_partial_ipc_client_does_not_block_status(self) -> None:
        self.launch_daemon()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(str(self.socket_path))
            client.sendall(b"sta")
            started = time.monotonic()
            self.assertEqual(self.command("status", timeout=1), "boşta")
            self.assertLess(time.monotonic() - started, 1)

    def test_synthetic_transcript_is_not_written_to_daemon_logs(self) -> None:
        self.launch_daemon()
        self.stop_and_process()
        self.wait_state("idle")
        self.daemon.terminate()
        out, err = self.daemon.communicate(timeout=3)
        self.assertNotIn(TEXT, out)
        self.assertNotIn(TEXT, err)
        self.assertFalse(self.recording_path.exists())


if __name__ == "__main__":
    unittest.main()
