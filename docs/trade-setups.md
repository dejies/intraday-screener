# Trade setups

Finds LONG and SHORT intraday setups on completed 5-minute candles, waits for price to cross an entry trigger, and follows the trade to its
exit. It recommends and records; **it never places an order**. Made for learning: read [what the backtest says](#what-the-backtest-says) first.

## Use it
1. Dashboard → **Trade setups** tab → tick **Find trade setups**. It is OFF until you do, and the choice is saved.
2. Tick the strategies you want. Every threshold is in Settings → *Trade setups*. All changes apply at once, no restart.
3. Click a row for its reasons, confidence parts and timeline. *Why isn't it listed?* explains any stock the scan checked.

| Status | Meaning |
|---|---|
| ○ Watching | the conditions agree, the signal candle isn't there yet (the best 40 are listed) |
| ◔ Pending | signal confirmed; an entry only if price crosses the trigger. *Pending retest*: price jumped too far, waiting for it to come back |
| ● Active | the trigger was crossed; T1 / T2 hit as they come |
| ■ Closed | with the result in R (multiples of the risk) and net % after approximate costs |
| – Expired, Missed, Cancelled | never entered, with the reason |

**Five different prices:** *signal price* (close of the signal candle, not an entry), *planned entry* (the first trigger), *entry trigger* (now; a
retest can replace it), *entry price* (what was payable when it was crossed) and *CMP*.

## Rules
**15 minutes: the trend** (close vs EMA 20, EMA 20 vs 50, DI). **5 minutes: the signal. 1 minute and the live price: the entry and the exits.** A 15-minute
candle counts only once complete. SHORT is the exact mirror of LONG, so only LONG is described.

| | Morning Breakout | Pullback Continuation | High-Volume Breakout |
|---|---|---|---|
| Signals | 09:30-11:30 | 09:45-14:30 | 09:45-14:30 |
| Setup | last 4 candles within 4 ATR, near the day's high | back ≥ 1 ATR to EMA 9, EMA 20 or VWAP | last 6 candles within 3 ATR, near the day's high |
| Signal candle | strong close above that high | reversal pattern, or a strong close above the candle before | as Morning Breakout |
| RVOL (same time of day, 20 sessions) | ≥ 2.0 | ≥ 1.5 | ≥ 2.5 |
| Mandatory | EMA 9 > 20, +DI > −DI, MACD bullish | EMA 20 > 50, +DI > −DI, MACD supportive, above VWAP, 15-min trend, ADX not weakening | as Morning Breakout, above VWAP, stronger than Nifty and its sector |
| Only counts in the confidence | VWAP, ADX > 20 and rising, 15-min trend | ADX > 20 | ADX, 15-min trend |

Missing data never passes a mandatory condition. A stock without a sector index is compared with Nifty only.

- **Trigger:** the signal candle's high + 0.05 ATR (at least one price step).
- **Not entered** when a 5-min candle closes back below the level or −DI crosses above +DI, price reaches the stop first, 15-20 minutes pass, price is more than 0.5 ATR past the
  trigger, reward : risk at the price paid is under 1.5 (to target 2), it is after 14:45, or prices are stale.
- **Retest (breakouts):** price returns to within 0.25 ATR of the level and a 1-min candle turns up from it: that candle's high becomes the trigger.
- **Stop:** below the breakout candle (breakouts) or the pullback's swing low, minus 0.25 ATR; or 1.5 ATR. At least 0.5 ATR, at most 2% away.
- **Targets:** 1, 2 and 3 × the risk from the entry paid. 50% is booked at T1, 30% at T2, the rest at T3. After T1 the stop moves to the entry, then follows EMA 9
  (or swings). It never moves away. Square-off at 15:15.

**Example, LONG:** level 100.60, signal candle high 101.15, low 100.45, close 101.10, ATR 0.40. Trigger 101.20 (rounded up); stop 100.45 − 0.10 = 100.35; risk 0.85;
targets 102.05, 102.90, 103.75. **SHORT, mirrored:** level 99.40, candle low 98.85, high 99.55: trigger 98.80, stop 99.65, targets 97.95, 97.10, 96.25.

**Confidence (0-100):** RVOL 15, ADX + DI 15, MACD 10, EMA alignment 10, VWAP 10, RSI 10, relative strength 15, price action 15. 85+ Excellent, 75+ Strong, 65+ Moderate,
else Weak. Missing readings score 0. It never replaces a mandatory condition and is not a probability of profit.

## What the backtest says
**With the default settings all three strategies lose money after costs.** Simulated on this Mac's saved candles, ₹1,00,000 per trade, costs and slippage from `config.BACKTEST`:

| | NIFTY 50, a year | All 1,045 stored stocks, 2-23 Nov 2026 |
|---|---|---|
| Trades | 7,239 | 6,474 |
| Won | 46.2% | 48.5% |
| Average result before costs | +₹22 | +₹48 |
| Costs and slippage | ₹146 | ₹147 |
| **Average result after costs** | **−₹124** | **−₹99** |
| Profit factor | 0.60 | 0.77 |

- Every strategy, direction and time of day lost after costs. Entries before 10:00 came closest to break-even (−₹49 and −₹15).
- Higher confidence did slightly better, but 85+ still lost.
- 1-min candles existed for only 1-2% of the bars, so nearly all entries and exits were simulated on 5-min candles with the worse order assumed. Real results could
  be somewhat better or worse.
- The thresholds were not tuned to improve these numbers. If you try other settings, choose them on one period and check them on another.

`python backtest_setups.py` (options: `--from`, `--to`, `--symbols`, `--watchlist`, `--set KEY=VALUE`) runs the same strategy and trade code on your saved candles and writes
`data/backtests/setups/`. It takes about 6 minutes for 50 stocks over a year.

## How it fits in
`screener/trade_setups/`: `timeframes` (candles and indicators as arrays) → `strategies/` → `scoring`, `planning` → `finder` → `execution` (TradeEngine) and `lifecycle`.
`service` drives them live, `backtest` on history. `repository` has all the SQL. A new strategy is a class in `strategies/`, added to `REGISTRY`, with a name in
`config.STRATEGIES`, defaults in `SETUPS_STRATEGIES` and its settings.

- It reads the screener's rows, the feed's 1-min bars and stored candles on its own thread. No Dhan request, nothing on the WebSocket thread. 1,043 stocks take about 30 s
  after each 5-min candle on the Mac, busiest stocks first; open setups are looked after about twice a second meanwhile.
- **Restart:** the day's setups are loaded and the bars missed are replayed (1-min bars, else 5-min candles). If those are missing, the trade closes with result *unknown*.
- **Switched off:** nothing is followed; switching it on again replays the gap the same way.
- **Tables (schema v14):** `trading_signals`, `trade_records`, `trade_state_history`, view `strategy_performance`. Settings stay in `data/settings.json`. A setup is saved from its signal on,
  with its earlier steps; ones only being watched stay in memory.
- **API:** `/api/setups`, `/status`, `/why/{symbol}`, `/history`; POST `enable`, `disable`, `restart`, `config`.

## Limits
- Entry and exit prices are what the feed showed, about once a second. A real order can fill worse.
- Inside one bar the order of prices is unknown: entry and stop in the same bar counts as a loss.
- Two strategies can find the same move in the same stock: they are two rows, not two independent ideas.
- Not yet run in a live session.
