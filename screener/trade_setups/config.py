"""SetupsConfig: one immutable snapshot of the SETUP* settings; StrategyConfig: one strategy's part of it.

Defaults are in config.py (SETUP_STRATEGIES ...), changes are saved in data/settings.json like every other setting and
reach the running worker at its next cycle.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields

STRATEGIES = {"morning_breakout": "Morning Breakout", "pullback": "Pullback Continuation", "volume_breakout": "High-Volume Breakout"}
STOP_METHODS = ("structure", "swing", "atr")
WEIGHTS = {"rvol": 15, "adx_di": 15, "macd": 10, "ema": 10, "vwap": 10, "rsi": 10, "rs": 15, "price_action": 15}
BANDS = ((85, "Excellent"), (75, "Strong"), (65, "Moderate"), (0, "Weak"))


@dataclass(frozen=True)
class StrategyConfig:
    enabled: bool = True
    direction: str = "both"              # both, long, short
    rvol_min: float = 2.0
    adx_min: float = 20.0
    adx_required: bool = False
    require_vwap: bool = False
    require_trend: bool = False          # the 15-min trend must agree
    require_rs: bool = False             # stronger (weaker) than Nifty and the sector
    start: str = "09:30"
    until: str = "14:30"                 # no new signal after
    consol_bars: int = 4
    consol_max_atr: float = 4.0
    pullback_bars: int = 6
    buffer_atr: float = 0.05             # entry trigger beyond the signal candle
    max_extension_atr: float = 0.5       # an entry further than this beyond the trigger is not chased
    expiry_min: int = 20
    retest: bool = True
    entry_volume: float = 0.0            # 1-min volume vs the 20 before at the entry (0 = not needed)
    stop_method: str = "structure"
    stop_buffer_atr: float = 0.25
    min_rr: float = 1.5                  # reward to target 2 / risk, at the price paid
    t1: float = 1.0
    t2: float = 2.0
    t3: float = 3.0


@dataclass(frozen=True)
class SetupsConfig:
    enabled: bool = False
    strategies: dict = field(default_factory=lambda: {k: StrategyConfig() for k in STRATEGIES})
    weights: dict = field(default_factory=lambda: dict(WEIGHTS))
    min_confidence: int = 0
    book_1: float = 0.5
    book_2: float = 0.3
    breakeven: bool = True
    trail: str = "ema9"                  # ema9, swing or off (from target 1 on)
    atr_stop_mult: float = 1.5
    min_stop_atr: float = 0.5
    max_stop_pct: float = 2.0
    max_per_day: int = 2                 # setups per stock, strategy and direction
    watch_max: int = 40                  # rows still waiting for their signal: the best ones
    keep_minutes: int = 45               # finished setups stay in the table this long
    refresh_seconds: float = 1.0
    last_entry: str = "14:45"
    exit_time: str = "15:15"
    settle_seconds: float = 5.0
    lookback_sessions: int = 20
    min_sessions: int = 10
    or_minutes: int = 15

    @classmethod
    def from_cfg(cls, cfg) -> "SetupsConfig":
        kw = {f.name: getattr(cfg, "SETUPS_" + f.name.upper()) for f in fields(cls) if hasattr(cfg, "SETUPS_" + f.name.upper())}
        raw, known = getattr(cfg, "SETUPS_STRATEGIES", {}) or {}, {f.name for f in fields(StrategyConfig)}
        kw["strategies"] = {k: StrategyConfig(**{a: b for a, b in (raw.get(k) or {}).items() if a in known}) for k in STRATEGIES}
        w = {k: float((kw.get("weights") or WEIGHTS).get(k, 0)) for k in WEIGHTS}
        kw["weights"] = w if sum(w.values()) > 0 else dict(WEIGHTS)
        for name, key in (("last_entry", "RISK_LAST_ENTRY"), ("exit_time", "RISK_EXIT_TIME"), ("settle_seconds", "DEEP_SETTLE_SECONDS"),
                          ("lookback_sessions", "RVOL_LOOKBACK_SESSIONS"), ("min_sessions", "RVOL_MIN_SESSIONS"), ("or_minutes", "OPENING_RANGE_MIN")):
            if hasattr(cfg, key):
                kw[name] = getattr(cfg, key)
        return cls(**kw)


def band(score: float) -> str:
    return next(n for limit, n in BANDS if score >= limit)
