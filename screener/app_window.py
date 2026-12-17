"""Open the dashboard in its own app window: no address bar, no tabs, its own taskbar icon.

Edge and Chrome have an "app mode" (`--app=URL`) for exactly this; the page brings its own title, icon and
colours (static/manifest.webmanifest). Edge comes with Windows, so on a Windows PC this always works; on a
Mac it needs Chrome or Edge in /Applications. Without either, the page opens in an ordinary browser tab.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

log = logging.getLogger(__name__)

WINDOWS_BROWSERS = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")
MAC_BROWSERS = ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser")
LINUX_BROWSERS = ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")


def find_browser(platform: str | None = None, environ=None, exists=None) -> list[str] | None:
    """The command, without the --app argument, that opens an app window; None when no such browser."""
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    exists = exists or (lambda p: Path(p).exists())
    if platform == "win32":
        roots = [environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        for rel in WINDOWS_BROWSERS:                       # Edge first: it is on every Windows PC
            for root in roots:
                if root and exists(str(Path(root) / rel)):
                    return [str(Path(root) / rel)]
        for name in ("msedge", "chrome"):
            found = shutil.which(name)
            if found:
                return [found]
    elif platform == "darwin":
        for app in MAC_BROWSERS:
            if exists(f"/Applications/{app}.app"):
                return ["open", "-na", app, "--args"]
    else:
        for name in LINUX_BROWSERS:
            found = shutil.which(name)
            if found:
                return [found]
    return None


def open_app_window(url: str, as_app: bool = True, browser: list[str] | None = None, popen=subprocess.Popen) -> str:
    """Open `url` in an app window ("app") or, failing that, a browser tab ("tab")."""
    cmd = browser or (find_browser() if as_app else None)
    if as_app and cmd:
        try:
            popen([*cmd, f"--app={url}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
            return "app"
        except OSError as exc:
            log.warning("Could not open an app window with %s (%s); opening a browser tab", cmd[0], exc)
    webbrowser.open(url)
    return "tab"
