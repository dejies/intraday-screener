"""The screener as an app: its own window (screener/app_window.py), the desktop icon's launcher (launch.py),
and the page's app manifest and icons."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
import launch
from screener import app_window
from tests.test_dashboard import stack  # noqa: F401  (the demo dashboard fixture)

ROOT = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------------------- the app window
def test_edge_is_preferred_on_windows_then_chrome():
    env = {"ProgramFiles(x86)": r"C:\PF86", "ProgramFiles": r"C:\PF", "LOCALAPPDATA": r"C:\Users\me\AppData\Local"}
    edge = str(Path(r"C:\PF86") / app_window.WINDOWS_BROWSERS[0])
    chrome = str(Path(r"C:\Users\me\AppData\Local") / app_window.WINDOWS_BROWSERS[1])
    assert app_window.find_browser("win32", env, lambda p: p in (edge, chrome)) == [edge]
    assert app_window.find_browser("win32", env, lambda p: p == chrome) == [chrome]


def test_mac_uses_open_with_the_browser_app():
    cmd = app_window.find_browser("darwin", {}, lambda p: p == "/Applications/Microsoft Edge.app")
    assert cmd == ["open", "-na", "Microsoft Edge", "--args"]


def test_app_window_or_a_tab(monkeypatch):
    opened, tabs = [], []
    monkeypatch.setattr(app_window.webbrowser, "open", tabs.append)
    assert app_window.open_app_window("http://127.0.0.1:8050/", browser=["edge"],
                                      popen=lambda cmd, **kw: opened.append(cmd)) == "app"
    assert opened == [["edge", "--app=http://127.0.0.1:8050/"]] and not tabs
    assert app_window.open_app_window("http://127.0.0.1:8050/", as_app=False) == "tab"      # setting off

    def broken(cmd, **kw):
        raise OSError("not found")
    assert app_window.open_app_window("http://x/", browser=["edge"], popen=broken) == "tab" and len(tabs) == 2


# ----------------------------------------------------------------------------- the launcher
class Fake:
    """A screener that comes up `after` seconds after it is started, and a clock that sleeping moves."""

    def __init__(self, running=False, after=5.0):
        self.t, self.running, self.after, self.started_at = 1000.0, running, after, None
        self.runs, self.opened, self.as_app = [], [], []

    def up(self, url):
        return self.running or (self.started_at is not None and self.t - self.started_at >= self.after)

    def run(self, cmd, **kw):
        self.runs.append(cmd)
        self.started_at = self.t

    def sleep(self, s):
        self.t += s

    def open(self, url, as_app):
        self.opened.append(url)
        self.as_app.append(as_app)

    def go(self, argv=(), root=ROOT):
        return launch.main(list(argv), up=self.up, run=self.run, opener=self.open,
                           sleep=self.sleep, clock=lambda: self.t, root=root)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


def test_icon_opens_the_window_when_the_screener_runs(data):
    f = Fake(running=True)
    assert f.go() == "open" and f.runs == [] and f.opened == [f"http://{config.HOST}:{config.PORT}/"]


def test_icon_starts_the_screener_first_and_waits_for_it(data):
    f = Fake()
    assert f.go(["--universe", "nse"]) == "started" and len(f.runs) == 1 and f.opened
    line = " ".join(f.runs[0])
    assert "--no-browser" in line and "--universe" in line and "nse" in line   # the window is opened here instead
    assert not (data / launch.LOCK_NAME).exists()


def test_a_second_click_while_it_starts_only_waits(data):
    (data / launch.LOCK_NAME).write_text("1")                              # the first launch is starting it
    f = Fake()
    f.started_at = f.t
    assert f.go() == "waited" and f.runs == [] and f.opened


def test_start_at_logon_opens_no_window(data):
    f = Fake()
    assert f.go(["--no-window"]) == "started" and f.opened == [] and "--no-window" not in " ".join(f.runs[0])


def test_a_screener_that_never_answers_is_reported(data, monkeypatch):
    monkeypatch.setattr(launch, "_message", lambda text: None)
    f = Fake(after=10_000)
    assert f.go() == "timeout" and f.opened == []


def test_the_settings_page_choice_of_window_is_used(data, monkeypatch):
    monkeypatch.setattr(config, "OPEN_AS_APP_WINDOW", True)
    f = Fake(running=True)
    f.go()
    (data / "settings.json").write_text('{"OPEN_AS_APP_WINDOW": false}')
    f.go()
    (data / "settings.json").write_text("not json")
    f.go()
    assert f.as_app == [True, False, True]


def test_start_command_on_windows_opens_a_minimised_console():
    cmd = launch.start_command(Path(r"E:\PYTHON\intraday-screener"), ["--universe", "nse"], "win32")
    assert cmd[:6] == ["cmd.exe", "/c", "start", "Intraday Screener", "/min",
                       str(Path(r"E:\PYTHON\intraday-screener") / "scripts" / "start.bat")]
    assert cmd[6:] == ["--no-browser", "--universe", "nse"]


# ----------------------------------------------------------------------------- the page
def test_manifest_and_icons_are_served(stack):
    from fastapi.testclient import TestClient
    cl = TestClient(stack[3])
    m = cl.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    man = m.json()
    assert man["name"] == "Intraday Screener" and man["display"] == "standalone" and man["start_url"] == "/"
    for icon in man["icons"]:
        assert cl.get(icon["src"]).status_code == 200, icon["src"]
    ico = cl.get("/favicon.ico")
    assert ico.status_code == 200 and ico.content[:4] == b"\x00\x00\x01\x00"
    for page in ("index.html", "settings.html", "backtests.html", "how-to-read.html", "discovery.html"):
        html = (ROOT / "static" / page).read_text(encoding="utf-8")
        assert '<link rel="manifest" href="/manifest.webmanifest">' in html and "/static/icons/icon.svg" in html, page
    json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))



def test_the_how_to_read_guide_is_in_the_gear_menu(stack):
    """⚙ → How to read opens the guide to the candidates table in a new tab, so the dashboard keeps running.
    It is a static page: no scripts (the CSP would block inline ones) and only links back into the app."""
    from fastapi.testclient import TestClient
    cl = TestClient(stack[3])
    r = cl.get("/how-to-read")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store" and "script-src 'self'" in r.headers["content-security-policy"]
    page = r.text
    assert "<title>How to Read the Screener</title>" in page and "<script" not in page
    assert 'href="/"' in page and 'href="/backtests"' in page and "127.0.0.1" not in page
    for col in ("Setup score", "Strategies", "RVOL day · 5m", "vs Sector", "Sector RS", "MACD", "RSI", "DMI · ADX",
                "VWAP %", "EMA 5m", "Break"):
        assert f"<th>{col}</th>" in page, col
    import re
    ids = re.findall(r'id="([^"]+)"', page)
    assert len(ids) == len(set(ids)) and set(re.findall(r'href="#([^"]+)"', page)) <= set(ids)      # every link lands somewhere
    for part in ("header", "sectors", "levels", "votes", "watch", "setups", "discovery", "chart", "plan", "alerts", "news", "ann", "mine",
                 "signals", "backfill", "backtests", "keys"):                                       # every part of the dashboard is explained
        assert part in ids, part
    menu = cl.get("/").text
    item = next(line for line in menu.splitlines() if 'href="/how-to-read"' in line)
    assert 'role="menuitem"' in item and 'target="_blank"' in item and 'rel="noopener"' in item and ">How to read<" in item
    start, end = menu.index('id="mainMenu"'), menu.index('<div id="banner"')      # the menu, and what follows it
    assert start < menu.index('href="/backtests"') < menu.index('href="/how-to-read"') < end


def test_an_open_page_learns_that_the_page_files_changed(tmp_path, stack):
    """After an update the app window reconnects by itself and would keep running the old scripts; the snapshot's
    page_version changes, and the page offers a reload."""
    import app as app_mod
    (tmp_path / "js").mkdir()
    f = tmp_path / "js" / "app.js"
    f.write_text("old")
    v1 = app_mod.page_version(tmp_path, max_age=0)
    assert v1 == app_mod.page_version(tmp_path, max_age=0)
    f.write_text("new version")
    assert app_mod.page_version(tmp_path, max_age=0) != v1
    eng, c, cfg, app, path, syms = stack
    from fastapi.testclient import TestClient
    cl = TestClient(app)
    assert cl.get("/api/state").json()["page_version"] == app_mod.page_version(config.ROOT / "static")
    assert 'id="updateBanner"' in cl.get("/").text and "checkPageVersion(s.page_version)" in cl.get("/static/js/app.js").text
