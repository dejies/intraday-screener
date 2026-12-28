"""NewsIntelligenceConfig: one snapshot of the NEWS_* settings (config.py, saved in data/settings.json)."""
from __future__ import annotations

from dataclasses import dataclass, field, fields

WEIGHTS = {"business": 30, "company": 20, "event": 15, "financial": 15, "source": 10, "freshness": 10}
PRIORITIES = ("critical", "high", "medium", "low")


@dataclass(frozen=True)
class NewsIntelligenceConfig:
    enabled: bool = True
    keep_days: int = 3
    alert_min_priority: str = "medium"
    alert_min_relevance: int = 50
    alert_max_age_hours: float = 6
    show_min_relevance: int = 35
    max_stocks: int = 10
    critical_value_cr: float = 1000
    high_value_cr: float = 250
    group_hours: float = 48
    confirm_seconds: float = 30
    confirm_min_move_pct: float = 0.5
    confirm_min_rvol: float = 1.5
    read_policy: str = "manual"
    icon_place: str = "header"
    relevance_weights: dict = field(default_factory=lambda: dict(WEIGHTS))

    @classmethod
    def from_cfg(cls, cfg) -> "NewsIntelligenceConfig":
        kw = {f.name: getattr(cfg, "NEWS_" + f.name.upper()) for f in fields(cls) if hasattr(cfg, "NEWS_" + f.name.upper())}
        w = {k: float((kw.get("relevance_weights") or WEIGHTS).get(k, 0)) for k in WEIGHTS}
        kw["relevance_weights"] = w if sum(w.values()) > 0 else dict(WEIGHTS)
        return cls(**kw)
