"""SignalScoringService: 0-100 from configurable weights (SIGNAL_SCANNER_WEIGHTS).

    score = 100 x (sum of the weights of the conditions that pass, x their credit) / (sum of all weights)

Default weights: pattern 15, RVOL 15, MACD 10, RSI 10, ADX (with +DI / -DI) 10, VWAP 10, EMA alignment 10,
RS vs Nifty 10, RS vs sector 10 = 100. Each condition counts once, so correlated readings can't stack up: a fresh
MACD cross earns nothing extra over MACD above its signal, several patterns on one candle count as one, and RS
earns its points once whether one period or three are checked. A condition passing outside its preferred range
(RSI above 70 / below 30, ADX between 20 and 25) earns SIGNAL_SCANNER_PARTIAL_CREDIT of its weight. Missing data
earns nothing.

Bands: Strong from SIGNAL_SCANNER_STRONG_SCORE (80), Moderate from SIGNAL_SCANNER_MODERATE_SCORE (65), else Weak.
The score never overrides a failed mandatory condition: only a confirmed signal reaches the Confirmed tabs, and
with the default weights a confirmed signal scores at least 80.
"""
from __future__ import annotations

from .config import WEIGHT_KEYS, IntradayScannerConfig
from .qualification import Qualification


class SignalScoringService:
    def __init__(self, scfg: IntradayScannerConfig):
        self.scfg = scfg
        self.weights = {k: max(0.0, float(scfg.weights.get(k, 0) or 0)) for k in WEIGHT_KEYS}
        self.total = sum(self.weights.values())

    def score(self, q: Qualification) -> int:
        if self.total <= 0:
            return 0
        earned = 0.0
        by = {c.key: c for c in q.conditions}
        for c in q.conditions:
            if c.weight and c.passed is True:
                credit = c.credit
                if c.key == "adx" and by.get("di") is not None and by["di"].passed is not True:
                    credit = 0.0                         # ADX earns its points with the DI direction only
                earned += self.weights.get(c.weight, 0.0) * credit
        return int(round(100 * earned / self.total))

    def category(self, score: int) -> str:
        if score >= self.scfg.strong_score:
            return "Strong"
        if score >= self.scfg.moderate_score:
            return "Moderate"
        return "Weak"
