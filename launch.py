"""Open the screener like an app: start it if it isn't running, then open its window (the desktop icon runs this).

    python launch.py                  # start if needed + open the window; extra arguments go to app.py
    python launch.py --no-window      # only start it if needed (the "start at Windows logon" shortcut)

On Windows the shortcuts made by scripts\\install_shortcuts.bat run this with pythonw.exe, so no console flashes.
When http://127.0.0.1:PORT/health doesn't answer, the screener is started in its own console window,
minimised (scripts\\start.bat --no-browser), where its log shows and Ctrl+C stops it; on a Mac in a Terminal
window (scripts/start.sh). Then this waits until it answers and opens the dashboard in an app window: no
address bar (screener/app_window.py). Closing that window never stops the screener, so the nightly backfill
keeps running. Starting twice is safe: a second launch while the first is still starting only waits.

Nothing here places orders or uses the access token.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
START_TIMEOUT_SECONDS = 180      # all-NSE mode downloads Dhan's instrument list before the server answers
LOCK_NAME = "launch.lock"        # in data/: a start in progress (a second click only waits)
log = logging.getLogger("launch")


def server_up(url: str, timeout: float = 2.0) -> bool:
    """True when the screener answers /health at all (503 "degraded" is still up)."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def start_command(root: Path, app_args: list[str], platform: str | None = None) -> list[str]:
    """The command that starts the screener in its own (minimised) console window."""
    platform = platform or sys.platform
    if platform == "win32":
        # `start "title" /min file args`: a new console window, minimised; the title is the first quoted argument
        return ["cmd.exe", "/c", "start", "Intraday Screener", "/min", str(root / "scripts" / "start.bat"),
                "--no-browser", *app_args]
    if platform == "darwin":
        line = " ".join([_sh(str(root / "scripts" / "start.sh")), "--no-browser", *map(_sh, app_args)])
        return ["osascript", "-e", f'tell application "Terminal" to do script "cd {_sh(str(root))} && {line}"']
    return [str(root / "scripts" / "start.sh"), "--no-browser", *app_args]


def _sh(s: str) -> str:
    """Quote for a shell line inside an AppleScript string."""
    return "'" + s.replace("'", "'\\''").replace('"', '\\"') + "'"


def _take_lock(path: Path, now: float) -> bool:
    """True if this launch starts the screener; False if another launch started it less than the timeout ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if now - path.stat().st_mtime < START_TIMEOUT_SECONDS:
                return False
            path.unlink()                                     # left over from a launch that died
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return False
    with os.fdopen(fd, "w") as f:
        f.write(str(os.getpid()))
    return True


def _as_app(config) -> bool:
    """OPEN_AS_APP_WINDOW as the screener uses it: the Settings page's saved value (data/settings.json), else
    config.py."""
    value = bool(getattr(config, "OPEN_AS_APP_WINDOW", True))
    try:
        saved = json.loads((Path(config.DATA_DIR) / "settings.json").read_text(encoding="utf-8"))
        if isinstance(saved, dict) and isinstance(saved.get("OPEN_AS_APP_WINDOW"), bool):
            value = saved["OPEN_AS_APP_WINDOW"]
    except (OSError, ValueError):
        pass
    return value


def _message(text: str) -> None:
    """A message box on Windows (pythonw has no console); the log otherwise."""
    log.warning(text)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, "Intraday Screener", 0x40)
        except Exception:
            pass


def main(argv: list[str] | None = None, *, up=server_up, run=subprocess.Popen, opener=None,
         sleep=time.sleep, clock=time.time, root: Path = ROOT) -> str:
    """Returns what happened: "open" (was running), "started", "waited" (another launch started it),
    "timeout" or "start failed"."""
    argv = list(sys.argv[1:] if argv is None else argv)
    window = "--no-window" not in argv
    app_args = [a for a in argv if a != "--no-window"]
    sys.path.insert(0, str(root))
    import config
    url = f"http://{config.HOST}:{config.PORT}"
    for a, b in zip(app_args, app_args[1:]):
        if a == "--port" and b.isdigit():
            url = f"http://{config.HOST}:{b}"
    result = "open"
    if not up(url):
        lock = Path(config.DATA_DIR) / LOCK_NAME
        if _take_lock(lock, clock()):
            try:
                extra = {"creationflags": 0x08000000} if sys.platform == "win32" else {}   # CREATE_NO_WINDOW:
                run(start_command(root, app_args), cwd=str(root), stdin=subprocess.DEVNULL,   # only the screener's
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)            # own console shows
            except OSError as exc:
                lock.unlink(missing_ok=True)
                _message(f"Could not start the screener: {exc}. Start it with scripts\\start.bat to see why.")
                return "start failed"
            result = "started"
        else:
            result = "waited"
        deadline = clock() + START_TIMEOUT_SECONDS
        while not up(url) and clock() < deadline:
            sleep(1.0)
        if result == "started":
            lock.unlink(missing_ok=True)
        if not up(url):
            _message("The screener didn't come up within 3 minutes. Look at its console window (minimised in "
                     "the taskbar) or logs\\screener.jsonl.")
            return "timeout"
    if window:
        from screener.app_window import open_app_window
        (opener or open_app_window)(url + "/", _as_app(config))
    return result


if __name__ == "__main__":
    logging.basicConfig(filename=str(ROOT / "logs" / "launch.log") if (ROOT / "logs").is_dir() else None,
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        log.info("launch: %s", main())
    except Exception as exc:                 # pythonw: nobody sees a traceback, so say it
        log.exception("launch failed")
        _message(f"The launcher failed: {exc}")
