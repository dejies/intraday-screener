# Intraday signal scanner

A plugin of the screener (`screener/signal_scanner/`) that checks the stocks of chosen NSE indices for a
**candlestick pattern on a completed candle that the momentum, trend, volume and relative-strength readings agree
with**, and lists them in its own window. It is a learning tool: the rules are mechanical, the lists are not
predictions, and it never places an order.

- **📡 Signals** in the dashboard header: the ON / OFF switch, Start, Stop, Restart, *Open scanner window* and the
  status (<kbd>I</kbd> opens and closes the window).
- **Settings → Signal scanner**: every threshold below. All apply while the app runs.
- OFF by default. When it is OFF it holds no thread, no cache and no results; the rest of the dashboard is the same
  with the scanner ON, OFF, stopped, failed or absent.

## Lifecycle

```
DISABLED ──enable / start──► INITIALIZING ──(stock lists loaded)──► RUNNING
    ▲                             │                                    │
    │                             └──── an exception ─────► ERROR ◄────┘   (Start or Restart retries)
    └─────── disable ◄── STOPPING ◄──── stop / restart ────────────────────┴──► STOPPED (still ON)
```

| Call | What it does |
|---|---|
| `enable()` | ON (saved as `SIGNAL_SCANNER_ENABLED` in `data/settings.json`, so it starts with the app next time) and start |
| `disable()` | stop, release the worker, its caches and results; OFF is saved. Saved records stay |
| `start()` | run the worker; on a scanner that is OFF this switches it ON first |
| `stop()` | end the worker; stays ON, the last results stay visible (marked *Stopped*) |
| `restart()` | stop + start with a fresh service: the way out of ERROR |
| `get_status()` | state, ON / OFF, last check, the universe, the candles checked, errors |

Every call is thread-safe and idempotent: repeating one is a no-op, and there is never more than one worker
(thread name `signal-scanner`). An exception inside the worker is logged with its traceback, the state becomes
ERROR with the message, and only the scanner stops. A worker that doesn't end within 15 s is detached and can no
longer change the state.

## Data, and Dhan requests

**No extra Dhan requests by default.** The scanner reads what the screener already has:

- **History** (earlier sessions): the 5-min candles in `data/market.sqlite` (the nightly backfill and the screener's
  own refreshes).
- **Today**: the 5-min candles the screener's full scan stores, plus the live feed's 1-min bars.
- **Live values**: LTP, change %, VWAP (the exchange's average traded price in all-NSE mode), sector, and the
  60-minute and day returns from the screener's rows.

`SIGNAL_SCANNER_FETCH_HISTORY = True` fills a missing history once per stock and day through the cached client,
on the *background* share of the request budget (like the nightly backfill), asking only for ranges the coverage
table doesn't have.

### Completed candles only

Candles are anchored at the session open and cut at the close (from `nse_holidays.csv` for special sessions):
60 min = 09:15, 10:15, …, 14:15 and 15:15–15:30. A candle of today counts only when

1. it has ended (`end ≤ now`), and
2. its whole span lies in the data's coverage: the database from the open to its last fetch minus
   `DEEP_SETTLE_SECONDS` (whole 5-min candles), and the feed from its first bar to its last *completed* bar.

Anything else is a gap, never a guess (a candle built from half its minutes would fake its open, high or low).
A gap also breaks multi-candle patterns (`follows`: candle *i* must be the session slot right after candle *i−1*).
Completed candles of today are kept once built, because the feed holds only about two hours of 1-min bars.

Each check evaluates, per timeframe, the **latest completed candle**:
`last_complete_start(now, tf, settle)`. A stock whose data doesn't cover that candle yet is retried after
15 s, doubling to at most 120 s; *Refresh* retries everyone at once.

## Stock universe

The constituents of `SIGNAL_SCANNER_UNIVERSE` (default NIFTY 500, NIFTY MIDCAP 150 and NIFTY SMALLCAP 250) from
NSE Indices' official CSV files (`niftyindices.com/IndexConstituent/…`), refreshed once a day into `data/sources/`
by the same downloader as the daily stock-list update (honest User-Agent; a failed download falls back to the last
saved copy, and the status says how old it is). Nothing is hard-coded.

A symbol is scanned when it is in at least one chosen index (duplicates removed: MIDCAP 150 and SMALLCAP 250 are
inside NIFTY 500), has a Dhan security ID in the screener's instrument list, and trades in an intraday series (EQ).
The price limit (`SIGNAL_SCANNER_MAX_PRICE`, ₹1000; 0 = none) is applied live each check: `0 < LTP < limit`. An
unknown price never passes.

## Candlestick patterns

Notation for candle *t*: O, H, L, C; range = H − L; body = |C − O|; top = max(O, C); bottom = min(O, C);
upper shadow = H − top; lower shadow = bottom − L; mid = (O + C) / 2.
avg_body(t) = the mean body of the `avg_bars` candles **before** t.

- **long body**: body ≥ `long_body` × avg_body and body ≥ `long_body_range` × range
- **small body**: body ≤ `small_body` × range
- **doji**: range > 0 and body ≤ `doji_body` × range
- **prior move** (reversal patterns, with `SIGNAL_SCANNER_PATTERN_TREND`): for a pattern starting at candle *f*,
  *down before* = C(f−1) < C(f−1−`trend_bars`), *up before* the opposite.

| Pattern | Direction | Rule |
|---|---|---|
| Hammer | bullish | not doji; lower ≥ `shadow_ratio` × body; upper ≤ `opposite_shadow` × range; down before |
| Shooting Star | bearish | not doji; upper ≥ `shadow_ratio` × body; lower ≤ `opposite_shadow` × range; up before |
| Bullish Marubozu | bullish | C > O, long body, both shadows ≤ `marubozu_shadow` × range |
| Bearish Marubozu | bearish | C < O, long body, both shadows ≤ `marubozu_shadow` × range |
| Doji | neutral | doji: indecision, never a signal on its own |
| Bullish Engulfing | bullish | t−1 bearish, t bullish, O(t) ≤ C(t−1), C(t) ≥ O(t−1), body(t) > body(t−1); down before t−1 |
| Bearish Engulfing | bearish | the mirror image; up before t−1 |
| Piercing Line | bullish | t−1 bearish with a long body; t bullish, O(t) ≤ C(t−1), mid(t−1) < C(t) < O(t−1); down before |
| Dark Cloud Cover | bearish | t−1 bullish with a long body; t bearish, O(t) ≥ C(t−1), O(t−1) < C(t) < mid(t−1); up before |
| Tweezer Bottom | bullish | t−1 bearish, t bullish, \|L(t) − L(t−1)\| ≤ `tweezer_pct` % of C(t−1); down before t−1 |
| Tweezer Top | bearish | t−1 bullish, t bearish, \|H(t) − H(t−1)\| ≤ `tweezer_pct` % of C(t−1); up before t−1 |
| Morning Star | bullish | t−2 bearish, long body; t−1 small body ≤ `star_body` × body(t−2), its bottom ≤ C(t−2) and its top < mid(t−2); t bullish closing above mid(t−2); down before t−2 |
| Evening Star | bearish | the mirror image; up before t−2 |
| Three White Soldiers | bullish | three bullish candles, each body ≥ `soldier_body` × range and upper ≤ `soldier_shadow` × range, each close above the previous, each open inside the previous body |
| Three Black Crows | bearish | the mirror image (small lower shadows, falling closes) |
| Inside Bar | neutral | H(t) ≤ H(t−1), L(t) ≥ L(t−1), not both equal; t−1 is the *mother*, its high and low the levels |
| ↳ Inside Bar Breakout | bullish | the first close above the mother's high within `inside_confirm_bars` candles of the inside bar, every close in between inside the mother's range |
| ↳ Inside Bar Breakdown | bearish | the first close below the mother's low, likewise |

Default tolerances (`SIGNAL_SCANNER_PATTERN_TOLERANCES`): doji_body 0.10, small_body 0.30, star_body 0.50,
long_body 1.0, long_body_range 0.60, shadow_ratio 2.0, opposite_shadow 0.15, marubozu_shadow 0.05,
soldier_body 0.50, soldier_shadow 0.30, tweezer_pct 0.10, trend_bars 5, avg_bars 10, inside_confirm_bars 2.

A pattern must end on one of the last `SIGNAL_SCANNER_PATTERN_LOOKBACK` (1) completed candles. When one candle
completes several patterns, the row shows the strongest (multi-candle first: Morning / Evening Star, Soldiers /
Crows, Engulfing, Piercing / Dark Cloud, Inside Bar break, Tweezer, Hammer / Shooting Star, Marubozu) and lists
the others as *+n*. No rule looks at a candle after the one it reports (tested), so a pattern never repaints.
Every pattern found, neutral ones included, is saved to `candlestick_patterns`.

## Indicators

The candles go through the screener's own indicator engine (`compute_intraday` in `screener/engine.py`, formulas
in `screener/indicators.py`) with the candle size set to the scanner's timeframe, so there is one definition of
each indicator and the periods are the Settings → Indicators ones:

| Reading | Definition |
|---|---|
| MACD | EMA12 − EMA26 of the closes; signal = EMA9 of MACD; histogram = MACD − signal (needs 35 candles) |
| RSI 14 | Wilder's RSI of the closes |
| ADX 14, +DI, −DI | Wilder's DMI (needs 28 candles) |
| EMA 9 / 20 / 50 / 200 | of the closes; alignment *bullish* = 9 > 20 > 50, *bearish* = 9 < 20 < 50, else *mixed*; EMA 200 shown as context (or required with `SIGNAL_SCANNER_EMA_REQUIRE_200`) |
| VWAP | live (the screener's row): Σ(typical price × volume) / Σ volume since the open, or the exchange ATP |
| RVOL, *candle* (default) | volume of the pattern candle ÷ the mean volume of the **same candle** (same start time) over the previous `RVOL_LOOKBACK_SESSIONS` (20) sessions; a session without a candle there counts 0; fewer than `RVOL_MIN_SESSIONS` (10) sessions → no data |
| RVOL, *day* | today's volume to the end of that candle ÷ the mean volume to the same time of day |

Both RVOL measures compare equal windows of the day, so the busy open and close don't distort them.

## Relative strength

For a period *p*: **RS vs Nifty** = stock % return − NIFTY 50 % return; **RS vs sector** = stock % return − sector
% return; **sector RS** = sector % return − NIFTY 50 % return (same start and end time for all).

| Period | From → to |
|---|---|
| 60m | the 5-min grid point an hour ago → live (from the screener) |
| day | the previous close → live (from the screener) |
| 5d | the close five sessions ago (daily candles in the database) → live (computed here) |

The sector is the stock's NSE sector index, or where NSE has none the median of the sector's stocks (at least
`SECTOR_COMPOSITE_MIN_MEMBERS`). **Quadrant** (on the rules' period): Strong / Weak stock (RS vs Nifty > / < 0) ×
Strong / Weak sector (sector RS > / < 0). Lists are sorted by score, then quadrant (Strong / Strong first).
Missing data stays *no data*: never counted as strength.

## Qualification

| # | Bullish | Bearish | Mandatory |
|---|---|---|---|
| 1 | a bullish pattern | a bearish pattern | yes |
| 2 | RVOL ≥ 2.5 | RVOL ≥ 2.5 | yes |
| 3 | MACD > signal (`SIGNAL_SCANNER_MACD_MODE`: or a fresh bullish cross in the last 3 candles, or also MACD > 0) | the mirror image | yes |
| 4 | RSI > 50 | RSI < 50 | yes |
| 5 | ADX ≥ 20 | ADX ≥ 20 | yes |
| 6 | +DI > −DI | −DI > +DI | yes |
| 7 | LTP > VWAP (+ buffer %) | LTP < VWAP (− buffer %) | `SIGNAL_SCANNER_VWAP_REQUIRED` |
| 8 | EMA 9 > 20 > 50 | EMA 9 < 20 < 50 | `SIGNAL_SCANNER_EMA_MODE` (optional by default: points only) |
| 9 | RS vs Nifty > 0 | RS vs Nifty < 0 | yes |
| 10 | RS vs sector > 0 | RS vs sector < 0 | `SIGNAL_SCANNER_RS_SECTOR_REQUIRED` |

- **Confirmed**: every mandatory condition passes.
- **Developing**: the pattern *and* RVOL pass, but another mandatory condition fails or has no data yet; the
  window lists what is still pending (*RSI: 45.0 (needs > 50)*). Not a signal.
- A condition without data is *no data* (`None`): it never passes.
- Indicators come from completed candles; price, VWAP and RS are live and re-checked every
  `SIGNAL_SCANNER_REFRESH_SECONDS`, so a row can move between Confirmed and Developing between candle closes.

## Score

```
score = 100 × Σ (weight × credit of each condition that passes) / Σ weights
```

Weights (`SIGNAL_SCANNER_WEIGHTS`): pattern 15, RVOL 15, MACD 10, RSI 10, ADX 10, VWAP 10, EMA 10, RS Nifty 10,
RS sector 10. ADX earns its points only together with the DI direction. Credit is 1, or
`SIGNAL_SCANNER_PARTIAL_CREDIT` (0.5) outside the preferred range: RSI above 70 / below 30, ADX between 20 and 25.
Each condition counts once, so correlated readings can't stack (several patterns on one candle count as one).

Bands: **Strong** ≥ 80, **Moderate** ≥ 65, else Weak. `SIGNAL_SCANNER_MIN_SCORE` hides rows below it.

> With the default weights a confirmed signal always scores at least 80 (the worst case is EMA mixed −10, RSI
> partial −5, ADX partial −5), so every confirmed signal is *Strong*. The bands separate developing setups, or
> confirmed ones after you lower weights or make conditions optional.

## The window

A floating window (drag by its title bar, double-click it to reset the place). Closing it doesn't stop the
scanner; reopening shows the latest results.

- Its own ON / OFF, Start, Stop, Restart, Refresh, the status and the last check.
- **Candles:** the timeframes scanned (5, 15, 30, 60 min; saved as `SIGNAL_SCANNER_TIMEFRAMES`, restarts only the
  scanner). Filters: symbol, pattern, timeframe.
- Tabs: **Bullish confirmed**, **Bearish confirmed**, **Developing bullish**, **Developing bearish** (with *Still
  pending*), **Signal history** (the saved signals of a session).
- Columns: Symbol, Company Name, LTP, Change %, Pattern, Timeframe (and the candle), RVOL, MACD, RSI, ADX, +DI, −DI,
  VWAP (and the distance), EMA, RS Nifty, RS Sector (hover: all three periods and the quadrant), Score, Signal,
  Timestamp (first seen). Green / red rows by direction.
- Rows are patched in place (new rows added, gone ones removed, only changed cells rewritten), so the selected row
  and the scroll position stay. Click a header to sort (score by default); double-click a row for its chart.
- It asks the server every 2.5 s with the revision it has (`/api/scanner?rev=N`); an unchanged answer is a few bytes.

## Database

Two tables in `data/market.sqlite` (schema v11, created on the next start of the app; nothing else changes):

- `candlestick_patterns` (symbol, pattern_name, direction, timeframe, candle_timestamp, reference_price, detail,
  created_at): every pattern found, unique per (symbol, pattern, timeframe, candle).
- `intraday_signals` (symbol, company_name, direction, pattern_name, timeframe, ltp, rvol, macd, macd_signal, rsi,
  adx, plus_di, minus_di, vwap, ema_alignment, rs_nifty, rs_sector, rs_detail, signal_score, signal_category,
  candle_timestamp, signal_timestamp, session_day, created_at): each confirmed signal once per (symbol, direction,
  timeframe, candle), with its values when it first qualified, saved only while the session is open.

Both are append-only (`INSERT OR IGNORE`): a restart never writes a duplicate, and a signal keeps its first time.

## API

| Route | |
|---|---|
| `GET /api/scanner/status` | the status (the header control) |
| `GET /api/scanner?rev=N` | the four lists; `{"unchanged": true}` while N is current |
| `GET /api/scanner/history?day=&direction=&symbol=&limit=` | saved signals, newest first, and the days with signals |
| `POST /api/scanner/enable \| disable \| start \| stop \| restart \| refresh` | `{}` (JSON) |
| `POST /api/scanner/config` | `{"changes": {"SIGNAL_SCANNER_…": …}}`, validated and saved like the Settings page |

## Code

| Module | Class | |
|---|---|---|
| `plugin.py` | `IntradayScannerPlugin` | what app.py creates: lifecycle, settings changes, the views |
| `controller.py` | `IntradayScannerController`, `State` | the state machine and the worker thread |
| `service.py` | `IntradayScannerService`, `MarketData` | the checks; read-only access to the screener |
| `engine.py` | `IntradayScannerEngine`, `RelativeVolumeEngine` | one stock and timeframe → patterns and indicators |
| `patterns.py` | `CandlestickPatternEngine` | the 16 patterns, vectorised |
| `candles.py` | `CandleSource` | completed, coverage-checked candles of any timeframe |
| `relative_strength.py` | `RelativeStrengthEngine` | RS 60m / day / 5d and quadrants |
| `qualification.py` | `SignalQualificationService` | the rule sets |
| `scoring.py` | `SignalScoringService` | the score and bands |
| `repository.py` | `IntradaySignalRepository` | the two tables |
| `universe.py` | | index lists → the stocks to scan |
| `api.py` | | the routes |
| `config.py` | `IntradayScannerConfig` | one immutable snapshot of the settings |
| `static/js/scanner.js` | `window.SignalWindow` | the header control and the window (the spec's IntradaySignalWindow) |

Tests: `tests/test_signal_patterns.py` (every pattern, its negatives, no look-ahead), `tests/test_signal_scanner.py`
(candles, indicators, RVOL, RS, rules, score, tables, universe, settings, the service),
`tests/test_signal_lifecycle.py` (lifecycle, one worker, failures, live settings, the API, and the window in a
headless browser when Chrome / Edge / Chromium is installed).

## Limits

- A rule set, not a forecast: nothing here measures how often these signals worked. The `intraday_signals` table
  exists so that can be studied later (like `history.py watch-report` does for Breakout watch).
- **Reversal patterns rarely confirm.** A Hammer, Engulfing, Piercing Line, Tweezer or Star needs the *opposite*
  move before it (`SIGNAL_SCANNER_PATTERN_TREND`), while MACD, RSI, EMA, the DI lines and RS are trend-following and
  still point the way of that move when the pattern completes. So reversals mostly appear as developing setups
  (the window shows which readings haven't turned yet), and most confirmed signals are continuation patterns:
  Marubozu, Three White Soldiers / Black Crows and Inside Bar breaks. That is the rules working as specified, not
  a fault; switching the trend rule off or making conditions optional changes the balance.
- Patterns on 60-min candles are few per day (6–7 candles a session); 15 min gives more and noisier ones.
- The scanner sees only the stocks the screener follows (it needs their Dhan ID, live price and candles). In
  watchlist (REST) mode that is the watchlist, and today's candles are as fresh as the screener's candle
  refreshes; a stock without today's candles stays *waiting*.
- History shorter than the warm-up (EMA 200 on 60-min candles needs ~39 sessions; RVOL needs 10 past sessions)
  leaves those readings at *no data*: such a stock can be at most a developing setup until the history is there.
