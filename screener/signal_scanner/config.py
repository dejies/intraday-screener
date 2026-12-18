"""IntradayScannerConfig: one immutable snapshot of the SIGNAL_SCANNER_* settings.

The values live in config.py (defaults) and data/settings.json (Settings → Signal scanner, or the scanner
window), like every other setting. The scanner takes a fresh snapshot whenever settings change: thresholds apply
from the next check, while a change of the universe, the timeframes or the history fetch restarts the scanner
(only the scanner - never the app).
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields

PATTERNS_BULLISH = ("Bullish Engulfing", "Hammer", "Morning Star", "Three White Soldiers", "Piercing Line",
                    "Bullish Marubozu", "Tweezer Bottom")
PATTERNS_BEARISH = ("Bearish Engulfing", "Shooting Star", "Evening Star", "Three Black Crows", "Dark Cloud Cover",
                    "Bearish Marubozu", "Tweezer Top")
PATTERNS_OTHER = ("Inside Bar", "Doji")
ALL_PATTERNS = PATTERNS_BULLISH + PATTERNS_BEARISH + PATTERNS_OTHER
TIMEFRAMES = (5, 15, 30, 60)
RS_PERIODS = ("60m", "day", "5d")
RS_CHOICES = RS_PERIODS + ("all",)
WEIGHT_KEYS = ("pattern", "rvol", "macd", "rsi", "adx", "vwap", "ema", "rs_nifty", "rs_sector")
DEFAULT_WEIGHTS = {"pattern": 15, "rvol": 15, "macd": 10, "rsi": 10, "adx": 10, "vwap": 10, "ema": 10,
                   "rs_nifty": 10, "rs_sector": 10}
DEFAULT_TOLERANCES = {"doji_body": 0.10, "small_body": 0.30, "star_body": 0.50, "long_body": 1.0,
                      "long_body_range": 0.60, "shadow_ratio": 2.0, "opposite_shadow": 0.15, "marubozu_shadow": 0.05,
                      "soldier_body": 0.50, "soldier_shadow": 0.30, "tweezer_pct": 0.10, "trend_bars": 5, "avg_bars": 10,
                      "inside_confirm_bars": 2}
# Changing one of these rebuilds the scanner's state (universe, candle caches): the scanner restarts itself.
STRUCTURAL = ("universe", "timeframes", "fetch_history")


@dataclass(frozen=True)
class IntradayScannerConfig:
    enabled: bool = False
    universe: tuple = ("NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250")
    max_price: float = 1000.0
    timeframes: tuple = (60,)
    patterns: tuple = ALL_PATTERNS
    pattern_lookback: int = 1
    pattern_trend: bool = True
    tolerances: dict = field(default_factory=lambda: dict(DEFAULT_TOLERANCES))
    rvol_min: float = 2.5
    rvol_mode: str = "candle"
    macd_mode: str = "signal"
    macd_cross_bars: int = 3
    rsi_level: float = 50.0
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    adx_min: float = 20.0
    adx_strong: float = 25.0
    vwap_required: bool = True
    vwap_buffer_pct: float = 0.0
    ema_mode: str = "optional"
    ema_require_200: bool = False
    rs_period: str = "day"
    rs_nifty_min: float = 0.0
    rs_sector_min: float = 0.0
    rs_sector_required: bool = True
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    partial_credit: float = 0.5
    strong_score: int = 80
    moderate_score: int = 65
    min_score: int = 0
    refresh_seconds: float = 5.0
    fetch_history: bool = False
    # shared settings the scanner reads (the screener's own indicator periods: one definition of each indicator)
    rvol_lookback_sessions: int = 20
    rvol_min_sessions: int = 10
    settle_seconds: float = 5.0

    @classmethod
    def from_cfg(cls, cfg) -> "IntradayScannerConfig":
        g = lambda name, default: getattr(cfg, name, default)  # noqa: E731
        tol = dict(DEFAULT_TOLERANCES)
        tol.update(g("SIGNAL_SCANNER_PATTERN_TOLERANCES", {}) or {})
        weights = dict(DEFAULT_WEIGHTS)
        weights.update(g("SIGNAL_SCANNER_WEIGHTS", {}) or {})
        tfs = tuple(sorted({int(t) for t in (g("SIGNAL_SCANNER_TIMEFRAMES", (60,)) or (60,)) if int(t) in TIMEFRAMES}))
        known = set(ALL_PATTERNS)
        return cls(
            enabled=bool(g("SIGNAL_SCANNER_ENABLED", False)),
            universe=tuple(g("SIGNAL_SCANNER_UNIVERSE", cls.universe) or ()),
            max_price=float(g("SIGNAL_SCANNER_MAX_PRICE", 1000.0) or 0.0),
            timeframes=tfs or (60,),
            patterns=tuple(p for p in ALL_PATTERNS if p in set(g("SIGNAL_SCANNER_PATTERNS", ALL_PATTERNS)) & known),
            pattern_lookback=max(1, int(g("SIGNAL_SCANNER_PATTERN_LOOKBACK", 1))),
            pattern_trend=bool(g("SIGNAL_SCANNER_PATTERN_TREND", True)),
            tolerances=tol,
            rvol_min=float(g("SIGNAL_SCANNER_RVOL_MIN", 2.5)),
            rvol_mode=str(g("SIGNAL_SCANNER_RVOL_MODE", "candle")),
            macd_mode=str(g("SIGNAL_SCANNER_MACD_MODE", "signal")),
            macd_cross_bars=max(1, int(g("SIGNAL_SCANNER_MACD_CROSS_BARS", 3))),
            rsi_level=float(g("SIGNAL_SCANNER_RSI_LEVEL", 50.0)),
            rsi_overbought=float(g("SIGNAL_SCANNER_RSI_OVERBOUGHT", 70.0)),
            rsi_oversold=float(g("SIGNAL_SCANNER_RSI_OVERSOLD", 30.0)),
            adx_min=float(g("SIGNAL_SCANNER_ADX_MIN", 20.0)),
            adx_strong=float(g("SIGNAL_SCANNER_ADX_STRONG", 25.0)),
            vwap_required=bool(g("SIGNAL_SCANNER_VWAP_REQUIRED", True)),
            vwap_buffer_pct=float(g("SIGNAL_SCANNER_VWAP_BUFFER_PCT", 0.0)),
            ema_mode=str(g("SIGNAL_SCANNER_EMA_MODE", "optional")),
            ema_require_200=bool(g("SIGNAL_SCANNER_EMA_REQUIRE_200", False)),
            rs_period=str(g("SIGNAL_SCANNER_RS_PERIOD", "day")),
            rs_nifty_min=float(g("SIGNAL_SCANNER_RS_NIFTY_MIN", 0.0)),
            rs_sector_min=float(g("SIGNAL_SCANNER_RS_SECTOR_MIN", 0.0)),
            rs_sector_required=bool(g("SIGNAL_SCANNER_RS_SECTOR_REQUIRED", True)),
            weights=weights,
            partial_credit=min(1.0, max(0.0, float(g("SIGNAL_SCANNER_PARTIAL_CREDIT", 0.5)))),
            strong_score=int(g("SIGNAL_SCANNER_STRONG_SCORE", 80)),
            moderate_score=int(g("SIGNAL_SCANNER_MODERATE_SCORE", 65)),
            min_score=int(g("SIGNAL_SCANNER_MIN_SCORE", 0)),
            refresh_seconds=max(1.0, float(g("SIGNAL_SCANNER_REFRESH_SECONDS", 5))),
            fetch_history=bool(g("SIGNAL_SCANNER_FETCH_HISTORY", False)),
            rvol_lookback_sessions=int(g("RVOL_LOOKBACK_SESSIONS", 20)),
            rvol_min_sessions=int(g("RVOL_MIN_SESSIONS", 10)),
            settle_seconds=float(g("DEEP_SETTLE_SECONDS", 5)),
        )

    def changed(self, other: "IntradayScannerConfig") -> set[str]:
        return {f.name for f in fields(self) if getattr(self, f.name) != getattr(other, f.name)}

    def needs_restart(self, other: "IntradayScannerConfig") -> bool:
        return bool(self.changed(other) & set(STRUCTURAL))

    def public(self) -> dict:
        """What the window shows and lets you change."""
        return {"universe": list(self.universe), "max_price": self.max_price, "timeframes": list(self.timeframes),
                "patterns": list(self.patterns), "rvol_min": self.rvol_min, "rvol_mode": self.rvol_mode,
                "macd_mode": self.macd_mode, "rsi_level": self.rsi_level, "adx_min": self.adx_min,
                "adx_strong": self.adx_strong, "vwap_required": self.vwap_required, "ema_mode": self.ema_mode,
                "rs_period": self.rs_period, "rs_sector_required": self.rs_sector_required,
                "min_score": self.min_score, "strong_score": self.strong_score, "moderate_score": self.moderate_score,
                "fetch_history": self.fetch_history, "all_patterns": list(ALL_PATTERNS),
                "all_timeframes": list(TIMEFRAMES)}
