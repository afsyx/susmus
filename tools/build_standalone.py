#!/usr/bin/env python3
"""Build one self-contained Susmus installer/CLI using only Python's stdlib."""

from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
import os
import zipfile


ROOT = Path(__file__).resolve().parent.parent
FILES = (
    "susmus_app/__init__.py",
    "susmus_app/gpu.py",
    "susmus_app/shortcuts.py",
    "susmus_app/runtime.py",
    "susmus_app/setup.py",
    "susmus_app/paste.py",
    "susmus_app/quiet.py",
    "systemd/susmus-quiet-osd.service",
    "systemd/susmus.service",
    "LICENSE",
)
BOOTSTRAP = '''"""Self-contained Susmus entry point; no repository or Python packages needed."""
import sys
sys.dont_write_bytecode = True
import tempfile
from pathlib import Path
import zipfile

def run():
    args = sys.argv[1:] or ["setup"]
    if args in (["--help"], ["-h"]):
        print("Kullanım: susmus.py [setup|toggle|abort|status|uninstall]")
        print("Argümansız çalıştırma kurulum başlatır. Kaldırma: susmus.py uninstall")
        return 0
    with tempfile.TemporaryDirectory(prefix="susmus-bundle-") as directory:
        root = Path(directory)
        with zipfile.ZipFile(sys.argv[0]) as bundle:
            for name in BUNDLE_FILES:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(bundle.read(name))
        sys.path.insert(0, str(root))
        from susmus_app.runtime import main
        return main(args)

BUNDLE_FILES = __FILES__
raise SystemExit(run())
'''


def build(target: Path) -> Path:
    """Bundle exactly the reviewed source, license, and unit; never models/data."""
    # Replace the requested entry atomically, never a final symlink's target.
    target = target.absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                entries = [("__main__.py", BOOTSTRAP.replace("__FILES__", repr(FILES)).encode())]
                entries += [(name, (ROOT / name).read_bytes()) for name in FILES]
                for name, body in entries:
                    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o100644 << 16
                    bundle.writestr(info, body)
            output.flush()
            os.fsync(output.fileno())
            os.fchmod(output.fileno(), 0o755)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=ROOT / "dist/susmus.py")
    print(build(parser.parse_args().output))
