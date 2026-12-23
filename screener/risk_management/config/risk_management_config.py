"""RiskManagementConfig: one immutable snapshot of the RISK_* settings (config.py, saved in data/settings.json).

The worker takes one snapshot per cycle, so a setting changed while market data is processed can never mix with the
old ones inside a calculation; the next cycle (started at once) uses the new snapshot for every stock.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields

STOP_METHODS = {"swing": "Swing High / Low", "vwap": "VWAP", "ema": "EMA", "atr": "ATR", "breakout": "Breakout Candle"}
TARGET_METHODS = {"support_resistance": "Support / Resistance", "fibonacci": "Fibonacci Extension",
                  "risk_reward": "Risk-Reward", "chart_pattern": "Chart Pattern"}
AUTO = "auto"
RRR_CHOICES = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0)
MIN_RRR_CHOICES = RRR_CHOICES
STOP_WEIGHTS = {"swing": 30, "atr": 25, "vwap": 20, "ema": 15, "breakout": 10}
TARGET_WEIGHTS = {"support_resistance": 35, "risk_reward": 30, "fibonacci": 20, "chart_pattern": 15}
ATR_MULT_MIN, ATR_MULT_MAX = 0.5, 4.0
STRUCTURE_KEYS = ("timeframe", "swing_left", "swing_right", "swing_min_atr", "ema_periods", "atr_period",
                  "breakout_bars", "breakout_max_age")


@dataclass(frozen=True)
class RiskManagementConfig:
    enabled: bool = False
    stop_method: str = AUTO
    target_method: str = AUTO
    rrr: float = 2.0
    min_rrr: float = 2.0
    timeframe: int = 5
    buffer_mode: str = "atr"
    buffer_atr: float = 0.25
    buffer_pct: float = 0.10
    swing_left: int = 3
    swing_right: int = 3
    swing_min_atr: float = 0.5
    vwap_max_atr: float = 2.5
    ema_periods: tuple = (9, 20, 50)
    atr_period: int = 14
    atr_mult: float = 1.5
    breakout_bars: int = 12
    breakout_max_age: int = 12
    min_sl_atr: float = 0.5
    max_sl_pct: float = 2.0
    min_target_atr: float = 1.0
    max_target_atr: float = 12.0
    major_level: float = 0.7
    max_stale_candles: int = 2
    last_entry: str = "14:45"
    exit_time: str = "15:15"
    net_costs: bool = False
    trail_stop: bool = False
    refresh_seconds: float = 5.0
    stop_weights: dict = field(default_factory=lambda: dict(STOP_WEIGHTS))
    target_weights: dict = field(default_factory=lambda: dict(TARGET_WEIGHTS))
    settle_seconds: float = 5.0            # shared: DEEP_SETTLE_SECONDS

    @classmethod
    def from_cfg(cls, cfg) -> "RiskManagementConfig":
        kw = {}
        for f in fields(cls):
            if f.name == "settle_seconds":
                kw[f.name] = float(getattr(cfg, "DEEP_SETTLE_SECONDS", 5))
                continue
            key = "RISK_" + f.name.upper()
            if hasattr(cfg, key):
                kw[f.name] = getattr(cfg, key)
        c = cls(**kw)
        fix = {"ema_periods": tuple(sorted({int(p) for p in c.ema_periods})) or (20,),
               "atr_mult": min(ATR_MULT_MAX, max(ATR_MULT_MIN, float(c.atr_mult))),
               "stop_weights": {k: float((c.stop_weights or {}).get(k, 0)) for k in STOP_METHODS},
               "target_weights": {k: float((c.target_weights or {}).get(k, 0)) for k in TARGET_METHODS},
               "stop_method": c.stop_method if c.stop_method in STOP_METHODS else AUTO,
               "target_method": c.target_method if c.target_method in TARGET_METHODS else AUTO,
               "rrr": float(c.rrr), "min_rrr": float(c.min_rrr), "timeframe": int(c.timeframe),
               "refresh_seconds": max(1.0, float(c.refresh_seconds))}
        return cls(**{**{f.name: getattr(c, f.name) for f in fields(cls)}, **fix})

    def changed(self, other: "RiskManagementConfig") -> set[str]:
        return {f.name for f in fields(self) if getattr(self, f.name) != getattr(other, f.name)}

    def structure_key(self) -> tuple:
        """What the per-candle market structure depends on (the rest only needs the levels recalculated)."""
        return tuple(getattr(self, k) for k in STRUCTURE_KEYS)

    def stop_methods(self) -> list[str]:
        """The methods to evaluate: the one chosen, or in Automatic every one with a weight."""
        return [self.stop_method] if self.stop_method != AUTO else [k for k, w in self.stop_weights.items() if w > 0]

    def target_methods(self) -> list[str]:
        return [self.target_method] if self.target_method != AUTO else [k for k, w in self.target_weights.items() if w > 0]

    def public(self) -> dict:
        return {"stop_method": self.stop_method, "target_method": self.target_method, "rrr": self.rrr,
                "min_rrr": self.min_rrr, "max_sl_pct": self.max_sl_pct, "timeframe": self.timeframe,
                "atr_mult": self.atr_mult, "net_costs": self.net_costs, "trail_stop": self.trail_stop,
                "last_entry": self.last_entry, "exit_time": self.exit_time,
                "stop_methods": {AUTO: "Automatic", **STOP_METHODS}, "target_methods": {AUTO: "Automatic", **TARGET_METHODS},
                "rrr_choices": list(RRR_CHOICES)}
