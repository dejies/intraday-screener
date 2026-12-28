"""Candidate: what a strategy found at a candle. Setup: that candidate's life as a planned, open or finished trade."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from .lifecycle import FINAL, OPEN, State


@dataclass(frozen=True)
class Candidate:
    strategy: str
    long: bool
    confirmed: bool                  # False: the setup is in place, its signal candle isn't
    level: float                     # the resistance (support) broken, or the reversal candle's far end for a pullback
    signal_price: float              # close of the signal candle
    candle_high: float
    candle_low: float
    anchor: float                    # the price behind which the structure is broken (for the stop)
    at: datetime                     # start of the candle
    atr: float
    why: tuple = ()


@dataclass
class Setup:
    day: str
    symbol: str
    security_id: str
    strategy: str
    direction: str                   # LONG / SHORT
    candle: datetime                 # the signal (or watched) candle's start
    created: datetime
    id: int | None = None
    state: State | None = None
    updated: datetime | None = None
    reason: str = ""
    confidence: int | None = None
    parts: dict = field(default_factory=dict)
    readings: dict = field(default_factory=dict)
    why: list = field(default_factory=list)
    atr: float = 0.0
    tick: float = 0.05
    level: float | None = None
    signal_price: float | None = None
    candle_high: float | None = None
    candle_low: float | None = None
    planned_entry: float | None = None       # the first trigger: the plan's price
    trigger: float | None = None             # the trigger now (a retest can replace it)
    stop: float | None = None
    first_stop: float | None = None
    targets: list = field(default_factory=list)
    expires: datetime | None = None
    crossed: bool = False                    # the trigger was passed too far to be bought
    retest: str = ""                         # "", "touched" or "armed"
    entry: float | None = None               # what was really payable
    entry_kind: str = ""                     # breakout / retest
    entry_time: datetime | None = None
    stop_since: datetime | None = None       # bars older than this saw another stop
    seen: datetime | None = None             # end of the last bar processed
    left: float = 1.0                        # share of the position still open
    exits: list = field(default_factory=list)
    best: float | None = None
    worst: float | None = None
    exit_time: datetime | None = None
    exit_reason: str = ""
    r: float | None = None                   # result in multiples of the first risk, before costs
    net_pct: float | None = None             # % of the position after costs
    history: list = field(default_factory=list)

    @property
    def g(self) -> int:
        return 1 if self.direction == "LONG" else -1

    @property
    def key(self) -> tuple:
        return self.symbol, self.strategy, self.direction

    @property
    def is_open(self) -> bool:
        return self.state in OPEN

    @property
    def is_final(self) -> bool:
        return self.state in FINAL

    def rr(self, price: float | None = None) -> float | None:
        """Reward to target 2 / risk to the stop, from `price` (the entry, else the trigger)."""
        p = price or self.entry or self.trigger
        if not p or not self.targets or self.first_stop is None:
            return None
        risk = (p - self.first_stop) * self.g
        return round((self.targets[1] - p) * self.g / risk, 2) if risk > 1e-9 else None

    def data(self) -> dict:
        d = asdict(self)
        d["state"] = self.state.value if self.state else None
        return d

    @classmethod
    def from_data(cls, d: dict) -> "Setup":
        """Back from JSON (times as ISO text)."""
        when = lambda x: datetime.fromisoformat(x) if isinstance(x, str) else x        # noqa: E731
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        for k in ("candle", "created", "updated", "expires", "entry_time", "stop_since", "seen", "exit_time"):
            d[k] = when(d.get(k))
        d["state"] = State(d["state"]) if d.get("state") else None
        for k in ("history", "exits"):
            d[k] = [{**x, "at": when(x["at"])} for x in d.get(k) or []]
        return cls(**d)
