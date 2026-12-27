"""Portable, side-effect-free host and UI detection."""
import os
import platform
import webbrowser
from pathlib import Path


def host_info():
    system = platform.system()
    arch = platform.machine().lower()
    display = None
    if system == "Linux":
        display = ("wayland" if os.environ.get("WAYLAND_DISPLAY") else
                   "x11" if os.environ.get("DISPLAY") else "headless")
    return {"system": system, "architecture": arch,
            "apple_silicon": system == "Darwin" and arch in ("arm64", "aarch64"),
            "display": display}


def app_dir():
    home = Path.home()
    system = host_info()["system"]
    if system == "Windows":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Jarvis"
    if system == "Darwin":
        return home / "Library" / "Application Support" / "Jarvis"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "jarvis"


def open_hud_url(url):
    if host_info()["display"] == "headless":
        return False
    return webbrowser.open(url)
