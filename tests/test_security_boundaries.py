"""Synthetic boundary tests: no microphone, models or desktop input."""
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import http.client
import wave

from susmus_app import runtime, setup


class BoundaryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="susmus-boundary-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # Never read the developer's real config (it may select the desktop paste typer).
        self.env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root),
                                           "XDG_CONFIG_HOME": str(self.root / "config")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.daemon = runtime.SusmusDaemon()

    def test_service_uses_its_systemd_owned_runtime_directory(self):
        private_runtime = self.root / "systemd-runtime"
        private_runtime.mkdir(mode=0o700)
        private_runtime.chmod(0o700)
        with patch.dict(os.environ, {"SUSMUS_RUNTIME_DIR": str(private_runtime)}):
            self.assertEqual(runtime._runtime_dir(), private_runtime)
        self.assertTrue((self.root / "susmus").is_dir())
        self.assertFalse((private_runtime / "susmus").exists())

    def test_typing_controls_never_become_keys_and_unicode_survives(self):
        with patch.object(self.daemon, "_run_child", return_value="") as child:
            self.daemon._type("İıŞşĞğÇçÖöÜü\tiki\nüç\x1b\x00\x7f")
        self.assertEqual(child.call_args.kwargs["input_text"], "İıŞşĞğÇçÖöÜü iki üç")

    def test_push_to_talk_press_starts_and_release_finishes(self):
        commands = []

        def fake_command(command):
            commands.append(command)
            self.daemon.state = "recording" if self.daemon.state == "idle" else "processing"
            return "ok"

        pressed = "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutPressed ('susmus', 'push-to-talk', int64 0)"
        repeated = pressed.replace("Pressed", "Repeated")
        released = pressed.replace("Pressed", "Released")
        other = pressed.replace("'susmus'", "'kwin'")
        with patch.object(self.daemon, "_handle_command", side_effect=fake_command):
            self.daemon._handle_push_to_talk_line(other)
            self.daemon._handle_push_to_talk_line(pressed)
            self.daemon._handle_push_to_talk_line(repeated)
            self.daemon._handle_push_to_talk_line(pressed)  # already recording: ignored
            self.daemon._handle_push_to_talk_line(released)
            self.daemon._handle_push_to_talk_line(released)  # processing: ignored
        self.assertEqual(commands, ["toggle", "toggle"])

    def test_push_to_talk_release_before_ready_cancels_start(self):
        self.daemon.state = "recording"
        self.daemon.record_ready = False
        recorder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                    start_new_session=True)
        self.daemon.recording = recorder
        with patch.object(runtime, "_notify"):
            self.daemon._handle_push_to_talk_line(
                "/component/susmus: org.kde.kglobalaccel.Component.globalShortcutReleased "
                "('susmus', 'push-to-talk', int64 0)")
        self.assertEqual(self.daemon.state, "idle")
        self.assertIsNotNone(recorder.poll())
        self.assertTrue(self.daemon.cancel_event.is_set())

    def test_ready_as_soon_as_bluetooth_zeros_turn_into_noise_floor(self):
        path = self.root / "probe.wav"
        header = b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 32
        path.write_bytes(header + b"\0" * 3200)  # HFP link not live yet: exact zeros
        self.assertFalse(runtime._recent_pcm_is_live(path, 1600))
        with path.open("ab") as out:  # silent room, live mic: +-1 LSB noise, no speech
            out.write(struct.pack("<4h", 0, 1, -1, 0) * 400)
        self.assertTrue(runtime._recent_pcm_is_live(path, 1600))

    def test_finished_dictation_closes_the_notification(self):
        runtime._notify_id = "57"
        with patch.object(runtime.subprocess, "run") as run:
            runtime._close_notification()
            runtime._close_notification()  # nothing left to close
        self.assertEqual(run.call_count, 1)
        self.assertIn("org.freedesktop.Notifications.CloseNotification", run.call_args.args[0])
        self.assertEqual(run.call_args.args[0][-1], "57")
        self.assertIsNone(runtime._notify_id)

    def test_notifications_replace_the_previous_one(self):
        runtime._notify_id = None
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="41\n")

        with patch.object(runtime.subprocess, "run", side_effect=fake_run):
            runtime._send_notification("Susmus", "Bekleyin", 0)
            runtime._send_notification("Susmus", "Konuşabilirsiniz", 0)
            runtime._send_notification("Susmus", "Metin yazıldı", 1500)
            runtime._send_notification("Susmus", "Bekleyin", 0)  # after expiry: fresh
            runtime._send_notification("Susmus", "Konuşabilirsiniz", 0)
            runtime._send_notification("Susmus", "Bekleyin", 0, True)
        self.assertNotIn("-r", calls[0])
        self.assertEqual(calls[1][calls[1].index("-r") + 1], "41")
        self.assertIn("-r", calls[2])
        self.assertNotIn("-r", calls[3])
        self.assertIn("-r", calls[4])
        self.assertNotIn("-r", calls[5])
        runtime._notify_id = None

    def test_paste_typer_receives_the_same_sanitized_text(self):
        config = self.root / "config" / "susmus"
        config.mkdir(parents=True)
        (config / "config.json").write_text(json.dumps({"typer": "paste"}))
        with patch("susmus_app.paste.paste_text") as paste, \
             patch.object(self.daemon, "_run_child") as child:
            self.daemon._type("İıŞş\tiki\nüç\x1b\u202e")
        child.assert_not_called()
        self.assertEqual(paste.call_args.args[0], "İıŞş iki üç")
        # wl-copy must buffer in the private runtime dir, never the shared /tmp.
        self.assertEqual(paste.call_args.args[1]["TMPDIR"], str(self.daemon.directory))

    def test_typing_removes_format_controls_but_preserves_joiners(self):
        with patch.object(self.daemon, "_run_child", return_value="") as child:
            self.daemon._type("Türkçe\u202e metin\u200c ve emoji 👩\u200d💻")
        self.assertEqual(child.call_args.kwargs["input_text"], "Türkçe metin\u200c ve emoji 👩\u200d💻")

    def test_cleanup_rejects_operator_change_and_controls(self):
        for raw, edited in [("3 + 5", "3 - 5"), ("iki üç", "iki\tüç"),
                            ("iki üç", "iki\x1büç"),
                            ("önce sonra", "önce\u202esonra"),
                            ("önce sonra", "önce\u2066sonra\u2069")]:
            with self.subTest(edited=edited):
                self.assertFalse(runtime._acceptable_cleanup(raw, edited))

    def test_cancelled_request_never_opens_connection(self):
        self.daemon.cancel_event.set()
        with patch.object(runtime.http.client, "HTTPConnection") as connection:
            with self.assertRaisesRegex(runtime.RuntimeErrorMessage, "shutting down"):
                self.daemon._local_request(None, 1, "/completion", timeout=1, output_limit=100)
        connection.assert_not_called()

    def test_abort_during_server_startup_stops_readiness_wait(self):
        process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(5)"],
                                   start_new_session=True)
        self.addCleanup(runtime._terminate_process, process)
        self.daemon.cancel_event.set()
        started = time.monotonic()
        self.assertFalse(self.daemon._server_ready(process, 1))
        self.assertLess(time.monotonic() - started, 0.1)

    def test_runtime_parent_symlink_and_shared_permissions_rejected(self):
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(alias)}):
            with self.assertRaises(runtime.RuntimeErrorMessage):
                runtime._runtime_dir()
        self.root.chmod(0o777)
        with self.assertRaises(runtime.RuntimeErrorMessage):
            runtime._runtime_dir()

    def test_hardlinked_lock_does_not_change_other_file_permissions(self):
        victim = self.root / "victim"
        victim.write_bytes(b"synthetic")
        victim.chmod(0o644)
        os.link(victim, self.daemon.lock_path)
        with self.assertRaises(runtime.RuntimeErrorMessage):
            self.daemon._acquire_lock()
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)

    def test_truncated_wav_rejected_despite_valid_header_duration(self):
        path = self.root / "truncated.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, runtime.SAMPLE_RATE, 0, "NONE", ""))
            wav.writeframes(struct.pack("<h", 1000) * 3200)
        path.write_bytes(path.read_bytes()[:46])
        with self.assertRaises(runtime.RuntimeErrorMessage):
            runtime._validate_audio(path)

    def test_output_flood_is_stopped_before_child_finishes_writing(self):
        marker = self.root / "flood-finished"
        code = ("import os,pathlib;os.write(1,b'x'*1048576);"
                f"pathlib.Path({str(marker)!r}).write_text('finished')")
        with self.assertRaisesRegex(runtime.RuntimeErrorMessage, "too much text"):
            self.daemon._run_child([sys.executable, "-c", code], timeout=2, output_limit=1024)
        self.assertFalse(marker.exists())
        self.assertEqual(self.daemon.children, set())

    def test_duplex_pipes_cannot_deadlock_on_large_stdin_and_stdout(self):
        text = "ş" * 100_000
        code = ("import sys;sys.stdout.buffer.write(b'x'*65536);sys.stdout.flush();"
                "data=sys.stdin.buffer.read();print(len(data))")
        output = self.daemon._run_child([sys.executable, "-c", code], input_text=text,
                                        timeout=2, output_limit=70_000)
        self.assertEqual(output, "x" * 65536 + f"{len(text.encode())}\n")

    def test_child_receives_desktop_settings_but_no_secrets_or_loader_overrides(self):
        keys = ["TEST_SECRET", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH",
                "LLAMA_AUDIT", "http_proxy", "FAKE_TRANSCRIPT", "WAYLAND_DISPLAY"]
        with patch.dict(os.environ, {key: "synthetic" for key in keys}):
            output = self.daemon._run_child(
                [sys.executable, "-c", f"import os,json;print(json.dumps({{k:os.getenv(k) for k in {keys!r}}}))"],
                timeout=2, output_limit=2048)
        values = json.loads(output)
        self.assertEqual(values.pop("WAYLAND_DISPLAY"), "synthetic")
        self.assertTrue(all(value is None for value in values.values()))

    def test_abort_stops_running_local_processing_promptly(self):
        started = self.root / "child-started"
        code = f"import pathlib,time;pathlib.Path({str(started)!r}).touch();time.sleep(10)"
        errors = []
        def run():
            try:
                self.daemon._run_child([sys.executable, "-c", code], timeout=15, output_limit=100)
            except runtime.RuntimeErrorMessage as exc:
                errors.append(str(exc))
        worker = threading.Thread(target=run)
        worker.start()
        try:
            deadline = time.monotonic() + 2
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(started.exists())
            self.daemon.state = "processing"
            with patch.object(runtime, "_notify"):
                self.assertEqual(self.daemon._handle_command("abort"), "aborted")
            worker.join(timeout=0.5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(errors), 1)
            self.assertEqual(self.daemon.children, set())
        finally:
            self.daemon.stop_event.set()
            for child in tuple(self.daemon.children):
                runtime._terminate_process(child)
            worker.join(timeout=2)

    def test_abort_acknowledged_before_typing_prevents_child_start(self):
        self.daemon.cancel_event.set()
        with patch.object(runtime.subprocess, "Popen") as start:
            with self.assertRaises(runtime.RuntimeErrorMessage):
                self.daemon._type("Türkçe sentetik deneme")
        start.assert_not_called()

    def test_exited_leader_and_stubborn_descendant_are_both_cleaned(self):
        ready = self.root / "grandchild-ready"
        child_code = ("import signal,pathlib,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                      f"pathlib.Path({str(ready)!r}).touch();time.sleep(10)")
        parent_code = ("import subprocess,sys,time,pathlib;"
                       f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}],stdout=subprocess.DEVNULL);"
                       f"ready=pathlib.Path({str(ready)!r});"
                       "\nwhile not ready.exists(): time.sleep(0.01)\nprint(p.pid)")
        pid = int(self.daemon._run_child([sys.executable, "-c", parent_code], timeout=2, output_limit=100))
        try:
            deadline = time.monotonic() + 0.5
            status = Path(f"/proc/{pid}/stat")
            while status.exists() and status.read_text().split()[2] != "Z" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(not status.exists() or status.read_text().split()[2] == "Z")
        finally:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_download_stops_on_first_byte_past_expected_size(self):
        response = io.BytesIO(b"x" * (2 * 1024 * 1024))
        target = self.root / "model"
        with patch.object(setup.urllib.request, "urlopen", return_value=response):
            # Preserve byte position after the download context closes it.
            with patch.object(response, "close"):
                with self.assertRaises(RuntimeError):
                    setup._download("test", target, "https://example.invalid/model",
                                    hashlib.sha256(b"x").hexdigest(), 1)
                self.assertEqual(response.tell(), 2)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob("*.part")))

    def test_launchers_and_service_replace_symlink_without_touching_target(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        victim = self.root / "victim"
        victim.write_bytes(b"preserve")
        (bin_dir / "susmus").symlink_to(victim)
        service = self.root / "susmus.service"
        service.symlink_to(victim)
        with patch.multiple(setup, BIN_DIR=bin_dir, LIB_DIR=self.root / "lib",
                            SERVICE_DIR=self.root, SERVICE_PATH=service):
            setup._install_launchers()
            setup._install_service()
        self.assertEqual(victim.read_bytes(), b"preserve")
        self.assertFalse(service.is_symlink())
        self.assertFalse((bin_dir / "susmus").is_symlink())

    def test_trickle_ipc_has_absolute_deadline(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        worker = threading.Thread(target=self.daemon._handle_connection, args=(server,))
        worker.start()
        try:
            for byte in b"sta":
                client.send(bytes([byte]))
                time.sleep(0.06)
            worker.join(timeout=0.3)
            self.assertFalse(worker.is_alive())
        finally:
            client.close()
            worker.join(timeout=1)

    def http_fixture(self):
        script = self.root / "http-fixture.py"
        port_file = self.root / "http-port"
        requests = self.root / "http-requests"
        script.write_text(r'''import json, pathlib, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
port_file, requests = map(pathlib.Path, sys.argv[1:])
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.do_GET()
    def do_GET(self):
        with requests.open("a") as log: log.write(self.path + "\n")
        body = json.dumps({"text": "Türkçe deneme"}).encode()
        self.send_response(302 if self.path == "/redirect" else 200)
        if self.path == "/redirect": self.send_header("Location", "/redirect-target")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            if self.path == "/slow":
                for byte in body:
                    self.wfile.write(bytes([byte])); self.wfile.flush(); time.sleep(0.03)
            else: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass
server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port_file.write_text(str(server.server_port))
server.serve_forever()
''')
        process = subprocess.Popen([sys.executable, str(script), str(port_file), str(requests)],
                                   start_new_session=True, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.addCleanup(runtime._terminate_process, process)
        deadline = time.monotonic() + 2
        while not port_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(port_file.exists())
        return process, int(port_file.read_text()), requests

    def test_audio_http_ignores_proxy_environment_and_rejects_redirect(self):
        process, port, requests = self.http_fixture()
        self.daemon.whisper_server = process
        self.daemon.whisper_port = port
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": "",
                                     "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            self.assertEqual(self.daemon._whisper_server_transcribe_bytes(b"synthetic", "tr"),
                             "Türkçe deneme")
            with self.assertRaises(runtime.RuntimeErrorMessage):
                self.daemon._local_request(process, port, "/redirect", timeout=1, output_limit=1024)
        self.assertEqual(requests.read_text().splitlines(), ["/inference", "/redirect"])

    def test_live_process_cannot_send_payload_to_another_process_listener(self):
        _, port, requests = self.http_fixture()
        code = ("import socket,time;time.sleep(0.15);s=socket.socket();"
                f"s.bind(('127.0.0.1',{port}))")
        impostor = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                    stderr=subprocess.DEVNULL)
        self.addCleanup(runtime._terminate_process, impostor)
        with self.assertRaises(runtime.RuntimeErrorMessage):
            self.daemon._local_request(impostor, port, "/completion", data=b"synthetic-secret",
                                       timeout=1, output_limit=1024)
        self.assertFalse(requests.exists(), "Even request headers must not reach the wrong peer")
        impostor.wait(timeout=1)
        self.assertNotEqual(impostor.returncode, 0)

    def test_http_trickle_cannot_extend_total_request_deadline(self):
        process, port, _ = self.http_fixture()
        started = time.monotonic()
        with self.assertRaises((runtime.RuntimeErrorMessage, OSError, http.client.HTTPException)):
            self.daemon._local_request(process, port, "/slow", timeout=0.15, output_limit=1024)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_http_oversize_response_is_rejected(self):
        process, port, _ = self.http_fixture()
        with self.assertRaisesRegex(runtime.RuntimeErrorMessage, "too much text"):
            self.daemon._local_request(process, port, "/health", timeout=1, output_limit=8)
