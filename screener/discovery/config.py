"""DiscoveryConfig: one immutable snapshot of the DISCOVERY_* settings."""
from __future__ import annotations

from dataclasses import dataclass, field, fields

SIGNALS = {"catalyst": "Fundamental catalyst", "volume": "Unusual volume", "breakout": "Price breakout", "relative_strength": "Relative strength", "participation": "Market participation"}
WEIGHTS = {"catalyst": 20, "volume": 25, "breakout": 20, "relative_strength": 20, "participation": 15}
CATALYST_WEIGHTS = {"financial": 30, "business": 20, "novelty": 15, "order_value": 15, "source": 10, "market": 10}
LABELS = ((85, "Priority"), (70, "Strong"), (50, "Watchlist"), (0, "Low"))
STAGES = {"early": "Early opportunity", "momentum": "Momentum confirmed", "ready": "Entry ready", "trade": "Trade management"}
UNIVERSES = {"all": (), "nifty500": ("NIFTY 500",), "midcap150": ("NIFTY MIDCAP 150",), "smallcap250": ("NIFTY SMALLCAP 250",), "watchlist": ()}


@dataclass(frozen=True)
class DiscoveryConfig:
    enabled: bool = True
    weights: dict = field(default_factory=lambda: dict(WEIGHTS))
    signals: dict = field(default_factory=lambda: {k: True for k in SIGNALS})
    catalyst_weights: dict = field(default_factory=lambda: dict(CATALYST_WEIGHTS))
    universe: str = "all"
    min_price: float = 0.0
    max_price: float = 0.0
    min_turnover_cr: float = 1.0
    near_pct: float = 0.5                # this close to a level = approaching it
    early_rvol: float = 1.5
    early_max_move: float = 4.0          # % today: beyond this it isn't early any more
    momentum_rvol: float = 2.0
    fresh_hours: float = 24.0            # a catalyst counts as fresh this long
    min_scorable: int = 55               # points that must be measurable for a score
    top: int = 300
    refresh_seconds: float = 5.0
    history_score: int = 60
    alert_score: int = 85

    @classmethod
    def from_cfg(cls, cfg) -> "DiscoveryConfig":
        kw = {f.name: getattr(cfg, "DISCOVERY_" + f.name.upper()) for f in fields(cls) if hasattr(cfg, "DISCOVERY_" + f.name.upper())}
        for k, d in (("weights", WEIGHTS), ("catalyst_weights", CATALYST_WEIGHTS)):
            w = {n: float((kw.get(k) or d).get(n, 0)) for n in d}
            kw[k] = w if sum(w.values()) > 0 else dict(d)
        kw["signals"] = {n: bool((kw.get("signals") or {}).get(n, True)) for n in SIGNALS}
        return cls(**kw)


def label(score: float) -> str:
    return next(n for lim, n in LABELS if score >= lim)
