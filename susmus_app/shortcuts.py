"""Unified shortcut schema, Qt key parsing, and KDE GlobalAccel sync."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Callable


SHORTCUT_MODES = {"toggle", "hold", "abort"}
KGLOBALACCEL_DEST = "org.kde.kglobalaccel"
KGLOBALACCEL_PATH = "/kglobalaccel"
KGLOBALACCEL_IFACE = "org.kde.KGlobalAccel"
SHORTCUT_COMPONENT = "susmus"

_MOD_META = 0x10000000
_MOD_CTRL = 0x04000000
_MOD_ALT = 0x08000000
_MOD_SHIFT = 0x02000000
_MOD_MASK = _MOD_META | _MOD_CTRL | _MOD_ALT | _MOD_SHIFT

_MODIFIER_MAP = {
    "meta": _MOD_META,
    "super": _MOD_META,
    "win": _MOD_META,
    "ctrl": _MOD_CTRL,
    "control": _MOD_CTRL,
    "alt": _MOD_ALT,
    "shift": _MOD_SHIFT,
}

_SPECIAL_KEYS: dict[str, int] = {
    "space": 0x20,
    "menu": 0x01000055,
    "escape": 0x01000000,
    "esc": 0x01000000,
    "tab": 0x01000001,
    "return": 0x01000004,
    "enter": 0x01000004,
    "insert": 0x01000006,
    "delete": 0x01000007,
    "del": 0x01000007,
    "pause": 0x01000008,
    "home": 0x01000010,
    "end": 0x01000011,
    "pageup": 0x01000016,
    "pagedown": 0x01000017,
    "capslock": 0x01000024,
}
for _i in range(1, 25):
    _SPECIAL_KEYS[f"f{_i}"] = 0x01000030 + (_i - 1)

_CANONICAL_SPECIAL: dict[int, str] = {
    0x20: "Space",
    0x01000055: "Menu",
    0x01000000: "Escape",
    0x01000001: "Tab",
    0x01000004: "Return",
    0x01000006: "Insert",
    0x01000007: "Delete",
    0x01000008: "Pause",
    0x01000010: "Home",
    0x01000011: "End",
    0x01000016: "PageUp",
    0x01000017: "PageDown",
    0x01000024: "CapsLock",
}
for _i in range(1, 25):
    _CANONICAL_SPECIAL[0x01000030 + (_i - 1)] = f"F{_i}"

_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")


def parse_shortcut_to_qt(key_str: str) -> int:
    """Convert a human-readable shortcut like 'Meta+Space' or 'Menu' into a Qt key int."""
    if not isinstance(key_str, str) or not key_str.strip():
        raise ValueError("Kısayol tuşu boş olamaz.")
    parts = [part.strip() for part in key_str.split("+") if part.strip()]
    if not parts:
        raise ValueError("Kısayol tuşu geçersiz.")

    mods = 0
    base_key: int | None = None
    for idx, part in enumerate(parts):
        low = part.lower()
        if low in _MODIFIER_MAP:
            if idx == len(parts) - 1:
                raise ValueError(f"Tek başına niteleyici tuş kullanılamaz: {key_str}")
            mods |= _MODIFIER_MAP[low]
            continue
        if base_key is not None or idx != len(parts) - 1:
            raise ValueError(f"Geçersiz kısayol biçimi: {key_str}")
        if low in _SPECIAL_KEYS:
            base_key = _SPECIAL_KEYS[low]
        elif len(part) == 1 and part.isascii() and part.isalnum():
            base_key = ord(part.upper())
        else:
            raise ValueError(f"Desteklenmeyen tuş: {part}")

    if base_key is None:
        raise ValueError(f"Ana tuş bulunamadı: {key_str}")
    return mods | base_key


def format_qt_key(qt_key: int) -> str:
    """Format a Qt key integer back to canonical string representation."""
    if not isinstance(qt_key, int) or qt_key <= 0:
        raise ValueError("Geçersiz Qt tuş kodu.")
    mods = qt_key & _MOD_MASK
    base = qt_key & ~_MOD_MASK
    tokens: list[str] = []
    if mods & _MOD_META:
        tokens.append("Meta")
    if mods & _MOD_CTRL:
        tokens.append("Ctrl")
    if mods & _MOD_ALT:
        tokens.append("Alt")
    if mods & _MOD_SHIFT:
        tokens.append("Shift")

    if base in _CANONICAL_SPECIAL:
        tokens.append(_CANONICAL_SPECIAL[base])
    elif 0x30 <= base <= 0x39 or 0x41 <= base <= 0x5A:
        tokens.append(chr(base))
    else:
        raise ValueError(f"Desteklenmeyen Qt tuş kodu: {hex(qt_key)}")
    return "+".join(tokens)


def default_shortcuts() -> list[dict[str, Any]]:
    return [
        {
            "id": "default-toggle",
            "label": "Kaydı başlat / bitir",
            "mode": "toggle",
            "key": "Meta+Space",
            "qt_key": parse_shortcut_to_qt("Meta+Space"),
            "enabled": True,
            "builtin": True,
        },
        {
            "id": "default-abort",
            "label": "Kaydı iptal et",
            "mode": "abort",
            "key": "Meta+Shift+Space",
            "qt_key": parse_shortcut_to_qt("Meta+Shift+Space"),
            "enabled": True,
            "builtin": True,
        },
    ]


def normalize_shortcuts(raw: Any, *, legacy_ptt: str = "off") -> list[dict[str, Any]]:
    """Validate and normalize shortcut entries, preserving the 2 built-in slots."""
    del legacy_ptt  # Kept for signature compatibility; push-to-talk is user-added only.
    defaults = {entry["id"]: dict(entry) for entry in default_shortcuts()}
    if raw is None:
        return list(defaults.values())

    if not isinstance(raw, list):
        raise ValueError("Kısayollar listesi geçersiz.")

    seen_ids: set[str] = set()
    active_keys: set[int] = set()
    normalized: list[dict[str, Any]] = []

    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Kısayol öğesi nesne olmalıdır.")
        entry_id = item.get("id")
        if not isinstance(entry_id, str) or not _ID_RE.fullmatch(entry_id):
            raise ValueError("Kısayol kimliği geçersiz.")
        if entry_id in seen_ids:
            raise ValueError(f"Yinelenen kısayol kimliği: {entry_id}")
        seen_ids.add(entry_id)

        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Kısayol etiketi boş olamaz.")

        mode = item.get("mode")
        if mode not in SHORTCUT_MODES:
            raise ValueError(f"Geçersiz kısayol modu: {mode}")

        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("Kısayol etkin bilgisi bool olmalıdır.")

        builtin = bool(item.get("builtin", entry_id in defaults))
        if entry_id in defaults:
            builtin = True

        raw_qt = item.get("qt_key")
        raw_key = item.get("key")
        if isinstance(raw_qt, int) and raw_qt > 0 and isinstance(raw_key, str) and raw_key.strip():
            # Accept any QKeySequence::PortableText + toCombined() produced by KDE's KKeySequenceRecorder.
            qt_key = raw_qt
            key_str = raw_key.strip()
        elif isinstance(raw_qt, int) and raw_qt > 0:
            qt_key = raw_qt
            key_str = format_qt_key(qt_key)
        elif isinstance(raw_key, str) and raw_key.strip():
            qt_key = parse_shortcut_to_qt(raw_key)
            key_str = format_qt_key(qt_key)
        else:
            raise ValueError("Kısayol tuşu belirtilmelidir.")

        if enabled:
            if qt_key in active_keys:
                raise ValueError("Aynı tuş birden fazla etkin kısayolda kullanılamaz.")
            active_keys.add(qt_key)

        normalized.append({
            "id": entry_id,
            "label": label.strip(),
            "mode": mode,
            "key": key_str,
            "qt_key": qt_key,
            "enabled": enabled,
            "builtin": builtin,
        })

    # Ensure built-in defaults stay present even if disabled via checkbox.
    for builtin_id, builtin_entry in defaults.items():
        if builtin_id not in seen_ids:
            entry = dict(builtin_entry)
            if entry["qt_key"] in active_keys:
                entry["enabled"] = False
            elif entry["enabled"]:
                active_keys.add(entry["qt_key"])
            normalized.append(entry)

    return normalized


KDE_ACTIONS: tuple[tuple[str, str, int | None, str | None], ...] = (
    ("toggle", "Kaydı başlat / bitir", 0x10000020, "Meta+Space"),
    ("abort", "Kaydı iptal et", 0x12000020, "Meta+Shift+Space"),
    ("push-to-talk", "Bas-konuş (basılı tut)", None, None),
)


def _kde_action_id(action_id: str, label: str) -> str:
    return json.dumps([SHORTCUT_COMPONENT, action_id, "Susmus", label], ensure_ascii=False)


def register_kde_actions(
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[str]:
    """Register Susmus actions in KDE GlobalAccel with native default/autoload flags."""
    run_fn = runner or subprocess.run
    if runner is None and not shutil.which("gdbus"):
        return []

    def call_dbus(method: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [
            "gdbus", "call", "--session",
            "--dest", KGLOBALACCEL_DEST,
            "--object-path", KGLOBALACCEL_PATH,
            "--method", f"{KGLOBALACCEL_IFACE}.{method}",
            *args,
        ]
        return run_fn(cmd, check=check, text=True, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, env=env, timeout=5)

    skipped: list[str] = []
    for action_id, label, default_qt_key, key_label in KDE_ACTIONS:
        action = _kde_action_id(action_id, label)
        call_dbus("doRegister", action, check=False)

        if default_qt_key is not None and key_label is not None:
            keys_arg = f"[([{default_qt_key}, 0, 0, 0],)]"
            # Register the default shortcut (SetPresent=2 | IsDefault=8 = 10)
            call_dbus("setShortcutKeys", action, keys_arg, "10", check=False)
            avail = call_dbus("globalShortcutAvailable", f"([{default_qt_key}, 0, 0, 0],)", action_id, check=False).stdout
            current = call_dbus("shortcutKeys", action, check=False).stdout
            if "true" not in avail and str(default_qt_key) not in current:
                skipped.append(key_label)
                call_dbus("setShortcutKeys", action, "@a(ai) []", "2", check=False)
            else:
                # SetPresent (2) without NoAutoloading preserves user's KDE System Settings edits.
                call_dbus("setShortcutKeys", action, keys_arg, "2", check=False)
        else:
            # No default shortcut (push-to-talk); user can add one in KDE System Settings.
            call_dbus("setShortcutKeys", action, "@a(ai) []", "10", check=False)
            call_dbus("setShortcutKeys", action, "@a(ai) []", "2", check=False)

    return skipped


def unregister_kde_actions(
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> None:
    """Remove all built-in Susmus actions from KDE GlobalAccel."""
    run_fn = runner or subprocess.run
    if runner is None and not shutil.which("gdbus"):
        return
    for action_id, label, _qt_key, _key_label in KDE_ACTIONS:
        action = _kde_action_id(action_id, label)
        run_fn(
            ["gdbus", "call", "--session", "--dest", KGLOBALACCEL_DEST,
             "--object-path", KGLOBALACCEL_PATH,
             "--method", f"{KGLOBALACCEL_IFACE}.setShortcutKeys", action, "@a(ai) []", "2"],
            check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=5,
        )
        run_fn(
            ["gdbus", "call", "--session", "--dest", KGLOBALACCEL_DEST,
             "--object-path", KGLOBALACCEL_PATH,
             "--method", f"{KGLOBALACCEL_IFACE}.unregister", SHORTCUT_COMPONENT, action_id],
            check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=5,
        )


def _action_id(entry: dict[str, Any]) -> str:
    return json.dumps([SHORTCUT_COMPONENT, entry["id"], "Susmus", entry["label"]], ensure_ascii=False)


def sync_kde_shortcuts(
    shortcuts: list[dict[str, Any]],
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[str]:
    """Register enabled shortcuts and unregister disabled ones in KDE GlobalAccel."""
    run_fn = runner or subprocess.run
    if runner is None and not shutil.which("gdbus"):
        return []

    def call_dbus(method: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [
            "gdbus", "call", "--session",
            "--dest", KGLOBALACCEL_DEST,
            "--object-path", KGLOBALACCEL_PATH,
            "--method", f"{KGLOBALACCEL_IFACE}.{method}",
            *args,
        ]
        return run_fn(cmd, check=check, text=True, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, env=env, timeout=5)

    skipped: list[str] = []
    for entry in shortcuts:
        action = _action_id(entry)
        if not entry.get("enabled", True):
            call_dbus("setShortcutKeys", action, "@a(ai) []", "2", check=False)
            call_dbus("unregister", SHORTCUT_COMPONENT, entry["id"], check=False)
            continue

        qt_key = int(entry["qt_key"])
        keys_arg = f"[([{qt_key}, 0, 0, 0],)]"
        avail = call_dbus("globalShortcutAvailable", f"([{qt_key}, 0, 0, 0],)", entry["id"], check=False).stdout
        current = call_dbus("shortcutKeys", action, check=False).stdout
        if "true" not in avail and str(qt_key) not in current:
            skipped.append(entry["key"])
            continue

        call_dbus("doRegister", action, check=False)
        call_dbus("setShortcutKeys", action, keys_arg, "2", check=False)

    return skipped


def unregister_all_kde_shortcuts(
    shortcuts: list[dict[str, Any]],
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> None:
    """Remove all Susmus actions from KDE GlobalAccel."""
    run_fn = runner or subprocess.run
    if runner is None and not shutil.which("gdbus"):
        return
    for entry in shortcuts:
        action = _action_id(entry)
        run_fn(
            ["gdbus", "call", "--session", "--dest", KGLOBALACCEL_DEST,
             "--object-path", KGLOBALACCEL_PATH,
             "--method", f"{KGLOBALACCEL_IFACE}.setShortcutKeys", action, "@a(ai) []", "2"],
            check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=5,
        )
        run_fn(
            ["gdbus", "call", "--session", "--dest", KGLOBALACCEL_DEST,
             "--object-path", KGLOBALACCEL_PATH,
             "--method", f"{KGLOBALACCEL_IFACE}.unregister", SHORTCUT_COMPONENT, entry["id"]],
            check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=5,
        )
