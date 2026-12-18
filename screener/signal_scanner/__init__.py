"""Intraday signal scanner: a plugin that can be switched on and off while the app runs.

Candlestick patterns on completed candles, confirmed by RVOL, MACD, RSI, ADX / DI, VWAP, EMA alignment and
relative strength against NIFTY 50 and the stock's sector, for the stocks of the chosen NSE indices under a
maximum price. Results go to the dashboard's floating "Intraday signals" window (static/js/scanner.js).

It only *reads* the screener's shared services - the live feed (through the engine), the engine's rows (price,
VWAP, relative strength), the candle database and the indicator functions - and never stops or changes them:
switching it off stops only its own worker. See docs/intraday-signal-scanner.md for every rule.

    plugin = IntradayScannerPlugin(engine, cfg)        # app.py; starts DISABLED
    plugin.enable() / disable() / start() / stop() / restart() / get_status()
"""
from .controller import IntradayScannerController, State
from .plugin import IntradayScannerPlugin

__all__ = ["IntradayScannerPlugin", "IntradayScannerController", "State"]
