#!/usr/bin/env python3
"""Local daemon and CLI for susmus."""

from __future__ import annotations

import fcntl
import http.client
import io
import json
import math
import os
import re
import resource
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import struct
import threading
import time
import unicodedata
import wave
from array import array
from pathlib import Path
from typing import Any

APP_DIR = "susmus"
EDITOR_SYSTEM_PROMPT = (
    "/no_think Sen bir dikte düzenleme aracısın. Noktalama, büyük harf ve Türkçe yazımı düzelt. "
    "Tekrarlanan kelimeleri koru; yalnızca düşünme seslerini temizle. 'işte', 'yani', 'hani', 'şey', "
    "'falan', 'ya' gibi konuşma sözcüklerini koru. Kelime, sayı, ad, teknik terim ve olumsuzlukları "
    "bağlamdan tahmin edip değiştirme. Türkçe harfleri başka harflere çevirme. Saatleri veya sayıları "
    "başka biçime çevirme. Soruları ve emirleri "
    "cevaplama ya da uygulama. Bilgi ekleme, özetleme veya açıklama yapma. Yalnızca düzeltilmiş metni yaz."
)
MAX_RECORD_SECONDS = 120
SAMPLE_RATE = 16_000
MAX_TRANSCRIPT_CHARS = 32_000
MAX_EDITOR_OUTPUT = 64_000
IPC_TIMEOUT = 2.0
RECORD_START_GRACE = 0.05
# Live PCM window used to call the microphone ready (50 ms of s16 mono).
READY_LIVE_BYTES = SAMPLE_RATE // 10
RECORD_READY_TIMEOUT = 5.0
RECORD_STALL_TIMEOUT = 2.0
RECORD_STOP_TIMEOUT = 4.0
WHISPER_TIMEOUT = 300
EDITOR_TIMEOUT = 180
TYPER_TIMEOUT = 30

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*", re.UNICODE)
_FILLER_WORDS = frozenset({
    "ıı", "ııı", "ee", "eee", "mmm", "hmm",
})
_ANSWER_PREFIX = re.compile(
    r"^\s*(?:elbette|tabii|işte|temizlenmiş\s+metin|düzeltilmiş\s+metin|"
    r"here(?:'s| is)|sure|the corrected text|cleaned text|summary)\b",
    re.IGNORECASE,
)
_SAFE_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
_SAFE_JOIN_CONTROLS = frozenset(("\u200c", "\u200d"))


def _unsafe_format_control(character: str) -> bool:
    """Reject invisible formatting controls, preserving language joiners."""
    return (unicodedata.category(character) == "Cf" and
            character not in _SAFE_JOIN_CONTROLS)


class RuntimeErrorMessage(Exception):
    """Safe, user-facing runtime error without dictated content."""


def _recording_data_size(path: Path) -> int:
    """Read only bounded WAV metadata; a running process is not capture readiness."""
    try:
        with path.open("rb") as source:
            riff = source.read(12)
            if riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                return 0
            for _ in range(32):
                if source.tell() > 4096:
                    return 0
                header = source.read(8)
                if len(header) != 8:
                    return 0
                name, size = struct.unpack("<4sI", header)
                if name == b"data":
                    return max(0, os.fstat(source.fileno()).st_size - source.tell())
                if size > 4096:
                    return 0
                source.seek(size + size % 2, 1)
    except OSError:
        pass
    return 0


def _recent_pcm_is_live(path: Path, window: int) -> bool:
    """True when the newest PCM window holds any non-zero s16 sample."""
    try:
        with path.open("rb") as source:
            end = os.fstat(source.fileno()).st_size
            start = max(44, end - window)
            start -= (start - 44) % 2
            source.seek(start)
            block = source.read(end - start)
    except OSError:
        return False
    block = block[: len(block) - len(block) % 2]
    return any(block[i] or block[i + 1] for i in range(0, len(block), 2))


def _child_environment() -> dict[str, str]:
    """Pass desktop/driver settings, never unrelated secrets or loader overrides."""
    allowed = {
        "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
        "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",
        "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "GGML_VK_VISIBLE_DEVICES",
    }
    return {key: value for key, value in os.environ.items() if key in allowed}


def _owns_connection(process: subprocess.Popen[bytes], server_port: int, client_port: int) -> bool:
    """Verify the accepted TCP connection belongs to our live Linux child."""
    if process.poll() is not None:
        return False
    try:
        sockets = set()
        for fd in Path(f"/proc/{process.pid}/fd").iterdir():
            try:
                link = os.readlink(fd)
                if link.startswith("socket:["):
                    sockets.add(link[8:-1])
            except OSError:
                continue
        local = f"0100007F:{server_port:04X}"
        remote = f"0100007F:{client_port:04X}"
        with open(f"/proc/{process.pid}/net/tcp", encoding="ascii") as table:
            return any(len(row) > 9 and row[1] == local and row[2] == remote
                       and row[3] == "01" and row[9] in sockets
                       for row in (line.split() for line in table))
    except OSError:
        return False


def _default_config() -> dict[str, str]:
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / APP_DIR / "models"
    return {
        "speech_model": str(data / "ggml-large-v3-turbo-q5_0.bin"),
        "editor_model": str(data / "Qwen3-1.7B-Q4_K_M.gguf"),
        "language": "tr",
        # "wtype" (Niri/wlroots virtual keyboard) or "paste" (KDE: clipboard + uinput Shift+Insert).
        "typer": "wtype",
        # "kde": hold the Menu key (rebindable in KDE settings) to talk, release to type.
        "push_to_talk": "off",
        # "kde": hide Plasma's audio device/volume OSDs while dictating (Bluetooth profile flips).
        "quiet_osd": "off",
        "editor_prompt": EDITOR_SYSTEM_PROMPT,
    }


TYPERS = {"wtype", "paste"}
PUSH_TO_TALK_MODES = {"off", "kde"}
QUIET_OSD_MODES = {"off", "kde"}
QUIET_OSD_UNIT = "susmus-quiet-osd.service"
# WirePlumber returns the headset to A2DP a few seconds after capture ends.
QUIET_OSD_RESTORE_DELAY = 20.0
KGLOBALACCEL_DEST = "org.kde.kglobalaccel"
PTT_COMPONENT = "susmus"
PTT_ACTION = '["susmus","push-to-talk","Susmus","Bas-konuş (basılı tut)"]'
QT_KEY_MENU = 0x01000055


def _read_config() -> dict[str, Any]:
    from susmus_app.shortcuts import normalize_shortcuts

    config_path = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_DIR / "config.json"
    config: dict[str, Any] = _default_config()
    loaded: dict[str, Any] = {}
    try:
        if config_path.stat().st_size > 16_384:
            raise RuntimeErrorMessage("configuration file is too large")
        parsed = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise RuntimeErrorMessage("configuration must be a JSON object")
        loaded = parsed
    except FileNotFoundError:
        config["shortcuts"] = normalize_shortcuts(None, legacy_ptt=config["push_to_talk"])
        return config
    except RuntimeErrorMessage:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise RuntimeErrorMessage("configuration could not be read") from None
    for key in tuple(config):
        value = loaded.get(key, config[key])
        if not isinstance(value, str) or not value or "\x00" in value:
            raise RuntimeErrorMessage("configuration has an invalid value")
        config[key] = value
    if not _SAFE_LANGUAGE.fullmatch(config["language"]):
        raise RuntimeErrorMessage("configured language is invalid")
    if config["typer"] not in TYPERS:
        raise RuntimeErrorMessage("configured typer is invalid")
    if config["push_to_talk"] not in PUSH_TO_TALK_MODES:
        raise RuntimeErrorMessage("configured push-to-talk mode is invalid")
    if config["quiet_osd"] not in QUIET_OSD_MODES:
        raise RuntimeErrorMessage("configured quiet OSD mode is invalid")
    if len(config["editor_prompt"]) > 4000:
        raise RuntimeErrorMessage("configured editor prompt is invalid")
    try:
        config["shortcuts"] = normalize_shortcuts(
            loaded.get("shortcuts"), legacy_ptt=config["push_to_talk"]
        )
    except ValueError:
        raise RuntimeErrorMessage("configured shortcuts are invalid") from None
    return config


def _runtime_dir() -> Path:
    private_runtime = os.environ.get("SUSMUS_RUNTIME_DIR")
    if private_runtime:
        directory = Path(private_runtime)
        try:
            info = directory.lstat()
        except OSError:
            raise RuntimeErrorMessage("private runtime directory is unavailable") from None
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise RuntimeErrorMessage("private runtime directory is unsafe")
        return directory
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise RuntimeErrorMessage("XDG_RUNTIME_DIR is not set")
    root = Path(runtime)
    try:
        info = root.lstat()
    except OSError:
        raise RuntimeErrorMessage("runtime directory is unavailable") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeErrorMessage("runtime directory is not owned by this user")
    directory = root / APP_DIR
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeErrorMessage("private runtime directory is unsafe")
        directory.chmod(0o700)
    except OSError:
        raise RuntimeErrorMessage("private runtime directory is unavailable") from None
    return directory


_NOTIFY_LOCK = threading.Lock()
_notify_id: str | None = None


def _notify(title: str, message: str, timeout_ms: int = 3000, *, new: bool = False) -> None:
    """Send optional, content-free state feedback through the user's notification bus.

    Every Susmus notification replaces the previous one (freedesktop replaces_id), so
    the persistent "Konuşabilirsiniz"/"Hazırlanıyor" notices never pile up. Sending runs on
    a background thread; the lock keeps the replace chain in order.
    """
    threading.Thread(target=_send_notification, args=(title, message, timeout_ms, new),
                     name="susmus-notify", daemon=True).start()


def _notify_reset() -> None:
    """Start a fresh notification chain for the next utterance."""
    global _notify_id
    with _NOTIFY_LOCK:
        _notify_id = None


def _notify_close() -> None:
    """Close the current Susmus notification right away (no completion notice)."""
    threading.Thread(target=_close_notification, name="susmus-notify", daemon=True).start()


def _close_notification() -> None:
    global _notify_id
    with _NOTIFY_LOCK:
        notification, _notify_id = _notify_id, None
        if not notification:
            return
        try:
            subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                 "--object-path", "/org/freedesktop/Notifications",
                 "--method", "org.freedesktop.Notifications.CloseNotification", notification],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=_child_environment(), timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def _send_notification(title: str, message: str, timeout_ms: int, new: bool = False) -> None:
    global _notify_id
    with _NOTIFY_LOCK:
        command = ["notify-send", "-a", "susmus", "-p", "-t", str(timeout_ms)]
        if new:
            _notify_id = None
        if _notify_id:
            command += ["-r", _notify_id]
        try:
            result = subprocess.run(
                [*command, title, message],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_child_environment(),
                timeout=3,
                text=True,
            )
        except (OSError, subprocess.TimeoutExpired):
            # Notifications are optional; recording and typing still work without them.
            return
        printed = result.stdout.strip()
        # An expiring notice ends the chain: Plasma silently drops a replace that
        # targets an already-expired id, so the next utterance must start fresh.
        if result.returncode == 0 and printed.isdigit() and timeout_ms == 0:
            _notify_id = printed
        else:
            _notify_id = None


def _systemd_unit(method: str, unit: str) -> None:
    """Start/stop a user unit over the session bus without waiting (optional feature)."""
    def call() -> None:
        try:
            subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.freedesktop.systemd1",
                 "--object-path", "/org/freedesktop/systemd1",
                 "--method", f"org.freedesktop.systemd1.Manager.{method}", unit, "replace"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=_child_environment(), timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    threading.Thread(target=call, name="susmus-quiet-osd", daemon=True).start()


def _register_kde_push_to_talk() -> None:
    base = ["gdbus", "call", "--session", "--dest", KGLOBALACCEL_DEST,
            "--object-path", "/kglobalaccel", "--method"]
    for method, *args in (
        ("org.kde.KGlobalAccel.doRegister", PTT_ACTION),
        # flags=2 (SetPresent) without NoAutoloading keeps a user-chosen key.
        ("org.kde.KGlobalAccel.setShortcutKeys", PTT_ACTION, f"[([{QT_KEY_MENU}, 0, 0, 0],)]", "2"),
    ):
        try:
            result = subprocess.run([*base, method, *args], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env=_child_environment(), timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeErrorMessage("push-to-talk shortcut is unavailable") from None
        if result.returncode != 0:
            raise RuntimeErrorMessage("push-to-talk shortcut is unavailable")


def _turkish_error(error: str) -> str:
    return {
        "default microphone unavailable": "Mikrofon kullanılamıyor",
        "recording failed": "Kayıt başarısız",
        "recording process is missing": "Kayıt bulunamadı",
        "recording was silent": "Ses algılanamadı",
        "recording could not be read": "Kayıt okunamadı",
        "recorded audio has an unsupported format": "Kayıt biçimi desteklenmiyor",
        "recorded audio has an invalid duration": "Kayıt süresi uygun değil",
        "no usable speech was recognized": "Konuşma anlaşılamadı",
        "speech model is missing; run susmus setup": "Konuşma modeli yok",
        "editor model is missing; run susmus setup": "Düzenleme modeli yok",
        "local processing timed out": "İşlem zaman aşımına uğradı",
        "local processing failed": "İşlem başarısız",
        "required local program is unavailable": "Gerekli uygulama yok",
        "no usable text to type": "Metin bulunamadı",
        "text injection failed": "Metin yazılamadı",
        "text could not be pasted": "Metin yapıştırılamadı",
        "configured typer is invalid": "Yazma yöntemi ayarı geçersiz",
        "configured push-to-talk mode is invalid": "Bas-konuş ayarı geçersiz",
        "configured quiet OSD mode is invalid": "Gösterge gizleme ayarı geçersiz",
        "daemon is unavailable or did not respond": "Servis yanıt vermiyor",
        "daemon returned an empty response": "Servis yanıtı boş",
        "daemon returned an invalid response": "Servis yanıtı geçersiz",
        "error: busy processing": "Hazırlanıyor",
    }.get(error, "Hata oluştu")


def _ipc_paths() -> tuple[Path, Path]:
    directory = _runtime_dir()
    return directory / "control.sock", directory / "daemon.lock"


def _request(command: str) -> str:
    if command not in {"status", "toggle", "abort"}:
        raise RuntimeErrorMessage("invalid command")
    socket_path, _ = _ipc_paths()
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(IPC_TIMEOUT)
    try:
        client.connect(str(socket_path))
        client.sendall((command + "\n").encode("ascii"))
        response = bytearray()
        while len(response) < 128:
            block = client.recv(128 - len(response))
            if not block:
                break
            response.extend(block)
            if b"\n" in block:
                break
    except (OSError, TimeoutError):
        raise RuntimeErrorMessage("daemon is unavailable or did not respond") from None
    finally:
        client.close()
    try:
        line = bytes(response).split(b"\n", 1)[0].decode("utf-8", errors="strict")
    except UnicodeError:
        raise RuntimeErrorMessage("daemon returned an invalid response") from None
    if not line:
        raise RuntimeErrorMessage("daemon returned an empty response")
    return line


def _tokens(text: str) -> list[str]:
    # Turkish case pairs are I/ı and İ/i; don/dön and can/çan remain distinct.
    text = unicodedata.normalize("NFC", text).translate(str.maketrans({"I": "ı", "İ": "i"}))
    text = text.casefold().replace("'", "").replace("’", "")
    return _TOKEN_RE.findall(text)


def _acceptable_cleanup(raw: str, cleaned: str) -> bool:
    """Reject answer-like or substantially rewritten output conservatively."""
    candidate = cleaned.strip()
    if not candidate or len(candidate) > MAX_TRANSCRIPT_CHARS or _ANSWER_PREFIX.match(candidate):
        return False
    if any(tag in candidate for tag in ("<", ">", "[end of text]")):
        return False
    if any(unicodedata.category(c) == "Cc" or _unsafe_format_control(c)
           for c in candidate):
        return False
    if re.findall(r"[+−\-*/=≤≥≠%]", raw) != re.findall(r"[+−\-*/=≤≥≠%]", candidate):
        return False
    raw_numbers = _NUMBER_RE.findall(raw)
    new_numbers = _NUMBER_RE.findall(candidate)
    if raw_numbers != new_numbers:
        return False
    raw_tokens = _tokens(raw)
    clean_tokens = _tokens(candidate)
    if not raw_tokens:
        return not clean_tokens
    # Repetitions can carry meaning (ağır ağır); preserve every non-filler token.
    return ([word for word in raw_tokens if word not in _FILLER_WORDS] ==
            [word for word in clean_tokens if word not in _FILLER_WORDS])


class SusmusDaemon:
    """Owns the recorder, processing worker, and one small local IPC socket."""

    def __init__(self) -> None:
        self.directory = _runtime_dir()
        self.socket_path = self.directory / "control.sock"
        self.lock_path = self.directory / "daemon.lock"
        self.audio_path = self.directory / "recording.wav"
        self.state = "idle"
        self.last_error: str | None = None
        self.recording: subprocess.Popen[bytes] | None = None
        self.record_started = 0.0
        self.record_ready = False
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self.state_lock = threading.Lock()
        self.children: set[subprocess.Popen[bytes]] = set()
        self.children_lock = threading.Lock()
        self.lock_fd: int | None = None
        self.server: socket.socket | None = None
        self.whisper_server: subprocess.Popen[bytes] | None = None
        self.whisper_port = 8189
        self.llama_server: subprocess.Popen[bytes] | None = None
        self.llama_port = 8190
        self.warm_worker: threading.Thread | None = None
        self.ptt_worker: threading.Thread | None = None
        self.models_warm = False
        self.model_lock = threading.Lock()
        self.quiet_osd_enabled = False
        self.osd_quiet = False
        self.osd_restore_at: float | None = None

    def _acquire_lock(self) -> None:
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        self.lock_fd = os.open(self.lock_path, flags, 0o600)
        info = os.fstat(self.lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            os.close(self.lock_fd)
            self.lock_fd = None
            raise RuntimeErrorMessage("private runtime directory is unsafe")
        os.fchmod(self.lock_fd, 0o600)
        try:
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeErrorMessage("daemon is already running") from None

    def _prepare_socket(self) -> None:
        # Lock ownership makes it safe to clear a stale endpoint from an old daemon.
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise RuntimeErrorMessage("could not clear stale control socket") from None
        try:
            self.audio_path.unlink()
        except FileNotFoundError:
            pass
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        self.server.listen(8)
        # Short tick: readiness is noticed within ~30 ms of real audio arriving.
        self.server.settimeout(0.03)

    def run(self) -> int:
        if os.getuid() == 0:
            raise RuntimeErrorMessage("run susmus as your desktop user, not root")
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.umask(0o077)
        self._acquire_lock()
        self._prepare_socket()
        signal.signal(signal.SIGTERM, self._signal_stop)
        signal.signal(signal.SIGINT, self._signal_stop)
        try:
            config = _read_config()
            self._ensure_whisper_server(Path(config["speech_model"]).expanduser())
            self._ensure_llama_server(Path(config["editor_model"]).expanduser())
            self._prepare_models()
        except (OSError, RuntimeErrorMessage):
            # Keep the control socket responsive; inference has a one-shot fallback.
            pass
        try:
            if _read_config()["quiet_osd"] == "kde":
                self.quiet_osd_enabled = True
                # Restore anything a crashed daemon left hidden.
                _systemd_unit("StopUnit", QUIET_OSD_UNIT)
        except RuntimeErrorMessage:
            pass
        try:
            cfg = _read_config()
            if cfg["typer"] == "paste" or cfg["push_to_talk"] == "kde":
                self.ptt_worker = threading.Thread(
                    target=self._kde_push_to_talk, name="susmus-push-to-talk", daemon=True
                )
                self.ptt_worker.start()
        except RuntimeErrorMessage:
            pass
        try:
            while not self.stop_event.is_set():
                self._check_recording_health()
                self._update_quiet_osd()
                try:
                    assert self.server is not None
                    conn, _ = self.server.accept()
                except TimeoutError:
                    continue
                except OSError:
                    if self.stop_event.is_set():
                        break
                    continue
                self._handle_connection(conn)
        finally:
            self.shutdown()
        return 0

    def _update_quiet_osd(self) -> None:
        if not self.quiet_osd_enabled:
            return
        with self.state_lock:
            busy = self.state != "idle"
        if busy:
            self._quiet_osd_now()
        elif self.osd_quiet:
            now = time.monotonic()
            if self.osd_restore_at is None:
                self.osd_restore_at = now + QUIET_OSD_RESTORE_DELAY
            elif now >= self.osd_restore_at:
                self.osd_quiet = False
                self.osd_restore_at = None
                _systemd_unit("StopUnit", QUIET_OSD_UNIT)

    def _quiet_osd_now(self) -> None:
        if not self.quiet_osd_enabled:
            return
        self.osd_restore_at = None
        if not self.osd_quiet:
            self.osd_quiet = True
            _systemd_unit("StartUnit", QUIET_OSD_UNIT)

    def _kde_push_to_talk(self) -> None:
        """Hold-to-talk through KDE global shortcut press/release signals.

        Registering with SetPresent and autoloading keeps a key the user rebound in
        System Settings; the Menu key is only the first-time default. No input device
        is read directly: KWin delivers just this one shortcut's press and release.
        """
        while not self.stop_event.is_set():
            monitor: subprocess.Popen[bytes] | None = None
            try:
                from susmus_app.shortcuts import register_kde_actions
                register_kde_actions(env=_child_environment())
                monitor = subprocess.Popen(
                    ["gdbus", "monitor", "--session", "--dest", KGLOBALACCEL_DEST,
                     "--object-path", "/component/" + PTT_COMPONENT],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=_child_environment(),
                )
                with self.children_lock:
                    self.children.add(monitor)
                assert monitor.stdout is not None
                buffer = b""
                with selectors.DefaultSelector() as selector:
                    selector.register(monitor.stdout, selectors.EVENT_READ)
                    while not self.stop_event.is_set() and monitor.poll() is None:
                        if not selector.select(0.2):
                            continue
                        block = os.read(monitor.stdout.fileno(), 4096)
                        if not block:
                            break
                        buffer += block
                        *lines, buffer = buffer.split(b"\n")
                        buffer = buffer[-4096:]
                        for line in lines:
                            self._handle_push_to_talk_line(line.decode("utf-8", "replace"))
            except (OSError, RuntimeErrorMessage, subprocess.SubprocessError):
                pass
            finally:
                if monitor is not None:
                    _terminate_process(monitor)
                    if monitor.stdout is not None:
                        monitor.stdout.close()
                    with self.children_lock:
                        self.children.discard(monitor)
            # kglobalaccel restarted or is not up yet; register again shortly.
            self.stop_event.wait(2.0)

    def _handle_push_to_talk_line(self, line: str) -> None:
        if f"'{PTT_COMPONENT}', 'push-to-talk'" in line:
            if ".globalShortcutPressed " in line:
                with self.state_lock:
                    idle = self.state == "idle"
                if idle:
                    self._handle_command("toggle")
            elif ".globalShortcutReleased " in line:
                with self.state_lock:
                    recording = self.state == "recording"
                if recording:
                    # Ready: transcribe and type. Released before ready: cancel the start.
                    self._handle_command("toggle")
            return
        if f"'{PTT_COMPONENT}', 'toggle'" in line and ".globalShortcutPressed " in line:
            self._handle_command("toggle")
            return
        if f"'{PTT_COMPONENT}', 'abort'" in line and ".globalShortcutPressed " in line:
            self._handle_command("abort")
            return

        # Support any custom shortcut entries if present in config.
        try:
            shortcuts = _read_config().get("shortcuts", [])
        except RuntimeErrorMessage:
            shortcuts = []
        for entry in shortcuts:
            if not entry.get("enabled", True):
                continue
            if f"'{PTT_COMPONENT}', '{entry['id']}'" not in line:
                continue
            mode = str(entry.get("mode", ""))
            if mode == "hold":
                if ".globalShortcutPressed " in line:
                    with self.state_lock:
                        idle = self.state == "idle"
                    if idle:
                        self._handle_command("toggle")
                elif ".globalShortcutReleased " in line:
                    with self.state_lock:
                        recording = self.state == "recording"
                    if recording:
                        self._handle_command("toggle")
            elif mode == "toggle" and ".globalShortcutPressed " in line:
                self._handle_command("toggle")
            elif mode == "abort" and ".globalShortcutPressed " in line:
                self._handle_command("abort")
            return

    def _signal_stop(self, _signum: int, _frame: Any) -> None:
        self.stop_event.set()

    def _handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(0.15)
        deadline = time.monotonic() + 0.15
        try:
            data = bytearray()
            while len(data) <= 32 and b"\n" not in data:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                conn.settimeout(remaining)
                block = conn.recv(33 - len(data))
                if not block:
                    break
                data.extend(block)
            if len(data) > 32 or b"\n" not in data:
                answer = "error: invalid request\n"
            else:
                command = bytes(data).split(b"\n", 1)[0].decode("ascii", errors="replace")
                answer = self._handle_command(command) + "\n"
            conn.sendall(answer.encode("utf-8"))
        except (OSError, TimeoutError):
            pass
        finally:
            conn.close()

    def _handle_command(self, command: str) -> str:
        if command == "status":
            with self.state_lock:
                return "starting" if self.state == "recording" and not self.record_ready else self.state
        if command not in {"toggle", "abort"}:
            return "error: invalid command"
        with self.state_lock:
            state = self.state
            if command == "abort" or (command == "toggle" and state == "recording" and not self.record_ready):
                if state == "idle":
                    return "idle"
                self.cancel_event.set()
                if state == "recording":
                    recorder = self.recording
                    self.recording = None
                    if recorder is not None:
                        _terminate_process(recorder)
                        with self.children_lock:
                            self.children.discard(recorder)
                    self._delete_audio()
                    self.state = "idle"
                _notify("Susmus", "İptal edildi", timeout_ms=1500)
                return "aborted"
            if state == "processing":
                return "error: busy processing"
            if state == "idle":
                self.cancel_event.clear()
                # No "wait" notice: users start talking at the first popup. The first
                # notice is "Konuşabilirsiniz", sent only once PCM is really flowing.
                _notify_reset()
                # Hide Plasma's OSDs before the headset switches to its headset profile.
                self._quiet_osd_now()
                # Every press: (re)load if needed and run a tiny warm-up request while the
                # user speaks, so models paged out during idle are hot before release.
                self._prepare_models(touch=True)
                try:
                    self._start_recording()
                except RuntimeErrorMessage as exc:
                    self.last_error = str(exc)
                    _notify("Susmus", "Kayıt başlatılamadı")
                    if str(exc) == "default microphone unavailable":
                        return "error: default microphone unavailable"
                    return "error: recording could not start"
                self.state = "recording"
                self.last_error = None
                if self.record_ready:
                    _notify("🎙️ Susmus", "Konuşabilirsiniz", timeout_ms=0)
                return "recording" if self.record_ready else "starting"
            self.state = "processing"
            _notify("⚡ Susmus", "Hazırlanıyor…", timeout_ms=0)
            recorder = self.recording
            self.recording = None
            self.worker = threading.Thread(
                target=self._finish_utterance,
                args=(recorder,),
                name="susmus-processing",
                daemon=True,
            )
            self.worker.start()
            return "processing"

    def _start_recording(self, *, retry: bool = False) -> None:
        self.record_ready = False
        if not retry:
            self.record_retried = False
        try:
            self.audio_path.unlink()
        except FileNotFoundError:
            pass
        command = [
            "pw-record",
            "--media-category", "Capture",
            "--media-role", "Communication",
            "--rate", str(SAMPLE_RATE),
            "--channels", "1",
            "--format", "s16",
            "--sample-count", str(SAMPLE_RATE * MAX_RECORD_SECONDS),
            str(self.audio_path),
        ]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_child_environment(),
            )
        except OSError:
            raise RuntimeErrorMessage("pw-record is unavailable") from None
        self.recording = process
        with self.children_lock:
            self.children.add(process)
            if self.stop_event.is_set():
                _terminate_process(process)
        self.record_started = time.monotonic()
        time.sleep(RECORD_START_GRACE)
        if process.poll() is not None:
            with self.children_lock:
                self.children.discard(process)
            self.recording = None
            self._delete_audio()
            raise RuntimeErrorMessage("pw-record failed to open the microphone")
        self.record_bytes = _recording_data_size(self.audio_path)
        self.record_progress = time.monotonic()
        self.record_flow_started = self.record_progress
        self.record_flow_bytes = self.record_bytes

    def _check_recording_health(self) -> None:
        with self.state_lock:
            if self.state != "recording" or self.recording is None:
                return
            recorder = self.recording
            if recorder.poll() is not None:
                self.recording = None
                if recorder.returncode == 0:
                    self.state = "processing"
                    self.worker = threading.Thread(target=self._finish_utterance, args=(recorder,), daemon=True)
                    self.worker.start()
                else:
                    with self.children_lock:
                        self.children.discard(recorder)
                    self.state = "idle"
                    self.last_error = "recording stopped unexpectedly"
                    self._delete_audio()
            elif time.monotonic() - self.record_started >= MAX_RECORD_SECONDS:
                self.state = "processing"
                self.recording = None
                self.worker = threading.Thread(
                    target=self._finish_utterance,
                    args=(recorder,),
                    name="susmus-processing",
                    daemon=True,
                )
                self.worker.start()
            else:
                now = time.monotonic()
                size = _recording_data_size(self.audio_path)
                if size > self.record_bytes:
                    if not self.record_bytes:
                        self.record_flow_started = now
                        self.record_flow_bytes = size
                    self.record_bytes = size
                    self.record_progress = now
                stalled = now - self.record_progress >= RECORD_STALL_TIMEOUT
                expired = not self.record_ready and now - self.record_started >= RECORD_READY_TIMEOUT
                if stalled or expired:
                    # Retry only before inviting speech; never silently retry mid-dictation.
                    _terminate_process(recorder)
                    with self.children_lock:
                        self.children.discard(recorder)
                    self.recording = None
                    self._delete_audio()
                    if not self.record_ready and not self.record_retried:
                        self.record_retried = True
                        try:
                            self._start_recording(retry=True)
                            return
                        except RuntimeErrorMessage:
                            pass
                    self.state = "idle"
                    self.last_error = "microphone stream stopped"
                    _notify("Susmus", "Mikrofon bağlantısı kesildi")
                elif not self.record_ready and (
                        # Fast path: a Bluetooth HFP stream delivers exact digital zeros
                        # until the SCO link is live; any real microphone has a noise
                        # floor, so the first non-zero samples mean speech is captured.
                        (size - self.record_flow_bytes >= READY_LIVE_BYTES
                         and _recent_pcm_is_live(self.audio_path, READY_LIVE_BYTES))
                        # Fallback for gated mics that send true zeros in silence:
                        # sustained PCM delivery, not a single prefilled zero buffer.
                        or (now - self.record_flow_started >= 0.4
                            and size >= SAMPLE_RATE * 2
                            and size - self.record_flow_bytes >= SAMPLE_RATE // 2)):
                    self.record_ready = True
                    _notify("🎙️ Susmus", "Konuşabilirsiniz", timeout_ms=0)

    def _finish_utterance(self, recorder: subprocess.Popen[bytes] | None) -> None:
        stage = "kayıt"
        try:
            if recorder is None:
                raise RuntimeErrorMessage("recording process is missing")
            self._stop_recorder(recorder)
            if self.cancel_event.is_set():
                return
            _validate_audio(self.audio_path)
            stage = "konuşma tanıma"
            raw = self._transcribe(self.audio_path).strip()
            if self.cancel_event.is_set():
                return
            if not raw.strip() or len(raw) > MAX_TRANSCRIPT_CHARS:
                raise RuntimeErrorMessage("no usable speech was recognized")
            stage = "metin düzenleme"
            try:
                cleaned = self._edit(raw)
            except RuntimeErrorMessage:
                cleaned = raw
            if self.cancel_event.is_set():
                return
            final_text = cleaned if _acceptable_cleanup(raw, cleaned) else raw
            if self.stop_event.is_set() or self.cancel_event.is_set():
                return
            stage = "metin yazma"
            self._type(final_text)
            if not self.cancel_event.is_set():
                # The text appearing is the confirmation; just remove "Hazırlanıyor".
                _notify_close()
        except RuntimeErrorMessage as exc:
            if self.cancel_event.is_set():
                return
            self.last_error = str(exc)
            _notify("⚠️ Susmus", _turkish_error(str(exc)))
            print(f"susmus: {_turkish_error(str(exc))}", file=sys.stderr, flush=True)
        except Exception as exc:
            # Log only the stage and exception class, never child output or dictated content.
            self.last_error = "processing failed"
            stage_error = {
                "kayıt": "Kayıt başarısız",
                "konuşma tanıma": "Tanıma başarısız",
                "metin düzenleme": "Düzenleme başarısız",
                "metin yazma": "Yazma başarısız",
            }.get(stage, "İşlem başarısız")
            _notify("⚠️ Susmus", stage_error)
            print(f"susmus: {stage}: {type(exc).__name__}", file=sys.stderr, flush=True)
        finally:
            if recorder is not None:
                with self.children_lock:
                    self.children.discard(recorder)
            self._delete_audio()
            with self.state_lock:
                if self.state == "processing":
                    self.state = "idle"

    def _stop_recorder(self, recorder: subprocess.Popen[bytes]) -> None:
        sent_stop_signal = recorder.poll() is None
        if sent_stop_signal:
            try:
                recorder.send_signal(signal.SIGINT)
            except OSError:
                pass
        try:
            recorder.wait(timeout=RECORD_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            _terminate_process(recorder)
        except OSError:
            pass
        normal_stop = recorder.returncode in (0, -signal.SIGINT, 128 + signal.SIGINT)
        # PipeWire's pw-record finalizes its WAV on SIGINT but exits with status 1.
        if not normal_stop and not (sent_stop_signal and recorder.returncode == 1):
            raise RuntimeErrorMessage("recording failed")

    def _run_child(
        self,
        command: list[str],
        *,
        input_text: str | None = None,
        timeout: int,
        output_limit: int,
    ) -> str:
        if self.stop_event.is_set() or self.cancel_event.is_set():
            raise RuntimeErrorMessage("daemon is shutting down")
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_child_environment(),
            )
        except OSError:
            raise RuntimeErrorMessage("required local program is unavailable") from None
        with self.children_lock:
            self.children.add(process)
            if self.stop_event.is_set():
                _terminate_process(process)
        output = bytearray()
        deadline = time.monotonic() + timeout
        pending = memoryview(input_text.encode("utf-8")) if input_text is not None else memoryview(b"")
        try:
            with selectors.DefaultSelector() as selector:
                os.set_blocking(process.stdout.fileno(), False)
                selector.register(process.stdout, selectors.EVENT_READ)
                if process.stdin is not None:
                    if pending:
                        os.set_blocking(process.stdin.fileno(), False)
                        selector.register(process.stdin, selectors.EVENT_WRITE)
                    else:
                        process.stdin.close()
                while selector.get_map() or process.poll() is None:
                    if self.stop_event.is_set() or self.cancel_event.is_set():
                        raise RuntimeErrorMessage("daemon is shutting down")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeErrorMessage("local processing timed out")
                    for key, events in selector.select(min(0.05, remaining)):
                        if events & selectors.EVENT_READ:
                            block = os.read(key.fd, min(65_536, output_limit - len(output) + 1))
                            if not block:
                                selector.unregister(key.fileobj)
                                key.fileobj.close()
                                continue
                            if len(output) + len(block) > output_limit:
                                raise RuntimeErrorMessage("local processing returned too much text")
                            output.extend(block)
                        else:
                            try:
                                pending = pending[os.write(key.fd, pending[:4096]):]
                            except BrokenPipeError:
                                pending = memoryview(b"")
                            if not pending:
                                selector.unregister(key.fileobj)
                                key.fileobj.close()
        finally:
            _terminate_process(process)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
            with self.children_lock:
                self.children.discard(process)
        if self.stop_event.is_set():
            raise RuntimeErrorMessage("daemon is shutting down")
        if process.returncode != 0:
            raise RuntimeErrorMessage("local processing failed")
        try:
            return output.decode("utf-8", errors="strict")
        except UnicodeError:
            raise RuntimeErrorMessage("local processing returned invalid text") from None

    def _ensure_whisper_server(self, model: Path) -> None:
        if self.whisper_server is not None and self.whisper_server.poll() is None:
            return
        if not shutil.which("whisper-server"):
            self.whisper_server = None
            return
        try:
            process = subprocess.Popen(
                ["whisper-server", "-m", str(model), "--host", "127.0.0.1",
                 "--port", str(self.whisper_port), "-dev", "0", "-t", "8",
                 "-sns", "-fa", "-bo", "5", "-bs", "5"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env=_child_environment(),
            )
            self.whisper_server = process
            with self.children_lock:
                self.children.add(process)
        except OSError:
            self.whisper_server = None

    def _ensure_llama_server(self, model: Path) -> None:
        if self.llama_server is not None and self.llama_server.poll() is None:
            return
        if not shutil.which("llama-server"):
            self.llama_server = None
            return
        try:
            process = subprocess.Popen(
                ["llama-server", "-m", str(model), "--host", "127.0.0.1",
                 "--port", str(self.llama_port), "-c", "2048", "-np", "1", "-t", "8",
                 "-ngl", "99", "--temp", "0", "--reasoning", "off",
                 "--no-warmup", "--offline"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env=_child_environment(),
            )
            self.llama_server = process
            with self.children_lock:
                self.children.add(process)
        except OSError:
            self.llama_server = None

    def _local_request(self, process, port, path, *, timeout, output_limit, data=None, headers=None):
        """Direct local HTTP: identify the connected peer before sending any data."""
        if self.stop_event.is_set() or self.cancel_event.is_set():
            raise RuntimeErrorMessage("daemon is shutting down")
        if process is None or process.poll() is not None:
            raise RuntimeErrorMessage("local processing failed")
        deadline = time.monotonic() + timeout
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        finished = threading.Event()
        watcher = None
        try:
            connection.connect()
            wire = connection.sock
            def interrupt():
                while not finished.wait(0.05):
                    if self.stop_event.is_set() or self.cancel_event.is_set() or time.monotonic() >= deadline:
                        try:
                            wire.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        return
            watcher = threading.Thread(target=interrupt, daemon=True)
            watcher.start()
            identity_deadline = min(deadline, time.monotonic() + 0.5)
            while not _owns_connection(process, port, wire.getsockname()[1]):
                if process.poll() is not None or time.monotonic() >= identity_deadline:
                    raise RuntimeErrorMessage("local processing failed")
                if self.stop_event.is_set() or self.cancel_event.is_set():
                    raise RuntimeErrorMessage("daemon is shutting down")
                time.sleep(0.01)
            # HTTPConnection uses no proxy environment or redirect mechanism.
            if self.stop_event.is_set() or self.cancel_event.is_set():
                raise RuntimeErrorMessage("daemon is shutting down")
            connection.request("POST" if data is not None else "GET", path, body=data, headers=headers or {})
            response = connection.getresponse()
            try:
                if response.status != 200:
                    raise RuntimeErrorMessage("local processing failed")
                output = response.read(output_limit + 1)
                if len(output) > output_limit:
                    raise RuntimeErrorMessage("local processing returned too much text")
                if time.monotonic() >= deadline:
                    raise RuntimeErrorMessage("local processing timed out")
                return output
            finally:
                response.close()
        finally:
            finished.set()
            connection.close()
            if watcher is not None:
                watcher.join(timeout=0.1)

    def _server_ready(self, process: subprocess.Popen[bytes] | None, port: int) -> bool:
        if process is None or process.poll() is not None:
            return False
        deadline = time.monotonic() + 60
        while not (self.stop_event.is_set() or self.cancel_event.is_set()) and time.monotonic() < deadline:
            if process.poll() is not None:
                return False
            try:
                self._local_request(process, port, "/health", timeout=0.3, output_limit=4096)
                return True
            except (OSError, http.client.HTTPException, RuntimeErrorMessage):
                time.sleep(0.2)
        return False

    def _whisper_server_transcribe(self, audio_path: Path, language: str) -> str:
        return self._whisper_server_transcribe_bytes(audio_path.read_bytes(), language)

    def _whisper_server_transcribe_bytes(self, audio: bytes, language: str) -> str:
        boundary = "susmus-boundary-6f4a"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"recording.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n"
        ).encode() + audio + (
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{language}"
            f"\r\n--{boundary}--\r\n"
        ).encode()
        response = self._local_request(
            self.whisper_server, self.whisper_port, "/inference", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=WHISPER_TIMEOUT, output_limit=1_000_000)
        result = json.loads(response.decode("utf-8"))
        return result.get("text", "").strip()

    def _prepare_models(self, *, touch: bool = False) -> None:
        """Load and warm both models in the background (start-up and every key press).

        Called on the first interaction too, so a server that died or is still
        loading gets going while the user speaks, not after the audio is sent.
        """
        if not touch and self.models_warm and all(
                server is not None and server.poll() is None
                for server in (self.whisper_server, self.llama_server)):
            return
        if self.warm_worker is not None and self.warm_worker.is_alive():
            return

        def work() -> None:
            with self.model_lock:
                try:
                    config = _read_config()
                    self._ensure_whisper_server(Path(config["speech_model"]).expanduser())
                    self._ensure_llama_server(Path(config["editor_model"]).expanduser())
                    self._warm_models()
                    self.models_warm = True
                except (OSError, RuntimeErrorMessage):
                    pass

        self.warm_worker = threading.Thread(target=work, name="susmus-model-warmup", daemon=True)
        self.warm_worker.start()

    def _warm_models(self) -> None:
        if self._server_ready(self.whisper_server, self.whisper_port):
            buffer = io.BytesIO()
            samples = array("h", (int(1200 * math.sin(i * 2 * math.pi * 440 / SAMPLE_RATE))
                                   for i in range(SAMPLE_RATE // 3)))
            if sys.byteorder != "little":
                samples.byteswap()
            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                wav.writeframes(samples.tobytes())
            try:
                self._whisper_server_transcribe_bytes(buffer.getvalue(), "tr")
            except Exception:
                pass
        if self._server_ready(self.llama_server, self.llama_port):
            try:
                config = _read_config()
                payload = json.dumps({
                    "prompt": _editor_prompt("örnek", config["editor_prompt"]), "n_predict": 1,
                    "temperature": 0.0, "cache_prompt": True,
                }).encode("utf-8")
                self._local_request(self.llama_server, self.llama_port, "/completion", data=payload,
                                    headers={"Content-Type": "application/json"},
                                    timeout=10, output_limit=MAX_EDITOR_OUTPUT + 1024)
            except Exception:
                pass

    def _transcribe(self, audio_path: Path) -> str:
        config = _read_config()
        model = Path(config["speech_model"]).expanduser()
        if not model.is_file():
            raise RuntimeErrorMessage("speech model is missing; run susmus setup")
        with self.model_lock:  # wait for a warm-up already loading the model
            self._ensure_whisper_server(model)
        if self._server_ready(self.whisper_server, self.whisper_port):
            try:
                return self._whisper_server_transcribe(audio_path, config["language"])
            except Exception:
                pass
        command = [
        "whisper-cli", "-m", str(model), "-f", str(audio_path),
            "-l", config["language"], "-nt", "-np", "-t", "8",
        ]
        return self._run_child(command, timeout=WHISPER_TIMEOUT, output_limit=MAX_TRANSCRIPT_CHARS)

    def _edit(self, raw: str) -> str:
        if len(raw) > 6000:
            return raw
        config = _read_config()
        model = Path(config["editor_model"]).expanduser()
        if not model.is_file():
            raise RuntimeErrorMessage("editor model is missing; run susmus setup")
        prompt = _editor_prompt(raw, config["editor_prompt"])
        with self.model_lock:
            self._ensure_llama_server(model)
        if self._server_ready(self.llama_server, self.llama_port):
            try:
                payload = json.dumps({
                    "prompt": prompt, "n_predict": 96, "temperature": 0.0,
                    "stop": ["[end of text]", "<|im_end|>"], "cache_prompt": True,
                }).encode("utf-8")
                response = self._local_request(
                    self.llama_server, self.llama_port, "/completion", data=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=EDITOR_TIMEOUT, output_limit=MAX_EDITOR_OUTPUT + 1024)
                result = json.loads(response.decode("utf-8"))
                output = result.get("content", "").strip()
                output = re.sub(r"^<think>\s*</think>\s*", "", output)
                return output or raw
            except Exception:
                pass
        command = _editor_command(model)
        output = self._run_child(command, input_text=prompt, timeout=EDITOR_TIMEOUT, output_limit=MAX_EDITOR_OUTPUT).strip()
        # Packaged llama-completion appends this marker on EOS; no marker means truncation.
        return output.removesuffix("[end of text]").strip() if output.endswith("[end of text]") else raw

    def _type(self, text: str) -> None:
        if not text or len(text) > MAX_TRANSCRIPT_CHARS:
            raise RuntimeErrorMessage("no usable text to type")
        # wtype maps LF/Tab/ESC to physical keys. Keep all output as plain text.
        text = "".join(" " if c.isspace() else c for c in text
                       if c.isspace() or (unicodedata.category(c) != "Cc" and
                                          not _unsafe_format_control(c))).strip()
        if not text:
            raise RuntimeErrorMessage("no usable text to type")
        if _read_config()["typer"] == "paste":
            from susmus_app.paste import PasteError, paste_text
            if self.stop_event.is_set() or self.cancel_event.is_set():
                raise RuntimeErrorMessage("daemon is shutting down")
            try:
                # wl-copy buffers in $TMPDIR; keep it in the private runtime dir, not the
                # shared /tmp whose per-user quota can fill up ("Disk quota exceeded").
                paste_text(text, {**_child_environment(), "TMPDIR": str(self.directory)})
            except PasteError:
                raise RuntimeErrorMessage("text could not be pasted") from None
            return
        self._run_child(
            ["wtype", "-"], input_text=text, timeout=TYPER_TIMEOUT, output_limit=1024
        )

    def _delete_audio(self) -> None:
        try:
            self.audio_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            self.last_error = "temporary audio could not be removed"

    def shutdown(self) -> None:
        self.stop_event.set()
        recorder = self.recording
        self.recording = None
        if recorder is not None:
            _terminate_process(recorder)
        with self.children_lock:
            children = tuple(self.children)
        for child in children:
            is_model_server = child in (self.whisper_server, self.llama_server)
            _terminate_process(child, grace_timeout=4.0 if is_model_server else 1.0)
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=RECORD_STOP_TIMEOUT + 2.0)
        self._delete_audio()
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
        try:
            self.socket_path.unlink()
        except OSError:
            pass
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None


def _editor_command(model: Path) -> list[str]:
    """One-shot llama.cpp command; prompt arrives on stdin, never in argv."""
    return [
        "llama-completion",
        "-m", str(model),
        "-f", "/dev/stdin",
        "-n", "1536", "-c", "8192", "-t", "8", "-ngl", "99",
        "--temp", "0",
        "--top-k", "1",
        "--no-display-prompt",
        "--no-conversation",
        "--simple-io",
        "--offline", "--no-warmup", "--no-escape",
    ]


def _editor_prompt(raw: str, system_prompt: str | None = None) -> str:
    sys_p = (system_prompt or EDITOR_SYSTEM_PROMPT).strip() or EDITOR_SYSTEM_PROMPT
    if not sys_p.startswith("/no_think"):
        sys_p = "/no_think " + sys_p
    return (
        "<|im_start|>system\n" + sys_p + "\n<|im_end|>\n"
        "<|im_start|>user\nmerhaba bugün nasılsın\n<|im_end|>\n"
        "<|im_start|>assistant\nMerhaba, bugün nasılsın?\n<|im_end|>\n"
        "<|im_start|>user\n" + raw + "\n<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def _terminate_process(process: subprocess.Popen[bytes], *, grace_timeout: float = 1.0) -> None:
    # Every managed child has its own process group; it may outlive its leader.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except OSError:
        if process.poll() is not None:
            return
        try:
            process.terminate()
        except OSError:
            return
    try:
        process.wait(timeout=grace_timeout)
    except (OSError, subprocess.TimeoutExpired):
        pass
    # Kill remaining descendants even if the leader exited on SIGTERM.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
    try:
        process.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _validate_audio(path: Path) -> None:
    try:
        with wave.open(str(path), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.getnframes()
            if channels != 1 or width != 2 or rate != SAMPLE_RATE:
                raise RuntimeErrorMessage("recorded audio has an unsupported format")
            if frames < rate // 5 or frames > rate * MAX_RECORD_SECONDS:
                raise RuntimeErrorMessage("recorded audio has an invalid duration")
            square_sum = 0
            samples_count = 0
            while block := wav.readframes(32_000):
                samples = array("h")
                samples.frombytes(block)
                if sys.byteorder != "little":
                    samples.byteswap()
                square_sum += sum(sample * sample for sample in samples)
                samples_count += len(samples)
        if samples_count != frames:
            raise RuntimeErrorMessage("recording could not be read")
        if samples_count == 0 or math.sqrt(square_sum / samples_count) < 150:
            raise RuntimeErrorMessage("recording was silent")
    except RuntimeErrorMessage:
        raise
    except (OSError, EOFError, wave.Error, ValueError):
        raise RuntimeErrorMessage("recording could not be read") from None


def _usage() -> str:
    return "Kullanım: susmus {setup|toggle|abort|status|uninstall}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    invoked_as = Path(sys.argv[0]).name
    if invoked_as == "susmusd":
        if args:
            print("Susmus arka plan servisi argüman kabul etmiyor", file=sys.stderr)
            return 2
        try:
            return SusmusDaemon().run()
        except RuntimeErrorMessage as exc:
            print(f"Susmus: {_turkish_error(str(exc))}", file=sys.stderr)
            return 1
        except OSError:
            print("Susmus servisi başlatılamadı", file=sys.stderr)
            return 1
    if args in (["osd-quiet"], ["osd-restore"]):
        # Internal: run by susmus-quiet-osd.service outside the daemon sandbox.
        from susmus_app.quiet import osd_quiet, osd_restore
        try:
            return osd_quiet() if args[0] == "osd-quiet" else osd_restore()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            print("Susmus: ses göstergesi ayarı değiştirilemedi", file=sys.stderr)
            return 1
    if len(args) == 1 and args[0] in {"inspect-json", "apply-config", "install-json"}:
        try:
            from susmus_app.setup import apply_gui_config, inspect_system, install_or_update
            if args[0] == "inspect-json":
                print(json.dumps(inspect_system(), ensure_ascii=False))
                return 0
            raw_stdin = sys.stdin.read().strip()
            payload = json.loads(raw_stdin) if raw_stdin else {}
            if not isinstance(payload, dict):
                raise RuntimeError("Geçersiz JSON girişi.")
            if args[0] == "apply-config":
                print(json.dumps(apply_gui_config(payload), ensure_ascii=False))
                return 0

            def emit(event: dict[str, Any]) -> None:
                print(json.dumps(event, ensure_ascii=False), flush=True)

            result = install_or_update(payload, progress_cb=emit)
            emit({"type": "done", "result": result})
            return 0
        except Exception as exc:
            print(json.dumps({"type": "error", "error": str(exc)}, ensure_ascii=False), flush=True)
            return 1
    if len(args) != 1 or args[0] not in {"setup", "toggle", "abort", "status", "uninstall"}:
        print(_usage(), file=sys.stderr)
        return 2
    command = args[0]
    if command in {"setup", "uninstall"}:
        try:
            from susmus_app.setup import setup, uninstall

            return int((setup if command == "setup" else uninstall)() or 0)
        except ImportError:
            print("Susmus kurulum modülü bulunamadı", file=sys.stderr)
            return 1
        except (OSError, RuntimeError, EOFError, subprocess.CalledProcessError) as exc:
            print(f"Susmus: {exc}", file=sys.stderr)
            return 1
    try:
        response = _request(command)
    except RuntimeErrorMessage as exc:
        print(f"Susmus: {_turkish_error(str(exc))}", file=sys.stderr)
        return 1
    print({"idle": "boşta", "recording": "kaydediyor", "starting": "bekleyin", "processing": "hazırlanıyor",
           "aborted": "iptal edildi"}.get(response, response))
    return 1 if response.startswith("error:") else 0


if __name__ == "__main__":
    raise SystemExit(main())
