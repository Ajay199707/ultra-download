"""Windows Registry helpers for Start with Windows and magnet: URL handler."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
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


_NM_HOST_NAME = "com.ultraget.host"
_NM_REG_PATHS = (
    rf"Software\Google\Chrome\NativeMessagingHosts\{_NM_HOST_NAME}",
    rf"Software\Microsoft\Edge\NativeMessagingHosts\{_NM_HOST_NAME}",
)


def register_native_messaging_host(extension_id: str) -> Path:
    """Register Chrome/Edge Native Messaging host so the extension can auto-launch UltraGet."""
    clean_id = extension_id.strip()
    base_dir = Path.home() / ".pydm"
    base_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = base_dir / f"{_NM_HOST_NAME}.json"

    if getattr(sys, "frozen", False):
        host_path = str(Path(sys.executable))
    else:
        bat = base_dir / "ultraget_native_host.bat"
        bat.write_text(f'@echo off\r\n"{sys.executable}" -m pydm.gui --native-host\r\n', encoding="utf-8")
        host_path = str(bat)

    # Preserve any previously registered extension IDs
    origins: list[str] = []
    if manifest_path.exists():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            origins = [o for o in old.get("allowed_origins", []) if isinstance(o, str)]
        except Exception:
            pass
    target_origin = f"chrome-extension://{clean_id}/"
    if clean_id and target_origin not in origins:
        origins.append(target_origin)

    manifest = {
        "name": _NM_HOST_NAME,
        "description": "UltraGet Native Messaging Host",
        "path": host_path,
        "type": "stdio",
        "allowed_origins": origins,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if winreg is not None:
        for reg_path in _NM_REG_PATHS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest_path))
    return manifest_path
