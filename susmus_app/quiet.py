"""Hide KDE Plasma's audio OSDs while Susmus records, then restore them.

A Bluetooth headset switches A2DP -> HFP -> A2DP around every dictation, and
Plasma's audio module shows a device-change and volume OSD each time. These
commands run from a small unsandboxed oneshot unit (``susmus-quiet-osd.service``)
because the sandboxed daemon cannot see ``~/.config``. The user's original
values are saved in the runtime directory and written back exactly; a key that
was absent before is deleted again, so no lasting setting is left behind.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

KEYS = ("DefaultOutputDeviceOsd", "VolumeOsd")
ABSENT = "__susmus_absent__"


def _state_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise RuntimeError("XDG_RUNTIME_DIR bulunamadı")
    return Path(runtime) / "susmus-osd-restore.json"


def _config(*args: str) -> str:
    return subprocess.run(
        [*args], check=True, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=5,
    ).stdout.strip()


def _write(key: str, value: str | None) -> None:
    command = ["kwriteconfig6", "--notify", "--file", "plasmaparc", "--group", "General", "--key", key]
    _config(*command, "--delete") if value is None else _config(*command, value)


def osd_quiet() -> int:
    state = _state_path()
    if state.exists():
        return 0  # Already quiet; keep the first saved originals.
    original = {key: _config("kreadconfig6", "--file", "plasmaparc", "--group", "General",
                             "--key", key, "--default", ABSENT) for key in KEYS}
    fd = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(original, output)
    for key in KEYS:
        _write(key, "false")
    return 0


def osd_restore() -> int:
    state = _state_path()
    try:
        original = json.loads(state.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):
        original = {}
    for key in KEYS:
        value = original.get(key, ABSENT) if isinstance(original, dict) else ABSENT
        _write(key, None if value == ABSENT or not isinstance(value, str) else value)
    state.unlink()
    return 0
