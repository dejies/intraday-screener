# Trade setups: architecture audit and progress

## Phase 1: audit (28-Dec-2026)

The app is a FastAPI web dashboard, not PySide6; its "GUI thread" is the browser. "MarketDataStore" is the live engine
(`screener/live_engine.py`: rows, prices, feed bars) with the candle database.

**Data flow:** Dhan WebSocket -> `live_feed.py` (ticks -> 1-min bars, no trading logic) -> `live_engine.py` (rows every ~2 s; full
scan of 5-min candles after each close) -> `push.py` -> page. Candles over REST go through `cache.py` into SQLite.

| Needed | Exists | Decision |
|---|---|---|
| 1-min candles | `live_feed.MinuteBarBuilder`, last 120 per stock | reuse |
| 5- and 15-min candles, completed only, coverage-checked | `signal_scanner/candles.py` CandleSource | reuse |
| EMA, RSI, MACD, ADX / DI, ATR, VWAP | `indicators.py` | reuse; no second formula |
| RVOL vs the same time of day, 20 sessions | `indicators.slot_baseline`; day RVOL and 1-min Bar RVOL in the rows | reuse |
| Relative strength vs Nifty / sector | `relative_strength.py` (5m ... day) in the rows | reuse |
| Candlestick patterns, confirmed swings, tick sizes | `signal_scanner/patterns.py`, `risk_management/analysis/swings.py`, `ticks.py` | reuse |
| Entry cut-off and square-off | `intraday_window.py` | reuse |
| Costs, performance figures | `backtest.py` charges, summarise, breakdown | reuse |
| Worker lifecycle, settings applied live, incremental table | scanner controller, `settings.py`, `app.js` renderTable | reuse |
| Three strategies with entry triggers | the existing strategies only list stocks | **new** |
| Entry engine, trade lifecycle, partial exits, recovery | - | **new** |
| Tables | `strategy_config` holds other data | **new:** trading_signals, trade_records, trade_state_history, view strategy_performance |

**Gaps found**
- Only a few days of 1-min history are stored, so past sessions are simulated on 5-min candles where 1-min ones are missing (the
  same rules, stricter assumptions inside a candle).
- Existing `strategies.py`, the risk levels and the chart calculator stay as they are; this module is separate.


## Phases 2 to 8 (28-Dec-2026)

| Phase | New | Tests |
|---|---|---|
| 2 Timeframes | `timeframes.py` | alignment, completed candles only, no later data, same-time RVOL, DI direction |
| 3 Strategies | `strategies/`, `config.py`, `SETUPS_*` settings | each strategy LONG and SHORT, near misses, switched off, no duplicates |
| 4 Entry, risk, lifecycle | `planning.py`, `execution.py`, `lifecycle.py`, `models.py` | trigger, retest, expiry, chase limit, reward : risk, stops, targets, trailing, square-off, transitions |
| 5 Confidence, relative strength | `scoring.py` | direction, missing data, never replaces a condition |
| 6 Dashboard | `static/js/setups.js`, tab in `app.js` / `index.html` / `app.css` | real browser: sorting, selection kept, only changed cells, filters, switches |
| 7 Saving, recovery | `repository.py`, `service.py`, `plugin.py`, `api.py`, schema v14 | saved steps, older database, restart the same and the next day, stale prices, one failing stock |
| 8 Backtest | `backtest.py`, `backtest_setups.py` | same rules as live, no look-ahead, 1-min preferred, costs |

**Changed files, and why:** `app.py` (create, route, stop the plugin), `config.py` and `screener/settings.py` (defaults, Settings group), `screener/store.py` (tables),
`static/index.html`, `static/js/app.js`, `static/css/app.css` (the tab), `README.md`. Nothing existing was removed.

**Different from the request**
- Web page instead of PySide6. Settings stay in the existing settings file, so there is no `strategy_configurations` table; the trigger is part of `trading_signals`, so no `entry_triggers`.
- `strategy_performance` is a view, always up to date with the trades.
- Setups only being watched aren't saved (about 700 at a time over all stocks); once a signal comes, their earlier steps are saved with it.
- Rejections are kept in memory for the last candle (*Why isn't it listed?*) and logged at DEBUG level; rejected signals are saved with their reason.
- 1-min RVOL is the volume against the 20 minutes before, used only when an entry volume is set (off by default). The day's cumulative RVOL is in the screener's own tables.
- "ADX / DI deteriorate materially" before an entry is read as the DI lines crossing against the trade; a falling ADX alone doesn't cancel.

**Open:** a first live session; a longer 1-min history for a finer backtest.
