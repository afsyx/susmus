"""Insert text on compositors without the virtual-keyboard protocol (KDE Plasma/KWin).

The text is placed on the Wayland clipboard and primary selection with
``wl-copy``; a short-lived uinput keyboard then presses Shift+Insert. Uinput
access comes from the desktop seat ACL (systemd-logind uaccess), so no root
helper or extra package is needed. Key codes are layout-independent here:
only modifier and Insert keys are sent, never text characters.
"""

from __future__ import annotations

import fcntl
import os
import struct
import subprocess
import time

UINPUT_PATH = "/dev/uinput"
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
EV_SYN = 0x00
EV_KEY = 0x01
SYN_REPORT = 0
BUS_VIRTUAL = 0x06
KEY_LEFTSHIFT = 42
KEY_INSERT = 110
# libinput/KWin need a moment to adopt a newly created device.
DEVICE_SETTLE_SECONDS = 0.35
EVENT = struct.Struct("llHHi")


class PasteError(Exception):
    pass


def copy_to_selections(text: str, env: dict[str, str], timeout: float = 5.0) -> None:
    """Own both clipboard and primary so GUI apps and Konsole paste the same text."""
    for extra in ([], ["--primary"]):
        try:
            # wl-copy forks a server that keeps the selection; it must not be killed.
            process = subprocess.Popen(
                ["wl-copy", *extra, "--type", "text/plain;charset=utf-8"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=env,
            )
        except OSError:
            raise PasteError("wl-copy is unavailable") from None
        try:
            process.communicate(text.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise PasteError("wl-copy timed out") from None
        if process.returncode != 0:
            raise PasteError("wl-copy failed")


def _emit(fd: int, kind: int, code: int, value: int) -> None:
    os.write(fd, EVENT.pack(0, 0, kind, code, value))


def press_paste_shortcut() -> None:
    try:
        fd = os.open(UINPUT_PATH, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise PasteError("uinput is not accessible") from None
    created = False
    try:
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
        for key in (KEY_LEFTSHIFT, KEY_INSERT):
            fcntl.ioctl(fd, UI_SET_KEYBIT, key)
        name = b"susmus virtual paste keyboard"
        setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0x1209, 0x5355, 1, name, 0)
        fcntl.ioctl(fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(fd, UI_DEV_CREATE)
        created = True
        time.sleep(DEVICE_SETTLE_SECONDS)
        for code, value in ((KEY_LEFTSHIFT, 1), (KEY_INSERT, 1), (KEY_INSERT, 0), (KEY_LEFTSHIFT, 0)):
            _emit(fd, EV_KEY, code, value)
            _emit(fd, EV_SYN, SYN_REPORT, 0)
            time.sleep(0.02)
        # Let the compositor consume the release events before the device vanishes.
        time.sleep(0.15)
    except OSError:
        raise PasteError("virtual paste key failed") from None
    finally:
        if created:
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            except OSError:
                pass
        os.close(fd)


def paste_text(text: str, env: dict[str, str]) -> None:
    copy_to_selections(text, env)
    press_paste_shortcut()
