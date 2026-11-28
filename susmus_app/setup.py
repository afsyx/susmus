"""Install susmus's user files and download its fixed local models."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any, Callable

from susmus_app import __version__
from susmus_app.gpu import detect_gpu
from susmus_app.shortcuts import (
    default_shortcuts,
    normalize_shortcuts,
    register_kde_actions,
    unregister_all_kde_shortcuts,
    unregister_kde_actions,
)


APP = "susmus"
PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / APP
LIB_DIR = Path.home() / ".local/lib/susmus"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP
BIN_DIR = Path.home() / ".local/bin"
SERVICE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user"
SERVICE_PATH = SERVICE_DIR / "susmus.service"
QUIET_UNIT_PATH = SERVICE_DIR / "susmus-quiet-osd.service"
CONFIG_PATH = CONFIG_DIR / "config.json"
APPLICATIONS_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "applications"
KGLOBALACCEL = ("org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel")
# Qt key codes: Meta=0x10000000, Shift=0x02000000, Space=0x20.
KDE_SHORTCUTS = (
    ("susmus-toggle.desktop", "toggle", "Susmus: kaydı başlat / bitir", 0x10000020, "Meta+Space"),
    ("susmus-abort.desktop", "abort", "Susmus: kaydı iptal et", 0x12000020, "Meta+Shift+Space"),
)

SPEECH_NAME = "ggml-large-v3-turbo-q5_0.bin"
EDITOR_NAME = "Qwen3-1.7B-Q4_K_M.gguf"
SPEECH_MODEL = DATA_DIR / "models" / SPEECH_NAME
EDITOR_MODEL = DATA_DIR / "models" / EDITOR_NAME

# Immutable upstream revisions. Hashes are Git LFS/Xet SHA-256 values.
MODELS = (
    (
        "Konuşma modeli",
        SPEECH_MODEL,
        "https://huggingface.co/ggerganov/whisper.cpp/resolve/98aa99a0a9db05ae2342309f5096248665f7cba3/ggml-large-v3-turbo-q5_0.bin?download=true",
        "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        574_041_195,
    ),
    (
        "Metin düzenleme modeli",
        EDITOR_MODEL,
        "https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/7fb011e9aee6e4dc7adf8430df9ea8de6a466aa3/Qwen3-1.7B-Q4_K_M.gguf?download=true",
        "228fb5627f7510b8b3516cdb6435e4b0d2a2bf330fe5b0ab19284a3570a8bb1f",
        1_107_408_544,
    ),
)

PACKAGES = {
    "python3": "python",
    "pw-record": "pipewire",
    "whisper-cli": "whisper-cpp",
    "whisper-server": "whisper-cpp",
    "llama-completion": "llama-cpp",
    "llama-server": "llama-cpp",
    "notify-send": "libnotify",
}
DESKTOP_PACKAGES = {
    "niri": {"wtype": "wtype"},
    # KWin offers no virtual-keyboard protocol to ordinary clients; paste instead.
    "kde": {"wl-copy": "wl-clipboard", "gdbus": "glib2", "kwriteconfig6": "kconfig"},
}


def _run(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=10)


def _say(message: str) -> None:
    print(message, flush=True)


def _detect_desktop() -> str:
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    if os.environ.get("NIRI_SOCKET") or "NIRI" in desktops:
        return "niri"
    if "KDE" in desktops:
        return "kde"
    raise RuntimeError("Desteklenen masaüstü bulunamadı; Niri veya KDE Plasma Wayland oturumu açın.")


def _check_platform() -> str:
    _reject_root()
    if not Path("/etc/arch-release").exists():
        raise RuntimeError("Susmus kurulumu yalnızca Arch Linux'u destekler.")
    if not os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("Kurulumdan önce Niri veya KDE Plasma Wayland oturumunu açın.")
    desktop = _detect_desktop()
    if desktop == "kde":
        _check_kde()
    else:
        _check_niri()
    if not os.environ.get("XDG_RUNTIME_DIR"):
        raise RuntimeError("XDG_RUNTIME_DIR bulunamadı; systemd kullanıcı oturumuyla giriş yapın.")
    try:
        _run(["systemctl", "--user", "show-environment"])
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("systemd kullanıcı oturumu kullanılamıyor.") from exc
    return desktop


def _check_kde() -> None:
    # Paste needs a seat-granted uinput ACL (logind uaccess); never ask for root.
    if not os.access("/dev/uinput", os.W_OK):
        raise RuntimeError("/dev/uinput yazılamıyor; yerel masaüstü oturumundan kurun.")


def _check_niri() -> None:
    if not shutil.which("niri"):
        raise RuntimeError("Niri PATH içinde bulunamadı.")
    if not os.environ.get("NIRI_SOCKET"):
        raise RuntimeError("Niri oturumu doğrulanamadı; NIRI_SOCKET bulunamadı.")
    try:
        _run(["niri", "msg", "--json", "version"])
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Niri oturumu doğrulanamadı; kurulumu Niri içinden başlatın.") from exc


def _reject_root() -> None:
    if os.getuid() == 0:
        raise RuntimeError("Kurulumu masaüstü kullanıcınızla çalıştırın; root olarak değil.")


def _missing_packages(desktop: str = "niri") -> list[str]:
    needed = {**PACKAGES, **DESKTOP_PACKAGES[desktop]}
    missing = {package for command, package in needed.items() if not shutil.which(command)}
    if not Path("/usr/lib/ggml/libggml-vulkan.so").is_file():
        missing.add("ggml-vulkan")
    return sorted(missing)


def _install_packages(packages: list[str], desktop: str = "niri") -> None:
    if not packages:
        return
    print("Gerekli Arch paketleri eksik: " + " ".join(packages))
    answer = input("Paketler şimdi pacman ile kurulsun mu? [E/h] ").strip().lower()
    if answer not in ("", "e", "evet", "y", "yes"):
        raise RuntimeError("Paketleri kurup Susmus kurulumunu yeniden çalıştırın.")
    try:
        subprocess.run(["sudo", "pacman", "-S", "--needed", *packages], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Paket kurulamadı. pacman/sudo sorununu düzeltip kurulumu yeniden çalıştırın.") from exc
    still_missing = _missing_packages(desktop)
    if still_missing:
        raise RuntimeError("Kurulumdan sonra eksik kalan paketler: " + ", ".join(still_missing))


def _download(
    label: str,
    target: Path,
    url: str,
    sha256: str,
    expected_size: int | None,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> None:
    if target.is_file() and (expected_size is None or target.stat().st_size == expected_size):
        digest = _sha256(target)
        if digest == sha256:
            if on_progress is None:
                _say(f"{label}: zaten kurulu")
            else:
                on_progress(expected_size or target.stat().st_size, expected_size or target.stat().st_size)
            return

    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".part", dir=target.parent)
    digest = hashlib.sha256()
    count = 0
    try:
        if on_progress is None:
            size_label = f" ({expected_size / 1_000_000_000:.2f} GB)" if expected_size else ""
            _say(f"{label} indiriliyor{size_label}…")
        request = urllib.request.Request(url, headers={"User-Agent": "susmus/0.1"})
        with os.fdopen(fd, "wb") as output, urllib.request.urlopen(request, timeout=30) as response:
            total_size = expected_size
            if total_size is None:
                try:
                    total_size = int(response.headers.get("Content-Length", "")) or None
                except ValueError:
                    total_size = None
            last_emit = 0.0
            while True:
                limit = min(1024 * 1024, expected_size - count + 1) if expected_size is not None else 1024 * 1024
                chunk = response.read(limit)
                if not chunk:
                    break
                if expected_size is not None and count + len(chunk) > expected_size:
                    raise RuntimeError(f"{label} indirme boyutu uyuşmadı; yeniden deneyin.")
                output.write(chunk)
                digest.update(chunk)
                count += len(chunk)
                if on_progress is not None:
                    now = time.monotonic()
                    if now - last_emit >= 0.2 or (total_size and count >= total_size):
                        last_emit = now
                        on_progress(count, total_size)
                elif total_size:
                    percent = min(100, int(count * 100 / total_size))
                    print(f"\r{label}: {percent}%", end="", flush=True)
                else:
                    print(f"\r{label}: {count / 1_000_000:.0f} MB", end="", flush=True)
            output.flush()
            os.fsync(output.fileno())
        if on_progress is None:
            print(flush=True)
        if expected_size is not None and count != expected_size:
            raise RuntimeError(f"{label} indirme boyutu uyuşmadı; yeniden deneyin.")
        if digest.hexdigest() != sha256:
            raise RuntimeError(f"{label} SHA-256 doğrulaması başarısız; indirilen dosya silindi.")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _resource_file(rel_path: str) -> Path | None:
    """Locate bundled systemd units or LICENSE across repo, AppDir, or installed data."""
    candidates = [REPO_ROOT / rel_path]
    appdir = os.environ.get("APPDIR")
    if appdir:
        candidates.append(Path(appdir) / "usr/share/susmus" / rel_path)
    name = Path(rel_path).name
    candidates.extend([DATA_DIR / name, LIB_DIR / name])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _install_program() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    LIB_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(LIB_DIR, 0o700)
    destination = LIB_DIR / "susmus_app"
    staging = _unused_sibling(LIB_DIR, ".susmus_app.stage-")
    backup: Path | None = None
    try:
        shutil.copytree(PACKAGE_ROOT, staging,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for path in staging.rglob("*.py"):
            os.chmod(path, 0o600)

        if destination.exists() or destination.is_symlink():
            backup = _unused_sibling(LIB_DIR, ".susmus_app.backup-")
            os.replace(destination, backup)
        try:
            os.replace(staging, destination)
        except OSError:
            if backup is not None:
                try:
                    os.replace(backup, destination)
                    backup = None
                except OSError as restore_error:
                    raise RuntimeError(
                        f"Yeni uygulama yerleştirilemedi; önceki kurulum {backup} konumunda kaldı."
                    ) from restore_error
            raise
    finally:
        _remove_owned_path(staging)
    if backup is not None:
        _remove_owned_path(backup)
    for unit_name in ("susmus.service", "susmus-quiet-osd.service"):
        unit_source = _resource_file(f"systemd/{unit_name}")
        if unit_source is not None:
            _atomic_write(DATA_DIR / unit_name, unit_source.read_bytes(), 0o600)
    license_source = _resource_file("LICENSE")
    if license_source is not None:
        if license_source.resolve() != (LIB_DIR / "LICENSE").resolve():
            _atomic_write(LIB_DIR / "LICENSE", license_source.read_bytes(), 0o600)
        _atomic_write(DATA_DIR / "LICENSE", license_source.read_bytes(), 0o600)


def _write_config(desktop: str = "niri") -> None:
    typer = "paste" if desktop == "kde" else "wtype"
    if CONFIG_PATH.exists():
        try:
            current = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Mevcut Susmus ayarları okunamadı; dosya değiştirilmedi.") from exc
        # Remove the former pinned audio input, but keep model and language choices.
        if not isinstance(current, dict):
            return
        changed = current.pop("audio_source", None) is not None
        # Replace only the previous Susmus default; keep any user's language and speech path.
        if Path(str(current.get("editor_model", ""))).name == "gemma-4-E2B-it-Q4_0.gguf":
            current["editor_model"] = str(EDITOR_MODEL)
            changed = True
        # The text insertion method follows the desktop the setup runs in.
        if current.get("typer", "wtype") != typer:
            current["typer"] = typer
            changed = True
        for key in ("push_to_talk", "quiet_osd"):
            value = "kde" if desktop == "kde" else "off"
            if current.get(key, "off") != value:
                current[key] = value
                changed = True
        if not changed:
            return
        config = current
    else:
        config = {
            "speech_model": str(SPEECH_MODEL),
            "editor_model": str(EDITOR_MODEL),
            "language": "tr",
            "typer": typer,
            "push_to_talk": "kde" if desktop == "kde" else "off",
            "quiet_osd": "kde" if desktop == "kde" else "off",
        }
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(CONFIG_DIR, 0o700)
    fd, temporary = tempfile.mkstemp(prefix="config.", suffix=".tmp", dir=CONFIG_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(config, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, CONFIG_PATH)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _atomic_write(target: Path, body: bytes, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), mode)
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _unused_sibling(parent: Path, prefix: str) -> Path:
    """Reserve a unique sibling name, then free it for a subsequent rename/copy."""
    reserved = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    reserved.rmdir()
    return reserved


def _remove_owned_path(path: Path) -> None:
    """Remove owned path without following a symlink at its top level."""
    if path.is_symlink():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def _install_service(desktop: str = "niri") -> None:
    SERVICE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    source = _resource_file("systemd/susmus.service")
    if source is None:
        raise RuntimeError("Susmus systemd servis dosyası bulunamadı.")
    service = source.read_text(encoding="utf-8")
    service_marker = "[Service]\n"
    if service_marker not in service:
        raise RuntimeError("Susmus servisinde [Service] bölümü bulunamadı.")
    environment = "\n".join((
        "Environment=" + _quote_systemd_path("XDG_CONFIG_HOME=" + str(CONFIG_DIR.parent)),
        "Environment=" + _quote_systemd_path("XDG_DATA_HOME=" + str(DATA_DIR.parent)),
    ))
    service = service.replace(service_marker, service_marker + environment + "\n", 1)
    service = service.replace("%h/.local/bin/susmusd", _quote_systemd_path(BIN_DIR / "susmusd"))
    service = service.replace("%h/.local/lib/susmus", _quote_systemd_path(LIB_DIR))
    service = service.replace("%h/.config/susmus", _quote_systemd_path(CONFIG_DIR))
    service = service.replace("%h/.local/share/susmus/models",
                              _quote_systemd_path(DATA_DIR / "models"))
    marker = "# @SUSMUS_WAYLAND_SOCKET_BIND@"
    if marker not in service:
        raise RuntimeError("Susmus servisinde Wayland soket yeri bulunamadı.")
    wayland_path = _wayland_socket_path()
    wayland_bind = "-%t/wayland-0" if wayland_path == "%t/wayland-0" else "-" + _quote_systemd_path(wayland_path)
    service = service.replace(marker, "BindReadOnlyPaths=" + wayland_bind)
    model_marker = "# @SUSMUS_CUSTOM_MODEL_BINDS@"
    if model_marker not in service:
        raise RuntimeError("Susmus servisinde model erişim yeri bulunamadı.")
    service = service.replace(model_marker, _custom_model_bind_lines())
    if desktop == "kde":
        # Short-lived virtual keyboard that presses Shift+Insert after wl-copy.
        service = service.replace("DeviceAllow=char-drm rw\n",
                                  "DeviceAllow=char-drm rw\nDeviceAllow=/dev/uinput rw\n", 1)
    _atomic_write(SERVICE_PATH, service.encode("utf-8"), 0o600)


def _install_quiet_unit(desktop: str) -> None:
    """Oneshot helper that hides/restores Plasma audio OSDs (needs ~/.config access)."""
    if desktop != "kde":
        if QUIET_UNIT_PATH.exists():
            QUIET_UNIT_PATH.unlink()
        return
    source = _resource_file("systemd/susmus-quiet-osd.service")
    if source is None:
        raise RuntimeError("Susmus quiet-osd servis dosyası bulunamadı.")
    unit = source.read_text(encoding="utf-8")
    unit = unit.replace("%h/.local/bin/susmus", _quote_systemd_path(BIN_DIR / "susmus"))
    SERVICE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    _atomic_write(QUIET_UNIT_PATH, unit.encode("utf-8"), 0o600)


def _wayland_socket_path() -> str:
    """Bind only the current compositor socket while the service home is masked."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    display = os.environ.get("WAYLAND_DISPLAY")
    if not runtime or not display:
        return "%t/wayland-0"  # Non-session test/install fallback; setup validates the real session.
    runtime_path = Path(runtime).resolve()
    display_path = Path(display)
    socket_path = display_path if display_path.is_absolute() else runtime_path / display_path
    socket_path = socket_path.resolve()
    if socket_path.parent != runtime_path or any(character.isspace() for character in str(socket_path)):
        raise RuntimeError("Wayland soketi XDG_RUNTIME_DIR içinde olmalı.")
    return str(socket_path)


def _quote_systemd_path(path: str | Path) -> str:
    """Quote filesystem path for systemd unit syntax, escaping specifiers."""
    value = str(path)
    if any(ord(character) < 32 or ord(character) == 127 or character == ":"
           for character in value):
        raise RuntimeError("Yol denetim karakteri veya iki nokta içeremez.")
    escaped = value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def _custom_model_bind_lines() -> str:
    """Expose only configured model files outside the normal model directory."""
    if not CONFIG_PATH.is_file():
        return ""
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Model yolları servis kurulumu için okunamadı.") from exc
    if not isinstance(config, dict):
        return ""
    standard_dir = (DATA_DIR / "models").resolve()
    lines = []
    for key in ("speech_model", "editor_model"):
        value = config.get(key)
        if not isinstance(value, str) or not value:
            continue
        path = Path(value).expanduser().resolve()
        try:
            path.relative_to(standard_dir)
            continue
        except ValueError:
            pass
        quoted = _quote_systemd_path(path)
        if not path.is_file():
            continue
        lines.append("BindReadOnlyPaths=" + quoted)
    return "\n".join(lines)


def _install_launchers() -> None:
    """Write stable launchers that import the installed package."""
    BIN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    package_home = str(LIB_DIR)
    for name in ("susmus", "susmusd"):
        target = BIN_DIR / name
        _atomic_write(target, (
            "#!/usr/bin/python3\n"
            "import sys\n"
            "sys.dont_write_bytecode = True\n"
            f"sys.path.insert(0, {package_home!r})\n"
            "from susmus_app.runtime import main\n"
            "raise SystemExit(main())\n"
        ).encode("utf-8"), 0o700)


def _kglobalaccel(method: str, *args: str) -> str:
    destination, path, interface = KGLOBALACCEL
    return _run(["gdbus", "call", "--session", "--dest", destination, "--object-path", path,
                 "--method", f"{interface}.{method}", *args]).stdout.strip()


def _component_active(path: str) -> str:
    return _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path", path,
                 "--method", "org.kde.kglobalaccel.Component.isActive"]).stdout.strip()


def _action_id(component: str, label: str) -> str:
    return json.dumps([component, "_launch", "Susmus", label], ensure_ascii=False)


def _install_kde_shortcuts() -> list[str]:
    """Register Meta+Space/Meta+Shift+Space as KDE command shortcuts; return skipped keys."""
    APPLICATIONS_DIR.mkdir(parents=True, exist_ok=True)
    skipped = []
    for component, command, label, key, key_label in KDE_SHORTCUTS:
        exec_line = _quote_desktop_arg(str(BIN_DIR / "susmus")) + " " + command
        _atomic_write(APPLICATIONS_DIR / component, (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={label}\n"
            f"Exec={exec_line}\n"
            "NoDisplay=true\n"
            "StartupNotify=false\n"
            "X-KDE-GlobalAccel-CommandShortcut=true\n"
        ).encode("utf-8"), 0o644)
        keys = f"[([{key}, 0, 0, 0],)]"
        available = _kglobalaccel("globalShortcutAvailable", f"([{key}, 0, 0, 0],)", component)
        current = _kglobalaccel("shortcutKeys", _action_id(component, label))
        if "true" not in available and str(key) not in current:
            # Never steal a key that another KDE action owns.
            skipped.append(key_label)
            continue
        action = _action_id(component, label)
        _kglobalaccel("doRegister", action)
        # SetPresent (2) activates the action; setForeignShortcutKeys alone stores the
        # key but leaves the component inactive, so the key press is never delivered.
        # kglobalaccel applies a new component's keys asynchronously; confirm and retry.
        for _attempt in range(10):
            _kglobalaccel("setShortcutKeys", action, keys, "2")
            component_path = "/component/" + re.sub(r"[^A-Za-z0-9_]", "_", component)
            if (str(key) in _kglobalaccel("shortcutKeys", action)
                    and "true" in _component_active(component_path)):
                break
            time.sleep(0.3)
        else:
            raise RuntimeError(f"KDE kısayolu {key_label} kaydedilemedi.")
        # Persist even if kglobalaccel has not flushed its config yet.
        _run(["kwriteconfig6", "--file", "kglobalshortcutsrc", "--group", "services",
              "--group", component, "--key", "_launch", key_label])
    return skipped


def _quote_desktop_arg(value: str) -> str:
    if any(ord(character) < 32 for character in value):
        raise RuntimeError("Yol denetim karakteri içeremez.")
    value = value.replace("%", "%%")  # Desktop Entry field-code escape.
    if not any(character in value for character in ' \t"\'\\><~|&;$*?#()`'):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return '"' + escaped + '"'


def _remove_kde_shortcuts() -> None:
    kde_install = False
    for component, _command, label, _key, _key_label in KDE_SHORTCUTS:
        desktop_file = APPLICATIONS_DIR / component
        if not desktop_file.exists():
            continue
        if shutil.which("gdbus"):
            action = _action_id(component, label)
            _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path",
                  KGLOBALACCEL[1], "--method", f"{KGLOBALACCEL[2]}.setForeignShortcutKeys",
                  action, "@a(ai) []"], check=False)
            _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path",
                  KGLOBALACCEL[1], "--method", f"{KGLOBALACCEL[2]}.unregister",
                  component, "_launch"], check=False)
        if shutil.which("kwriteconfig6"):
            _run(["kwriteconfig6", "--file", "kglobalshortcutsrc", "--group", "services",
                  "--group", component, "--key", "_launch", "--delete"], check=False)
        desktop_file.unlink()
        kde_install = True
    if kde_install and shutil.which("gdbus"):
        # Push-to-talk component registered by the daemon.
        _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path",
              KGLOBALACCEL[1], "--method", f"{KGLOBALACCEL[2]}.unregister",
              "susmus", "push-to-talk"], check=False)


def setup() -> None:
    """Install dependencies (when needed), fixed models, and user service."""
    try:
        desktop = _check_platform()
        _install_packages(_missing_packages(desktop), desktop)
        for label, path, url, digest, size in MODELS:
            _download(label, path, url, digest, size)
        os.chmod(DATA_DIR, 0o700)
        _install_program()
        _write_config(desktop)
        _install_service(desktop)
        _install_quiet_unit(desktop)
        _install_launchers()
        _run(["systemctl", "--user", "import-environment", "WAYLAND_DISPLAY"])
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "susmus.service"])
        _run(["systemctl", "--user", "restart", "susmus.service"])
        _run(["systemctl", "--user", "is-active", "--quiet", "susmus.service"])
        skipped = _install_kde_shortcuts() if desktop == "kde" else []
    except (OSError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(
            f"Kurulum tamamlanamadı: {exc} Aynı komutu yeniden çalıştırın; indirilen modeller korunur."
        ) from exc
    if desktop == "kde":
        _say("Susmus hazır. Meta+Space kaydı başlatır/bitirir, Meta+Shift+Space iptal eder.")
        _say("Bas-konuş: Menü tuşunu basılı tutun, 'Konuşabilirsiniz' görünce konuşun, bırakınca yazılır.")
        _say("Metin pano üzerinden Shift+Insert ile yapıştırılır; son metin panoda kalır.")
        _say("Kısayolları değiştirmek için: Sistem Ayarları > Klavye > Kısayollar > 'Susmus'.")
        _say(f"Diğer ayarlar: {CONFIG_PATH} (değiştirdikten sonra: systemctl --user restart susmus.service)")
        if skipped:
            _say("Dolu olduğu için atanmayan kısayollar: " + ", ".join(skipped)
                 + ". Sistem Ayarları > Kısayollar'dan 'Susmus' için seçin.")
        return
    _say("Susmus hazır. Niri ayarınıza şu kısayolu ekleyin:")
    _say("binds {")
    _say('    Mod+Space { spawn "' + str(BIN_DIR / "susmus") + '" "toggle"; }')
    _say('    Mod+Shift+Space { spawn "' + str(BIN_DIR / "susmus") + '" "abort"; }')
    _say("}")


def uninstall() -> None:
    """Remove only susmus files and the susmus user service."""
    try:
        _reject_root()
        if SERVICE_PATH.exists():
            _run(["systemctl", "--user", "stop", "susmus.service"])
        _run(["systemctl", "--user", "disable", "--now", "susmus.service"], check=False)
        if SERVICE_PATH.exists():
            SERVICE_PATH.unlink()
        _run(["systemctl", "--user", "daemon-reload"], check=False)
        _remove_kde_shortcuts()
        if shutil.which("gdbus"):
            unregister_kde_actions()
            if CONFIG_PATH.is_file():
                try:
                    cfg_data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                    raw_shortcuts = cfg_data.get("shortcuts") if isinstance(cfg_data, dict) else None
                    unregister_all_kde_shortcuts(normalize_shortcuts(raw_shortcuts))
                except Exception:
                    unregister_all_kde_shortcuts(default_shortcuts())
        appimage_path = DATA_DIR / "Susmus.AppImage"
        version_path = DATA_DIR / "version.json"
        app_desktop = APPLICATIONS_DIR / "susmus.desktop"
        icon_path = DATA_DIR.parent / "icons/hicolor/scalable/apps/susmus.svg"
        for extra_file in (appimage_path, version_path, app_desktop, icon_path):
            if extra_file.is_symlink() or extra_file.is_file():
                extra_file.unlink()
        if QUIET_UNIT_PATH.exists():
            # ExecStop restores the user's original OSD settings.
            _run(["systemctl", "--user", "stop", "susmus-quiet-osd.service"], check=False)
            QUIET_UNIT_PATH.unlink()
            _run(["systemctl", "--user", "daemon-reload"], check=False)
        for path in (BIN_DIR / "susmus", BIN_DIR / "susmusd"):
            if path.exists() or path.is_symlink():
                path.unlink()
        _remove_owned_path(DATA_DIR)
        _remove_owned_path(LIB_DIR)
        if CONFIG_DIR.is_symlink():
            CONFIG_DIR.unlink()
        else:
            if CONFIG_PATH.is_symlink() or CONFIG_PATH.is_file():
                CONFIG_PATH.unlink()
            if CONFIG_DIR.is_dir():
                try:
                    CONFIG_DIR.rmdir()
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Kaldırma tamamlanamadı: {exc}") from exc
    _say("Susmus dosyaları ve kullanıcı servisi kaldırıldı. Ortak Arch paketleri bırakıldı.")


def compare_versions(a: str, b: str) -> int:
    """Compare dotted semantic versions; returns 1 if a>b, -1 if a<b, 0 if equal."""
    def parts(ver: str) -> tuple[int, ...]:
        nums: list[int] = []
        for token in str(ver).strip().lstrip("v").split("."):
            digits = "".join(ch for ch in token if ch.isdigit())
            nums.append(int(digits) if digits else 0)
        return tuple(nums) or (0,)

    pa, pb = parts(a), parts(b)
    length = max(len(pa), len(pb))
    pa += (0,) * (length - len(pa))
    pb += (0,) * (length - len(pb))
    return (pa > pb) - (pa < pb)


def _installed_version() -> str | None:
    version_path = DATA_DIR / "version.json"
    if version_path.is_file():
        try:
            data = json.loads(version_path.read_text(encoding="utf-8"))
            ver = data.get("version") if isinstance(data, dict) else None
            if isinstance(ver, str) and ver.strip():
                return ver.strip()
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    if (LIB_DIR / "susmus_app").exists() or (BIN_DIR / "susmus").exists():
        return "0.1.0"
    return None


def _write_version_file(*, appimage: bool) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = json.dumps({"version": __version__, "appimage": appimage}, indent=2) + "\n"
    _atomic_write(DATA_DIR / "version.json", payload.encode("utf-8"), 0o600)


def _find_svg_icon() -> bytes | None:
    candidates = [
        REPO_ROOT / "gui/assets/susmus.svg",
        REPO_ROOT / "susmus.svg",
        PACKAGE_ROOT / "susmus.svg",
    ]
    appdir = os.environ.get("APPDIR")
    if appdir:
        candidates.insert(0, Path(appdir) / "susmus.svg")
    for path in candidates:
        if path.is_file():
            return path.read_bytes()
    return None


def integrate_appimage(source_appimage: Path) -> Path:
    """Copy AppImage to user data dir, install desktop entry and icon."""
    source = source_appimage.expanduser().resolve()
    if not source.is_file():
        raise RuntimeError(f"AppImage dosyası bulunamadı: {source}")
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = DATA_DIR / "Susmus.AppImage"
    if source != target.resolve():
        fd, temporary = tempfile.mkstemp(prefix="Susmus.AppImage.", dir=DATA_DIR)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as inp:
                os.fchmod(output.fileno(), 0o755)
                shutil.copyfileobj(inp, output, 1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    icon_bytes = _find_svg_icon()
    if icon_bytes is not None:
        icon_dir = DATA_DIR.parent / "icons/hicolor/scalable/apps"
        icon_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
        _atomic_write(icon_dir / "susmus.svg", icon_bytes, 0o644)
    APPLICATIONS_DIR.mkdir(parents=True, exist_ok=True)
    exec_cmd = _quote_desktop_arg(str(target))
    desktop_body = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Susmus\n"
        "Comment=Yerel sesle yazma aracı\n"
        f"Exec={exec_cmd}\n"
        "Icon=susmus\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Utility;\n"
    )
    _atomic_write(APPLICATIONS_DIR / "susmus.desktop", desktop_body.encode("utf-8"), 0o644)
    _write_version_file(appimage=True)
    return target


def inspect_system() -> dict[str, Any]:
    """Return full system, GPU, version, model, and shortcut state for the Qt GUI."""
    try:
        desktop = _detect_desktop()
    except RuntimeError:
        desktop = "unknown"

    installed_ver = _installed_version()
    is_installed = (
        (BIN_DIR / "susmus").exists()
        or SERVICE_PATH.exists()
        or (DATA_DIR / "Susmus.AppImage").exists()
    )
    update_available = (
        installed_ver is not None and compare_versions(__version__, installed_ver) > 0
    )
    missing_pkgs = _missing_packages(desktop) if desktop in {"niri", "kde"} else []

    from susmus_app.runtime import (
        EDITOR_SYSTEM_PROMPT,
        RuntimeErrorMessage,
        _default_config,
        _read_config,
        _request,
    )

    try:
        cfg = _read_config()
    except RuntimeErrorMessage:
        cfg = _default_config()
        cfg["shortcuts"] = default_shortcuts()

    service_active = False
    if shutil.which("systemctl"):
        try:
            res = subprocess.run(
                ["systemctl", "--user", "is-active", "--quiet", "susmus.service"],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
            )
            service_active = res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            service_active = False

    daemon_status = "offline"
    try:
        daemon_status = _request("status")
    except RuntimeErrorMessage:
        daemon_status = "offline"

    speech_path = Path(str(cfg["speech_model"])).expanduser()
    editor_path = Path(str(cfg["editor_model"])).expanduser()

    return {
        "running_version": __version__,
        "installed_version": installed_ver,
        "is_installed": is_installed,
        "update_available": update_available,
        "running_from_appimage": bool(os.environ.get("APPIMAGE")),
        "appimage_path": os.environ.get("APPIMAGE"),
        "desktop": desktop,
        "gpu": detect_gpu(),
        "missing_packages": missing_pkgs,
        "models": {
            "speech": {
                "path": str(speech_path),
                "exists": speech_path.is_file(),
                "expected_bytes": MODELS[0][4],
            },
            "editor": {
                "path": str(editor_path),
                "exists": editor_path.is_file(),
                "expected_bytes": MODELS[1][4],
            },
        },
        "config": cfg,
        "default_editor_prompt": EDITOR_SYSTEM_PROMPT,
        "service_active": service_active,
        "daemon_status": daemon_status,
    }


def _write_gui_config_dict(payload: dict[str, Any], desktop: str) -> dict[str, Any]:
    from susmus_app.runtime import _default_config

    base = _default_config()
    if CONFIG_PATH.is_file():
        try:
            existing = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                base.update(existing)
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass

    typer = "paste" if desktop == "kde" else base.get("typer", "wtype")
    if "language" in payload and isinstance(payload["language"], str) and payload["language"].strip():
        base["language"] = payload["language"].strip()
    if "quiet_osd" in payload and payload["quiet_osd"] in ("kde", "off"):
        base["quiet_osd"] = payload["quiet_osd"]
    elif desktop == "kde" and "quiet_osd" not in base:
        base["quiet_osd"] = "kde"
    if "speech_model" in payload and isinstance(payload["speech_model"], str) and payload["speech_model"].strip():
        base["speech_model"] = payload["speech_model"].strip()
    if "editor_model" in payload and isinstance(payload["editor_model"], str) and payload["editor_model"].strip():
        base["editor_model"] = payload["editor_model"].strip()
    if "editor_prompt" in payload and isinstance(payload["editor_prompt"], str):
        prompt_text = payload["editor_prompt"].strip()
        if len(prompt_text) > 4000:
            raise RuntimeError("Düzenleyici prompt 4000 karakterden uzun olamaz.")
        if prompt_text:
            base["editor_prompt"] = prompt_text

    shortcuts = normalize_shortcuts(
        payload.get("shortcuts", base.get("shortcuts")),
        legacy_ptt=str(base.get("push_to_talk", "kde")),
    )
    ptt_enabled = any(s["enabled"] and s["mode"] == "hold" for s in shortcuts)
    base["typer"] = typer
    base["push_to_talk"] = "kde" if (desktop == "kde" and ptt_enabled) else "off"
    base["shortcuts"] = shortcuts

    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(CONFIG_DIR, 0o700)
    _atomic_write(CONFIG_PATH, (json.dumps(base, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), 0o600)
    return base


def apply_gui_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and save GUI config, sync KDE shortcuts, and restart service if active."""
    try:
        desktop = _detect_desktop()
    except RuntimeError:
        desktop = "kde" if payload.get("typer") == "paste" else "niri"

    saved = _write_gui_config_dict(payload, desktop)
    skipped: list[str] = []
    if desktop == "kde":
        skipped = register_kde_actions()

    if shutil.which("systemctl"):
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "susmus.service"],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
        ).returncode == 0
        if active:
            _run(["systemctl", "--user", "restart", "susmus.service"])

    return {"ok": True, "skipped_shortcuts": skipped, "config": saved}


def _cleanup_legacy_kde_desktop_shortcuts() -> None:
    for component, _cmd, label, _key, _key_label in KDE_SHORTCUTS:
        desktop_file = APPLICATIONS_DIR / component
        if desktop_file.exists():
            if shutil.which("gdbus"):
                action = _action_id(component, label)
                _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path",
                      KGLOBALACCEL[1], "--method", f"{KGLOBALACCEL[2]}.setForeignShortcutKeys",
                      action, "@a(ai) []"], check=False)
                _run(["gdbus", "call", "--session", "--dest", KGLOBALACCEL[0], "--object-path",
                      KGLOBALACCEL[1], "--method", f"{KGLOBALACCEL[2]}.unregister",
                      component, "_launch"], check=False)
            desktop_file.unlink()


def install_or_update(
    payload: dict[str, Any],
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Install or update Susmus from the GUI / AppImage with structured progress."""
    def emit(step: str, percent: int, message: str) -> None:
        if progress_cb is not None:
            progress_cb({"type": "progress", "step": step, "percent": percent, "message": message})

    emit("preflight", 5, "Sistem ve masaüstü kontrol ediliyor…")
    desktop = _check_platform()
    missing = _missing_packages(desktop)
    if missing:
        raise RuntimeError(
            "Eksik sistem paketleri var: " + ", ".join(missing)
            + ". Kurmak için terminalde çalıştırın: sudo pacman -S --needed " + " ".join(missing)
        )

    def make_dl_progress(label: str, start_pct: int, end_pct: int) -> Callable[[int, int | None], None]:
        def cb(downloaded: int, total: int | None) -> None:
            dl_mb = downloaded / 1_000_000
            if total and total > 0:
                ratio = min(1.0, downloaded / total)
                overall = start_pct + int(ratio * (end_pct - start_pct))
                tot_mb = total / 1_000_000
                emit("models", overall, f"{label} indiriliyor: {dl_mb:.0f} / {tot_mb:.0f} MB (%{int(ratio * 100)})")
            else:
                emit("models", start_pct, f"{label} indiriliyor: {dl_mb:.0f} MB")
        return cb

    speech_target = Path(str(payload.get("speech_model") or SPEECH_MODEL)).expanduser()
    editor_target = Path(str(payload.get("editor_model") or EDITOR_MODEL)).expanduser()
    if speech_target == SPEECH_MODEL:
        emit("models", 10, "Konuşma modeli kontrol ediliyor…")
        _download(MODELS[0][0], MODELS[0][1], MODELS[0][2], MODELS[0][3], MODELS[0][4],
                  on_progress=make_dl_progress(MODELS[0][0], 10, 40))
    if editor_target == EDITOR_MODEL:
        emit("models", 40, "Düzenleme modeli kontrol ediliyor…")
        _download(MODELS[1][0], MODELS[1][1], MODELS[1][2], MODELS[1][3], MODELS[1][4],
                  on_progress=make_dl_progress(MODELS[1][0], 40, 75))

    os.chmod(DATA_DIR, 0o700)
    emit("install", 78, "Uygulama dosyaları ve ayarlar kuruluyor…")
    _install_program()
    saved = _write_gui_config_dict(payload, desktop)
    _install_service(desktop)
    _install_quiet_unit(desktop)
    _install_launchers()

    appimage_integrated = False
    raw_appimage = payload.get("appimage_path") or os.environ.get("APPIMAGE")
    if payload.get("integrate_appimage", True) and isinstance(raw_appimage, str) and raw_appimage.strip():
        emit("appimage", 78, "AppImage sisteme entegre ediliyor…")
        integrate_appimage(Path(raw_appimage))
        appimage_integrated = True
    else:
        _write_version_file(appimage=False)

    emit("service", 88, "Kullanıcı servisi başlatılıyor…")
    _run(["systemctl", "--user", "import-environment", "WAYLAND_DISPLAY"])
    _run(["systemctl", "--user", "daemon-reload"])
    _run(["systemctl", "--user", "enable", "susmus.service"])
    _run(["systemctl", "--user", "restart", "susmus.service"])
    _run(["systemctl", "--user", "is-active", "--quiet", "susmus.service"])

    skipped: list[str] = []
    if desktop == "kde":
        emit("shortcuts", 95, "KDE kısayolları senkronize ediliyor…")
        _cleanup_legacy_kde_desktop_shortcuts()
        skipped = register_kde_actions()

    emit("done", 100, "Kurulum tamamlandı.")
    return {
        "ok": True,
        "version": __version__,
        "appimage_integrated": appimage_integrated,
        "skipped_shortcuts": skipped,
    }
