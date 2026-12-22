"""IntradayScannerController: the scanner's lifecycle, safe to call from any thread, any number of times.

    DISABLED ──enable()/start()──► INITIALIZING ──(universe loaded)──► RUNNING
        ▲                              │  │                               │
        │                              │  └──── an exception ────► ERROR ◄┘   (start()/restart() retries)
        └──────── disable() ◄── STOPPING ◄──── stop() / restart() ─────────┘──► STOPPED (still ON)

* enable()  switches the scanner ON (saved, so it is ON after the next start of the app too) and starts it.
* disable() stops it and releases its resources (worker, caches, results); OFF is saved. Records stay.
* start() / stop() / restart() run or pause the worker; start() on a DISABLED scanner switches it on first.
* Repeated calls are no-ops: there is never more than one worker. Each start builds a *new* service, so a
  restart (or a retry after ERROR) starts from a clean state.
* An exception in the worker is logged with its traceback, the state becomes ERROR with the message, and the
  worker ends; nothing else in the app is affected (the worker runs nothing shared).

Two locks: `_ops` serialises the lifecycle operations (held while a stop waits for the worker to end), `_state`
guards the fields the status reads (never held while waiting), so get_status() never blocks on a stop.
"""
from __future__ import annotations

import enum
import logging
import threading
from datetime import datetime
from typing import Callable

log = logging.getLogger(__name__)

WORKER_NAME = "signal-scanner"


class State(str, enum.Enum):
    DISABLED = "DISABLED"
    INITIALIZING = "INITIALIZING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    ERROR = "ERROR"


class IntradayScannerController:
    def __init__(self, service_factory: Callable[[], object], persist_enabled: Callable[[bool], None] | None = None,
                 clock: Callable[[], datetime] = datetime.now, join_timeout: float = 15.0,
                 label: str = "Signal scanner", worker_name: str = WORKER_NAME):
        self._label, self._worker_name = label, worker_name     # another plugin may use the same lifecycle
        self._factory = service_factory
        self._persist = persist_enabled
        self._clock = clock
        self._join_timeout = join_timeout
        self._ops = threading.RLock()
        self._state_lock = threading.Lock()
        self._state = State.DISABLED
        self._enabled = False
        self._service = None
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None
        self._gen = 0
        self._error: str | None = None
        self._since = clock()
        self._starts = 0
        self._last_view: dict | None = None            # the last results, kept while STOPPED (dropped on disable)

    # ---------------------------------------------------------------- state
    def _set(self, state: State, error: str | None = None, gen: int | None = None) -> bool:
        with self._state_lock:
            if gen is not None and gen != self._gen:
                return False                           # a worker from an earlier start: it no longer decides
            if state != self._state:
                log.info("%s: %s -> %s%s", self._label, self._state.value, state.value, f" ({error})" if error else "")
                self._since = self._clock()
            self._state = state
            if state == State.ERROR:
                self._error = error
            elif state in (State.INITIALIZING, State.RUNNING):
                self._error = None
            return True

    @property
    def state(self) -> State:
        with self._state_lock:
            return self._state

    @property
    def enabled(self) -> bool:
        with self._state_lock:
            return self._enabled

    @property
    def service(self):
        with self._state_lock:
            return self._service

    def get_status(self) -> dict:
        with self._state_lock:
            st = {"state": self._state.value, "enabled": self._enabled, "since": self._since.strftime("%Y-%m-%d %H:%M:%S"),
                  "error": self._error, "starts": self._starts,
                  "worker_alive": bool(self._thread is not None and self._thread.is_alive())}
            svc = self._service
        if svc is not None:
            try:
                st.update(svc.status())
            except Exception as exc:                   # status must never fail the dashboard
                st["status_error"] = str(exc)
        return st

    # ---------------------------------------------------------------- lifecycle
    def enable(self, persist: bool = True) -> dict:
        with self._ops:
            with self._state_lock:
                was = self._enabled
                self._enabled = True
            if persist and not was:
                self._save(True)
            self.start()
            return self.get_status()

    def disable(self, persist: bool = True) -> dict:
        with self._ops:
            self.stop()
            with self._state_lock:
                was = self._enabled
                self._enabled = False
                self._last_view = None
            self._set(State.DISABLED)
            if persist and was:
                self._save(False)
            return self.get_status()

    def start(self) -> dict:
        with self._ops:
            if not self.enabled:
                return self.enable()
            with self._state_lock:
                alive = self._thread is not None and self._thread.is_alive()
                running = self._state in (State.INITIALIZING, State.RUNNING)
            if alive and running:
                return self.get_status()               # already running: never a second worker
            if alive:                                  # e.g. ERROR while the old worker is still ending
                self.stop()
            try:
                service = self._factory()
            except Exception as exc:
                log.exception("%s: could not be created", self._label)
                self._set(State.ERROR, f"{type(exc).__name__}: {exc}")
                return self.get_status()
            stop = threading.Event()
            with self._state_lock:
                self._gen += 1
                gen = self._gen
                self._service, self._stop, self._starts = service, stop, self._starts + 1
                self._last_view = None
            self._set(State.INITIALIZING)
            t = threading.Thread(target=self._worker, args=(service, stop, gen), name=self._worker_name, daemon=True)
            with self._state_lock:
                self._thread = t
            t.start()
            return self.get_status()

    def stop(self) -> dict:
        with self._ops:
            with self._state_lock:
                t, stop, svc, state = self._thread, self._stop, self._service, self._state
            if t is None and svc is None:
                if state not in (State.DISABLED, State.STOPPED):
                    self._set(State.STOPPED if self.enabled else State.DISABLED)
                return self.get_status()
            self._set(State.STOPPING)
            if stop is not None:
                stop.set()
            if svc is not None:
                try:
                    svc._refresh.set()                 # wake it from its wait
                except AttributeError:
                    pass
            if t is not None and t is not threading.current_thread():
                t.join(self._join_timeout)
                if t.is_alive():
                    log.warning("%s: the worker didn't end within %.0f s; it is detached and ends on "
                                "its own (it no longer changes the state)", self._label, self._join_timeout)
            with self._state_lock:
                view = self._last_view                 # (a worker that failed already left its last results)
            if svc is not None:
                try:
                    view = svc.snapshot()
                    svc.close()
                except Exception:
                    log.exception("%s: cleanup failed", self._label)
            with self._state_lock:
                self._gen += 1                         # a detached worker can no longer change anything
                self._thread, self._stop, self._service = None, None, None
                self._last_view = view
            self._set(State.STOPPED if self.enabled else State.DISABLED)
            return self.get_status()

    def restart(self) -> dict:
        with self._ops:
            if not self.enabled:
                return self.enable()
            self.stop()
            with self._state_lock:
                self._error = None
            return self.start()

    def shutdown(self) -> None:
        """The app is closing: stop the worker without saving ON/OFF."""
        with self._ops:
            self.stop()

    # ---------------------------------------------------------------- the worker
    def _worker(self, service, stop: threading.Event, gen: int) -> None:
        try:
            service.initialize(stop)
            if stop.is_set():
                return
            self._set(State.RUNNING, gen=gen)
            service.run(stop)
        except Exception as exc:                       # fault isolation: log it, show it, end this worker only
            log.exception("%s failed", self._label)
            if self._set(State.ERROR, f"{type(exc).__name__}: {exc}", gen=gen):
                try:
                    view = service.snapshot()
                    service.close()
                except Exception:
                    view = None
                with self._state_lock:
                    if gen == self._gen:
                        self._service, self._last_view = None, view

    # ---------------------------------------------------------------- results
    def view(self) -> dict | None:
        with self._state_lock:
            svc, last = self._service, self._last_view
        if svc is not None:
            return svc.snapshot()
        return last

    def _save(self, on: bool) -> None:
        if self._persist is None:
            return
        try:
            self._persist(on)
        except Exception:
            log.exception("%s: couldn't save ON/OFF", self._label)
