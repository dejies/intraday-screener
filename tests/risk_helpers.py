"""Builders for the stop-loss / target level tests: candles along a path, and hand-made market structures."""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from screener.risk_management.analysis import Level, MarketStructure, Swing, TradeContext, build_structure
from screener.risk_management.analysis.structure import EmaState
from screener.risk_management.config import RiskManagementConfig
from screener.risk_management.models import Side

DAY, PREV = date(2026, 12, 18), date(2026, 12, 17)


def index(n, day=DAY, start="09:15"):
    return pd.date_range(f"{day} {start}", periods=n, freq="5min")


def path(*points, wick=0.1):
    """Candles through (candle number, price) points, straight lines between them; each opens at the last close."""
    x, y = zip(*points)
    c = np.interp(np.arange(x[-1] + 1), x, y)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + wick, "low": np.minimum(o, c) - wick, "close": c,
                         "volume": 1000.0})


def session(df, day=DAY):
    return df.set_axis(index(len(df), day))


def yesterday(price=100.0, wiggle=0.5):
    """A quiet previous session around `price`: warms the ATR and the EMAs up."""
    c = price + wiggle * np.sin(np.arange(75) / 3)
    o = np.r_[c[0], c[:-1]]
    return session(pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.2, "low": np.minimum(o, c) - 0.2, "close": c,
                                 "volume": 1000.0}), PREV)


def built(today, row=None, prev=None, **cfg):
    c = RiskManagementConfig(**cfg)
    df = pd.concat([yesterday() if prev is None else prev, session(today)])
    s, why = build_structure(df, row or {}, c)
    assert s is not None, why
    return s


def made(close=None, atr=1.0, swings=(), levels=(), emas=(), vwap=None, vwap_slope=0.1, patterns=(), breaks=None,
         atr_ratio=1.0, high=None, low=None, **over):
    """A MarketStructure with exactly these measurements (100 as the price, ATR 1 by default)."""
    c = np.asarray(close if close is not None else np.full(40, 100.0), dtype=float)
    base = dict(as_of=pd.Timestamp(f"{DAY} 12:00"), open=c - 0.1, high=c + 0.3 if high is None else np.asarray(high, float),
                low=c - 0.3 if low is None else np.asarray(low, float), close=c, volume=np.full(len(c), 1000.0),
                atr_series=np.full(len(c), atr), today=0, atr=atr, atr_ratio=atr_ratio, vwap=vwap,
                vwap_slope_atr=None if vwap is None else vwap_slope,
                emas=tuple(EmaState(*e) for e in emas),
                swings=tuple(Swing(k, i, p, i + 3, st) for k, i, p, st in swings),
                levels=tuple(Level(*x) for x in levels), patterns=tuple(patterns), breaks=breaks or {})
    return MarketStructure(**{**base, **over})


def ctx(s, side=Side.BUY, entry=100.0, tick=0.05, **cfg):
    return TradeContext("TEST", side, entry, tick, s, RiskManagementConfig(**cfg))
