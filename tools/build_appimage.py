#!/usr/bin/env python3
"""Build Susmus Qt6 GUI, AppDir, and (when appimagetool is available) AppImage."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from susmus_app import __version__  # noqa: E402


APPDIR = ROOT / "dist/Susmus.AppDir"
GUI_BUILD = ROOT / "build/gui"
APPIMAGETOOL_URL = "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
CACHED_APPIMAGETOOL = ROOT / "build/tools/appimagetool-x86_64.AppImage"

APPRUN = """#!/bin/sh
set -eu
HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export APPDIR="${APPDIR:-$HERE}"
export PYTHONPATH="$HERE/usr/lib/susmus${PYTHONPATH:+:$PYTHONPATH}"

PROG_NAME="$(basename -- "$0")"
if [ "$PROG_NAME" = "susmusd" ]; then
    exec python3 -B -m susmus_app.runtime "$@"
fi

if [ "$#" -gt 0 ]; then
    case "$1" in
        setup|toggle|abort|status|uninstall|osd-quiet|osd-restore|inspect-json|apply-config|install-json|--help|-h)
            exec python3 -B -m susmus_app.runtime "$@"
            ;;
    esac
fi

exec "$HERE/usr/bin/susmus-gui" "$@"
"""

DESKTOP_FILE = """[Desktop Entry]
Type=Application
Name=Susmus
Comment=Yerel sesle yazma aracı
Exec=AppRun
Icon=susmus
Terminal=false
Categories=AudioVideo;Utility;
"""


def build_gui() -> Path:
    subprocess.run(
        ["cmake", "-S", str(ROOT / "gui"), "-B", str(GUI_BUILD), "-DCMAKE_BUILD_TYPE=Release"],
        check=True,
    )
    subprocess.run(
        ["cmake", "--build", str(GUI_BUILD), "-j"],
        check=True,
    )
    binary = GUI_BUILD / "susmus-gui"
    if not binary.is_file():
        raise RuntimeError(f"Derlenen GUI bulunamadı: {binary}")
    return binary


def populate_appdir(gui_binary: Path) -> Path:
    if APPDIR.exists():
        shutil.rmtree(APPDIR)
    (APPDIR / "usr/bin").mkdir(parents=True, exist_ok=True)
    (APPDIR / "usr/lib/susmus/susmus_app").mkdir(parents=True, exist_ok=True)
    (APPDIR / "usr/share/susmus/systemd").mkdir(parents=True, exist_ok=True)

    shutil.copy2(gui_binary, APPDIR / "usr/bin/susmus-gui")
    os.chmod(APPDIR / "usr/bin/susmus-gui", 0o755)

    for py_file in (ROOT / "susmus_app").glob("*.py"):
        shutil.copy2(py_file, APPDIR / "usr/lib/susmus/susmus_app" / py_file.name)

    for unit in ("susmus.service", "susmus-quiet-osd.service"):
        shutil.copy2(ROOT / "systemd" / unit, APPDIR / "usr/share/susmus/systemd" / unit)
    shutil.copy2(ROOT / "LICENSE", APPDIR / "usr/share/susmus/LICENSE")
    (APPDIR / "usr/share/susmus/VERSION").write_text(__version__ + "\n", encoding="utf-8")

    svg = ROOT / "gui/assets/susmus.svg"
    shutil.copy2(svg, APPDIR / "susmus.svg")
    shutil.copy2(svg, APPDIR / ".DirIcon")
    (APPDIR / "susmus.desktop").write_text(DESKTOP_FILE, encoding="utf-8")

    apprun_path = APPDIR / "AppRun"
    apprun_path.write_text(APPRUN, encoding="utf-8")
    os.chmod(apprun_path, 0o755)
    return APPDIR


def _ensure_appimagetool() -> Path | str | None:
    tool = os.environ.get("APPIMAGETOOL") or shutil.which("appimagetool")
    if tool:
        return tool
    if CACHED_APPIMAGETOOL.is_file():
        return CACHED_APPIMAGETOOL
    CACHED_APPIMAGETOOL.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="appimagetool.", dir=CACHED_APPIMAGETOOL.parent)
    tmp_path = Path(tmp_name)
    try:
        print(f"appimagetool indiriliyor: {APPIMAGETOOL_URL}", flush=True)
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(APPIMAGETOOL_URL, timeout=60) as resp:
            shutil.copyfileobj(resp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, CACHED_APPIMAGETOOL)
        return CACHED_APPIMAGETOOL
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        print(f"appimagetool indirilemedi: {exc}", file=sys.stderr)
        return None


def build_appimage(*, require_appimagetool: bool = False) -> Path | None:
    tool = _ensure_appimagetool()
    if not tool:
        msg = "appimagetool bulunamadı; AppDir hazır ancak .AppImage dosyası üretilemedi."
        if require_appimagetool:
            raise RuntimeError(msg)
        print(msg, file=sys.stderr)
        return None
    out = ROOT / f"dist/Susmus-{__version__}-x86_64.AppImage"
    env = {**os.environ, "ARCH": os.environ.get("ARCH", "x86_64")}
    tool_str = str(tool)
    cmd = [tool_str, "--appimage-extract-and-run", str(APPDIR), str(out)] if tool_str.endswith(".AppImage") else [tool_str, str(APPDIR), str(out)]
    subprocess.run(cmd, check=True, env=env)
    os.chmod(out, 0o755)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-appimagetool", action="store_true")
    args = parser.parse_args(argv)

    gui_bin = build_gui()
    appdir = populate_appdir(gui_bin)
    print(f"AppDir hazır: {appdir}")
    image = build_appimage(require_appimagetool=args.require_appimagetool)
    if image is not None:
        print(f"AppImage hazır: {image}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
