"""Windows Registry helpers for Start with Windows and magnet: URL handler."""

from __future__ import annotations

import os
import sys
from typing import Optional

if os.name == "nt":
    import winreg
else:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "UltraGet"
_MAGNET_CMD_KEY = r"Software\Classes\magnet\shell\open\command"
_MAGNET_ROOT_KEY = r"Software\Classes\magnet"


def _launch_command(extra_args: str = "") -> str:
    if getattr(sys, "frozen", False):
        base = f'"{sys.executable}"'
    else:
        base = f'"{sys.executable}" -m pydm.gui'
    return f"{base} {extra_args}".strip()


def is_startup_enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _RUN_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> None:
    if winreg is None:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, _launch_command("--minimized"))
        else:
            try:
                winreg.DeleteValue(key, _RUN_NAME)
            except FileNotFoundError:
                pass


def is_magnet_handler_registered() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MAGNET_CMD_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "")
            return "ultraget" in val.lower() or "pydm.gui" in val.lower()
    except OSError:
        return False


def register_magnet_handler(enabled: bool) -> None:
    if winreg is None:
        return
    if enabled:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _MAGNET_ROOT_KEY) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Magnet Protocol")
            winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _MAGNET_CMD_KEY) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, _launch_command('"%1"'))
    else:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _MAGNET_CMD_KEY)
        except OSError:
            pass
