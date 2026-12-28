# Stock Discovery

A page of its own (**🔎 Discovery** in the dashboard's header, or `/discovery`) that brings together what the app knows about each stock: company news, volume, breakouts, strength
against the market and how people trade it. It adds quarterly results and notes on your watchlist. For learning: **no order is ever placed**, and a score says how many readings
agree, not whether a price will rise. See [what the replay says](#does-it-find-anything).

**EARLY OPPORTUNITY → MOMENTUM CONFIRMED → ENTRY READY → TRADE MANAGEMENT**

| Tab | Shows |
|---|---|
| Overview | every scanned stock with its score, the five signals as bars, and the counts |
| Early movers | volume from 1.5× with strength building, or fresh company news, before a confirmed break and before a move of more than 4% |
| Momentum confirmed | a 5-min close beyond a level, day RVOL from 2×, +DI / −DI and strength vs Nifty in the same direction |
| Entry ready | confirmed setups waiting for their trigger, and trades being followed, from **Trade setups** (switch that on in the dashboard) |
| Catalysts | filings, news and results of the last three days, each with a score and its source |
| Quarterly results | the latest quarter of each company, growth, margins, charts, the original filings |
| My watchlist | your stocks with score, news, results; notes, tags, alerts; CSV export |
| What happened after | what prices did after each find today, and over the last 60 days |

Click a row for everything about that stock. ☆ saves it to My watchlist: the same list as in the dashboard.

## The score
| Signal | Points | Measured from |
|---|---|---|
| Fundamental catalyst | 20 | the strongest company news. None found: left out. Against the direction: 0 |
| Unusual volume | 25 | day RVOL (60%) and the last 5-min candle's (40%), both against the same time of day over 20 sessions |
| Price breakout | 20 | previous day, opening range, 20-day, swing and consolidation levels |
| Relative strength | 20 | the stock minus Nifty and minus its sector: day, 60 and 15 minutes |
| Market participation | 15 | how many candles were busier than usual, volume in rising vs falling candles, waiting buy vs sell orders, delivery of **finished** days |

Score = points / points that could be measured × 100, for both directions, the better one shown. With too little measured there is no score. 85+ Priority, 70+ Strong, 50+ Watchlist, else Low.
It is separate from the trading confidence of Trade setups and never makes an entry.

**Breakout states:** *near a level* (within 0.5%, or through it with no candle closed there yet), *breakout / breakdown* (a completed 5-min candle closed beyond it), *false break* (closed back).
A stock that opens beyond a level hasn't broken it.

**Catalyst score:** financial impact 30, business significance 20, novelty 15, order value against a year's revenue 15, source 10, market reaction 10. What isn't known scores 0 and says so. A plan
counts for half, a rumour for less. Corrected results filings and results approved days earlier are not news.

## Quarterly results
From NSE's public feed of integrated filings and each filing's XBRL file, every 5 minutes.

- **Past quarters:** the feed holds only the 20 newest filings, so growth against last year needs an import. On NSE's results page choose the period, download the list as CSV, and choose that file in the tab.
  Only its links to `nsearchives.nseindia.com` are read, about one a second. *The import was tested with a list built like NSE's; its real export hasn't been tried yet.*
- **In a busy results season** more than 20 filings can arrive between two checks. The tab then says so; import the list to fill the gap.
- **Latest** = the newest reporting period, not the newest publication. Consolidated if there is one. A revised filing replaces the figures; the earlier version stays under *Filings*.
- **A Q2 filing** also has the half-year, so Q1 is worked out from it (half-year − Q2) when Q1's own filing isn't saved. It is marked.
- **EBITDA** is calculated: profit before exceptional items and tax + finance costs + depreciation − other income. Not for banks.
- **No percentage** is shown across a change from loss to profit, or from a zero or a loss: the words say what happened.
- **Bullish** results need a better profit *and* better revenue or margin, without a large one-off gain. More revenue alone is neutral.

**Example:** revenue ₹150 cr against ₹100 cr a year ago = (150 / 100 − 1) × 100 = +50%. Profit ₹5 cr against a loss of ₹5 cr = "loss to profit", no percentage.

## Watchlist alerts
Each stock has its own: new company news, results published, revenue or profit growth above a number, RVOL, a close above the previous day high or another resistance, stronger than Nifty, ADX, price above or below.
One alert when it becomes true, in the normal alert bar. The first look after a start only notes how things are.

## Switches and settings
The **On** box at the top, or Settings → *Stock Discovery and results*: each signal on or off, weights, stocks (all, Nifty 500, Midcap 150, Smallcap 250, watchlist), price, turnover, thresholds. All apply at once.
Delivery comes from NSE's daily file (`DELIVERY_ENABLED` in `config.py`), once per session after 18:00.

No Dhan request is added. 1,043 stocks take about 0.1 s every 5 s, and 7 s of background work after each 5-min candle (measured on the Mac).

## Does it find anything?
**It finds stocks that move more than others, but not which way they will go.** Replay on this Mac's saved candles, from each find to 15:15, in the find's direction, before costs (about 0.15% a trade):

| | NIFTY 50, a year | | All 1,045 stored stocks, 2-23 Nov 2026 | |
|---|---|---|---|---|
| | Average to 15:15 | Reached +2% | Average to 15:15 | Reached +2% |
| Early, bullish / bearish | −0.01% / −0.02% | 8% / 7% | −0.01% / −0.13% | 23% / 14% |
| Momentum, bullish / bearish | −0.01% / +0.08% | 12% / 12% | +0.16% / −0.19% | 34% / 24% |
| Score 70+, bullish / bearish | +0.02% / +0.13% | 13% / 16% | +0.12% / −0.11% | 33% / 24% |
| Any stock, any direction | 0.00% | 3% | 0.00% | 12% |

- Finds reached +2% two to four times as often as any stock did, but they fell further too, so the average is close to zero: about as good as a coin toss, and mostly less than the costs.
- The *early* stage did no better than chance.
- **News, results and delivery were not tested**: they aren't stored for the past. Whether they add anything will show in *What happened after*, in a few weeks at the earliest.

So use it to choose what to look at, not what to buy or sell.

`python backtest_discovery.py` repeats it on your candles (options `--from`, `--to`, `--watchlist`, `--symbols`, `--set KEY=VALUE`). The *What happened after* tab does the same live, news included.

## Not included
| Asked for | Why |
|---|---|
| BSE | no usable public feed. Companies on both exchanges file with NSE too |
| Company investor-relations sites, management guidance | no common feed or format |
| NSE's results page and its search | needs a browser session and is protected against programs. Use the import |
| Promoter and insider trades as data | NSE's feed stopped in May 2026. Filings and news about them still count |
| Market depth beyond total waiting orders | not in the feed the app subscribes to |
| `user_watchlist` table | the existing watchlist file was extended, so there is one list |

## How it fits in
`screener/discovery/`: `signals` and `scoring` (pure functions) → `service` (the worker) → `plugin`, `api`. `catalysts` joins the Announcements, News and results modules; `delivery` reads NSE's file; `watch_alerts` the conditions.
`screener/financial_results/`: `xbrl` (parser), `metrics` (growth, verdict), `service` (feed, import, answers). `backtest_discovery.py` runs `service.evaluate`, the same function as live.
Tables (schema v15): `financial_results`, `financial_queue`, `delivery_daily`, `discovery_events`, `discovery_history`.
