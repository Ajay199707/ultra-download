"""Helper script to package pydm-gui into a standalone executable using PyInstaller."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    if not shutil.which("pyinstaller"):
        print("PyInstaller is not installed. Install it with: pip install pyinstaller")
        return 1

    root = Path(__file__).resolve().parent.parent
    entry = root / "scripts" / "launcher_gui.py"
    ico = root / "assets" / "ultraget.ico"
    assets_dir = root / "assets"
    ext_dir = root / "extension"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--noupx",
        "--paths",
        str(root / "src"),
        "--collect-all",
        "customtkinter",
        "--add-data",
        f"{assets_dir};assets",
        "--add-data",
        f"{ext_dir};extension",
        "--icon",
        str(ico),
        "--name",
        "UltraGet",
        str(entry),
    ]
    print("Running:", " ".join(cmd))
    return subprocess.call(cmd, cwd=root)


if __name__ == "__main__":
    raise SystemExit(main())
