# Stop-loss and target levels

Suggested entry, stop-loss and target prices for the stocks in the dashboard tables. Mechanical rules for learning: not
advice, not a forecast, and never an order. The multiples and weights are starting values, not tested for profitability.

## Switching it on

Tick **Enable Automatic Stop-Loss / Target Price Identification** above the stock tables, or set it in *Settings →
Stop-loss and target levels*. It is saved, so it starts with the app next time. Everything applies while the app runs.

OFF stops its worker and nothing else (no reconnect, no restart). The last levels stay in the table, greyed and marked
inactive, until the app restarts.

## What it uses

- **Stocks and direction:** BUY for a strategy candidate (the strategies are long only); otherwise the vote bias, bullish =
  BUY and bearish = SELL. Neutral and filtered stocks get no levels.
- **Candles:** completed 5-min candles (or 15), from the database and the live feed, through the signal scanner's
  `CandleSource`. The forming candle is never used. **No Dhan requests.**
- **Indicators:** `screener/indicators.py`, the functions behind the tables and the chart. The day, opening-range,
  previous-day and pivot levels and VWAP are the table's own.
- **Entry** = the current price. Levels are recalculated when a candle completes, a setting changes, or the price moves
  0.1 ATR; only changed cells are redrawn.
- **Price steps:** each stock's tick from Dhan's instrument list, or NSE's bands (₹0.01 below 250, 0.05 below 1,000, 0.10
  below 5,000, 0.50 below 10,000, 1 below 20,000, else 5). Stops round away from the entry.

## Stop-loss methods

*Buffer* = 0.25 × ATR, or a % of the price. A SELL is the mirror image.

| Method | Stop (BUY) | Not used when |
|---|---|---|
| Swing High / Low | last confirmed swing low − buffer. Confirmed = 3 completed candles on each side, after a move of 0.5 ATR | none, broken since, or above the entry |
| VWAP | VWAP − buffer | price below it, more than 2.5 ATR away, or VWAP moving against the trade |
| EMA | the best of EMA 9 / 20 / 50 − buffer: rising, close, holding 70% of the last 10 closes | none qualifies |
| ATR | entry − 1.5 × ATR (14); multiplier 0.5–4 | — |
| Breakout Candle | low of the candle that closed above the 12 before it − buffer | older than 12 candles, over 3 or under 0.5 ATR tall, weak close, or the break failed |

Every stop must also be at least 0.5 ATR and at most 2% away.

## Target methods

| Method | Target (BUY) |
|---|---|
| Support / Resistance | 0.1 ATR before the next significant resistance (strength 0.4 or more) |
| Fibonacci Extension | 1.272, 1.618 and 2.0 × the last confirmed leg (at least 2 ATR), from its start |
| Risk-Reward | entry + risk × ratio (1, 1.5, 2, 2.5, 3 or 4) |
| Chart Pattern | the measured move of a rectangle, triangle (also ascending / descending), flag, double bottom / top or (inverse) head and shoulders, only after a completed close beyond it that still holds |

Targets must be 1–12 ATR away. **Level strength** (0–1): previous-day and day extremes 0.75, opening range 0.5, pivot / R1 /
S1 0.45, R2 / S2 0.4, one swing 0.35. Levels within 0.25 ATR of each other add up (three swings = 0.73). From 0.7 a level is
**major** and may not stand before a target, unless the price is testing it right now (within 0.3 ATR).

## Intraday rules

The levels are for trades opened and closed the same day.

- **No new trade after 14:45** (`RISK_LAST_ENTRY`): every setup is Invalid from then on.
- **Square-off by 15:15** (`RISK_EXIT_TIME`): a trade still marked as entered shows *Square off*. The app doesn't close anything;
  brokers close intraday positions themselves, usually around 15:15-15:20, some for a fee.
- **Targets need time:** a target may be at most 2 × √(candles left until the square-off) ATR away, and never more than 12.
  About 12 ATR until 12:15, 9.2 at 13:30 and 4.9 at 14:45 on 5-min candles. A rule of thumb, not a measured probability.
- Entered trades are forgotten the next day. On a day with other hours both times keep their distance from the close.

## Automatic selection

Every stop is paired with every target. Pairs below the minimum RRR or blocked by a major level are dropped; the rest score

    stop weight × stop fit + target weight × target fit

    stop fit   = 60% quality of the structure + 25% distance suits the volatility + 15% other methods agree
    target fit = 60% quality of the structure + 25% risk : reward               + 15% other methods agree

Weights: Swing 30, ATR 25, VWAP 20, EMA 15, Breakout 10; Support / Resistance 35, Risk-Reward 30, Fibonacci 20, Chart
Pattern 15 (0 = never used). The result is always one of the real levels. Target 2 is the next clear target, if there is one.

## Confidence

Points for: stop methods that found a valid stop (12), methods agreeing (15), swing reliability (12), volatility (11), VWAP (10),
EMA trend (10), support / resistance near the levels (12), chart pattern (5), RRR (13). What can't be measured is left out of
the total; with under 60 measurable points there is no score. High 85+, Good 70+, Moderate 50+, Low below.
**It says how well the levels are supported, not how likely a profit is.**

## Entered trades

**✓** freezes a Valid stock's levels for the day (kept in `data/risk_trades.json`, so a restart remembers them). The stop never
moves away from the price; with *let the stop follow the price* on it may move closer. **×** forgets the trade. Neither
button touches a real position.

## Examples

**BUY**, entry 300.50, ATR 1.20, last swing low 298.60, Swing + Risk-Reward 1:2:
stop 298.60 − 0.30 = **298.30**; risk 2.20; target 300.50 + 2 × 2.20 = **304.90**.

**SELL**, entry 850.00, ATR 2.00, ATR 1.5 × + Risk-Reward 1:2.5:
stop 850 + 3 = **853.00**; risk 3.00; target 850 − 2.5 × 3 = **842.50**.

(Both are checked in `tests/test_risk_automatic_selection.py`.)

## Settings (`config.py`, or the Settings page)

| Setting | Default | |
|---|---|---|
| `RISK_ENABLED` | False | ON / OFF |
| `RISK_STOP_METHOD`, `RISK_TARGET_METHOD` | auto | or one method |
| `RISK_RRR`, `RISK_MIN_RRR` | 2, 2 | the Risk-Reward target; the minimum for every method. A ratio below the minimum makes every Risk-Reward setup Invalid |
| `RISK_TIMEFRAME` | 5 | candle size (5 or 15 min) |
| `RISK_BUFFER_MODE`, `_ATR`, `_PCT` | atr, 0.25, 0.10 | room beyond a level |
| `RISK_SWING_LEFT`, `_RIGHT`, `_MIN_ATR` | 3, 3, 0.5 | swing detection |
| `RISK_VWAP_MAX_ATR`, `RISK_EMA_PERIODS` | 2.5, 9 / 20 / 50 | |
| `RISK_ATR_PERIOD`, `RISK_ATR_MULT` | 14, 1.5 | |
| `RISK_BREAKOUT_BARS`, `_MAX_AGE` | 12, 12 | breakout candle (the age also applies to chart patterns) |
| `RISK_MIN_SL_ATR`, `RISK_MAX_SL_PCT` | 0.5, 2.0 | stop distance |
| `RISK_MIN_TARGET_ATR`, `RISK_MAX_TARGET_ATR` | 1, 12 | target distance |
| `RISK_MAJOR_LEVEL` | 0.7 | raise it to 0.8 to let targets pass a lone day or previous-day extreme |
| `RISK_MAX_STALE_CANDLES` | 2 | later than this = Pending |
| `RISK_LAST_ENTRY`, `RISK_EXIT_TIME` | 14:45, 15:15 | see Intraday rules |
| `RISK_NET_COSTS` | False | also show the RRR after costs (`BACKTEST["costs"]`); for information only |
| `RISK_TRAIL_STOP` | False | entered trades |
| `RISK_REFRESH_SECONDS` | 5 | |
| `RISK_STOP_WEIGHTS`, `RISK_TARGET_WEIGHTS` | above | Automatic |

## API

`GET /api/risk?since=REV` (changed rows), `GET /api/risk/status`, `POST /api/risk/enable | disable | restart | refresh`,
`POST /api/risk/config {"changes": {...}}`, `POST /api/risk/entered {"symbol", "price"?}`, `POST /api/risk/exited {"symbol"}`.

## Code

    screener/risk_management/
        plugin.py, api.py      lifecycle (the signal scanner's controller) and routes
        config/                RiskManagementConfig: one immutable snapshot per cycle
        models/                sides, candidates, TradeLevels, tick rounding, RRR
        analysis/              swings, levels, chart patterns, the per-candle MarketStructure
        stop_loss/, target/    one strategy per method + a factory; a new method = a class and a registration
        engine/                running the strategies, validation, automatic selection, confidence
        services/              the worker, tick sizes, entered trades

Threads: one worker does all calculations. Other threads only hand it a new config or read published rows, under one lock.
A result calculated while the settings changed is dropped and recalculated.
