# Stock Discovery: architecture audit and progress

Spec: "NSE Intelligent Stock Discovery & Intraday Opportunity Scanner" (28-Dec-2026). The app is a FastAPI web dashboard, so "PySide6 window" = a web page and
"GUI thread" = the browser. "MarketDataStore" = the live engine's rows and feed bars.

## Phase 1: audit

| Needed | In the app | Decision |
|---|---|---|
| Live prices, volume, 1- and 5-min candles, daily candles, Nifty and sector indices | `live_feed`, `live_engine`, `cache`, `signal_scanner/candles.py` | reuse |
| Day RVOL, same-slot 5-min RVOL, volume spike | row fields `rvol`, `candle_rvol`, `bar_rvol` | reuse |
| Relative strength vs Nifty / sector, 5m-day | row fields `ret`, `vs_sector`; `relative_strength.py` | reuse |
| EMA, RSI, MACD, ADX, DI, VWAP, levels | the rows | reuse |
| Morning Breakout, Pullback, High-Volume Breakout; entry, stop, targets, lifecycle, trading confidence (spec 15-18) | `trade_setups/` | reuse as is; Discovery reads its rows |
| NSE filings with bullish / bearish rules, duplicates folded | `announcements.py` | reuse as a catalyst source |
| Financial news, events, company mapping, certainty | `news_intelligence/` | reuse as a catalyst source |
| NSE download with limits and an honest User-Agent | `announcements.fetch_feed` | reuse |
| Personal watchlist with news | `mywatchlist.py` | **enhance:** notes, tags, alerts, CSV |
| Alerts, settings applied live, plugin start / stop, HTTP | alert centre, `settings.py`, scanner controller | reuse |
| Index lists, market capitalisation | `signal_scanner/universe.py`, table `company_info` | reuse |
| Breakout states incl. false breakouts, both directions, 20-day levels | only upward breaks | **new** |
| Participation, delivery percentage | - | **new** |
| Discovery score, stages, their history | - | **new** |
| Quarterly results | - | **new** |

**Sources checked on 28-Dec-2026**

| Source | Result |
|---|---|
| NSE delivery: `sec_bhavdata_full_DDMMYYYY.csv` (nsearchives) | official daily file, works |
| NSE results: `Integrated_Filing_Financials.xml` (RSS) with XBRL links (nsearchives) | works; the feed holds only the **20 newest** filings |
| NSE results page / its JSON | needs a browser session and is bot-protected: **not used**. The list can be exported there by hand and imported here |
| Old results feed `Financial_Results.xml` | dead (3 old items) |
| Insider-trading feed | stopped in May 2026: not used |
| BSE | no usable feed; companies listed on NSE file there too: **not used** |
| Company investor-relations sites | hundreds of different sites, no feed: **not used** |
| Dhan company data | sector, industry, market cap (already stored). Whether it offers quarterly results couldn't be confirmed |

**Database (v15):** `financial_results`, `financial_queue`, `delivery_daily`, `discovery_events`, `discovery_history`. The watchlist stays in its own file.

## Phases 2 to 12 (28-Dec-2026)

| Phase | What | Tests |
|---|---|---|
| 2 Market data | the existing rows, feed bars, candles; nothing new subscribed | the worker with stored candles, incomplete candles |
| 3 Five signals | `discovery/signals.py`, `catalysts.py`, `delivery.py` | each signal, both directions, missing data, false breaks, a real delivery file |
| 4 Score, stages | `scoring.py` | missing data, news for and against, switches, stage order |
| 5 Saving | schema v15, `repository.py`s | first find kept, best / worst / last, restart |
| 6 Page | `static/discovery.html`, `discovery.js`, `discovery.css` | real browser: rows kept, selection, tabs, switch |
| 7 Results | `financial_results/` | real NSE filings in four formats, feed, retries, import, revisions, latest period |
| 8 Results as news | `metrics.py`, `catalysts.py` | growth rules, one-offs, corrected and late filings, what was known when |
| 9 Watchlist | `mywatchlist.py` (notes, tags, alerts), CSV | saved, validated, no duplicates, safe CSV |
| 10 Alerts | `watch_alerts.py`, alert types `watchlist`, `discovery` | once per change, nothing at start |
| 11 Trading strategies | `trade_setups` rows shown as Entry ready / In a trade | stages; its own tests (spec 44-53) unchanged |
| 12 Validation | `backtest_discovery.py` | no later candle used |

**Changed files, and why:** `app.py` (create, route, stop), `config.py`, `screener/settings.py` (settings), `screener/store.py` (tables), `screener/alerts.py` (two alert types), `screener/mywatchlist.py`
(notes, tags, alerts), `static/index.html` (links), `README.md`, `static/how-to-read.html`. Nothing existing was removed.

**Different from the request:** a web page instead of PySide6; the watchlist stays in its file, extended; the package layout is flatter than suggested; sources that can't be read properly are left out
(table in `docs/stock-discovery.md`). A 20-day high / low and swings use daily candles. Signals are scored every 5 s, not every tick.

**Open:** a live session; NSE's real CSV export; a bank's filing (tested with a made-up one, no real one was in the feed).
