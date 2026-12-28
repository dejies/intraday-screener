# Intraday Screener (learning project)

A local dashboard that screens a watchlist (default: NIFTY 50) on 5-minute candles,
checks every stock against three scanner strategies (**Strong Momentum, Early Breakout, Sector
Leaders**) and ranks the candidates by an explainable **0–100 setup score**. It also sorts stocks into
**Bullish / Bearish / Neutral** using VWAP, **MACD** and the
**Directional Movement Index (+DI, −DI, ADX)**, and **pops up an alert when a stock
breaks out** of its opening range, previous-day high/low or 52-week high/low, or
**when a 1-minute candle's volume is more than 2.5× its recent average (Bar RVOL)**.
Only NSE equity shares are screened: either your watchlist, or
**every NSE stock (3,213 in Dhan's instrument list) streamed over Dhan's WebSocket feed**.

Data comes from the DhanHQ v2 REST API and Live Market Feed (read-only). **This tool never places orders.**
It is for learning, not investment advice.

## Configure and start the application

### 1. What you need

| Need | For |
|---|---|
| **Python 3.9 or newer**, 3.12+ recommended (`python3 --version`; Windows: `py --version`) | everything |
| A browser (Chrome, Safari, Edge or Firefox) | the dashboard |
| A **Dhan account with a Data API subscription** | live data only; demo mode needs nothing. The basic *Data API* plan (₹499 + GST a month) covers every feature here, so *Pro Traders* isn't needed. |

### 2. Install (once)

The short way: `scripts/setup.sh` (creates `.venv`, installs everything, makes a private `.env` from the
template and runs `manage.py check`). Then `scripts/demo.sh` or `scripts/start.sh`. By hand:

```bash
cd intraday-screener
python3 -m venv .venv                      # private Python environment for this project (3.12+ recommended)
.venv/bin/pip install -r requirements.txt  # pandas, numpy, fastapi, uvicorn, requests, websocket-client, pytest, ...
.venv/bin/python -m pytest -q              # optional: runs the tests (~2 minutes)
```

#### On Windows

1. **Install Python 3.12** from <https://www.python.org/downloads/windows/>. In the installer, tick
   **Add python.exe to PATH**. If typing `python` opens the Microsoft Store, that's only Windows'
   shortcut: install from python.org instead.
2. **Open Command Prompt or PowerShell in the project folder** and run the one-time setup:
   ```bat
   cd C:\path\to\intraday-screener
   scripts\setup.bat
   ```
   It finds Python (the `py` launcher, else `python`), creates `.venv`, installs the packages, creates
   `.env` from the template and runs the health check. To pick a version: `set PYTHON=py -3.12` first.
3. **Add your Dhan client ID and token** to `.env` (Notepad is fine), as in step 4 below.
4. **Run it:**

| macOS / Linux | Windows |
|---|---|
| `scripts/setup.sh` | `scripts\setup.bat` |
| `scripts/demo.sh` | `scripts\demo.bat` |
| `scripts/start.sh --watchlist nifty50.txt` | `scripts\start.bat --watchlist nifty50.txt` |
| `scripts/backup.sh --keep 10` | `scripts\backup.bat --keep 10` |
| `.venv/bin/python manage.py check` | `scripts\check.bat` |
| `.venv/bin/python history.py alerts --days 1` | `scripts\run.bat history.py alerts --days 1` |
| `.venv/bin/python history.py watch-report` | `scripts\run.bat history.py watch-report` |
| `.venv/bin/python history.py model-test` | `scripts\run.bat history.py model-test` |
| `.venv/bin/python -m pytest` | `scripts\run.bat -m pytest` |

Anywhere else this README says `.venv/bin/python`, use `scripts\run.bat` or `.venv\Scripts\python`.
Windows specifics:
- **Desktop icon:** `scripts\install_shortcuts.bat` makes an **Intraday Screener** icon that starts the
  screener if needed and opens it in its own window, like an app (see [7. Start it](#7-start-it)).
- **Ctrl+C:** stop the app with Ctrl+C. Windows then asks *Terminate batch job (Y/N)?*; the app has
  already shut down by then, so either answer is fine.
- **Sleep:** while the live app runs it keeps the PC from idle-sleeping (`PREVENT_SLEEP`). Closing the
  lid follows your Power settings and may still sleep it.
- **`.env` permissions:** `manage.py check` doesn't check them (Windows uses folder permissions). Keep
  the project inside your own user folder.
- **Text files** are read and written as UTF-8 (the scripts also set `PYTHONUTF8=1`), so the ₹ sign in
  reports works.

### 3. Try it first without an account (demo mode)

```bash
.venv/bin/python app.py --demo
```

Your browser opens <http://127.0.0.1:8050>. Prices are simulated random walks on a clock running
20× faster than real time, so you can watch a whole session, including breakouts and ⚡ alerts, in
about 20 minutes. Demo data is never saved. Useful variations:

```bash
.venv/bin/python app.py --demo --demo-start 09:25                 # just before the opening range completes
.venv/bin/python app.py --demo --demo-speed 60                    # faster clock
.venv/bin/python app.py --demo --universe nse --demo-universe-size 3213   # all-NSE mode at full size
```

### 4. Connect your Dhan account

1. **Subscribe** at web.dhan.co → *Profile* → *Get Trading & Data APIs* → *Data APIs*. Without an
   active subscription, Dhan answers with error `806`.
2. **Generate an access token** on the same page, and note your **client ID**.
3. **Create `.env`** in the project folder:
   ```bash
   cp .env.example .env        # Windows: copy .env.example .env
   ```
   Then fill in both lines:
   ```ini
   DHAN_CLIENT_ID=1000000001
   DHAN_ACCESS_TOKEN=eyJ0eXAiOiJKV1Qi...
   ```
4. **Keep the token private.**
   - Put it in `.env` only (git ignores that file). Never put it in code, chats or commits.
   - Environment variables with the same names override `.env`.
   - Tokens expire after 24 hours. The running app **renews the token itself** (see
     [Access-token auto-renewal](#access-token-auto-renewal)), so you only generate one by hand the
     first time and after a gap of more than a day with the app stopped. Paste a new token into `.env`
     and the running app loads it within a minute; no restart needed.

### 5. Build the stock list with sectors (`watchlist.csv`)

The default watchlist is `watchlist.csv`: **every NSE-listed stock (~3,226) with its sector**.
Build it once, and again whenever you want fresh listings:

```bash
.venv/bin/python universe.py build      # ~14 min the first time (one Dhan request per stock), seconds afterwards
.venv/bin/python universe.py report     # coverage: stocks per sector, how each sector was found
```

See [Stock universe and sectors](#stock-universe-and-sectors-watchlistcsv) for where each column
comes from. Without Dhan credentials, `universe.py build --no-dhan` still builds the list, with NSE
sectors for the ~750 index stocks.

After that you don't need to rebuild it: the running app **updates it every morning at 08:00** and
switches to the new list without a restart (see [Daily stock-list update](#daily-stock-list-update)).

### 6. Choose what to scan

| Mode | Command | Stocks | Live prices from |
|---|---|---|---|
| **Watchlist** (default) | `.venv/bin/python app.py` | every stock in `watchlist.csv` (~3,226, with sectors) | Dhan WebSocket (any list over 100 stocks) |
| Small list over REST | `.venv/bin/python app.py --watchlist nifty50.txt` | the NIFTY 50 | REST quotes every 5 s |
| **All NSE stocks** | `.venv/bin/python app.py --universe nse` | every NSE equity share in Dhan's list (3,213); sectors come from `watchlist.csv` | Dhan WebSocket |

- **Your own list:** a `.txt` file with one NSE symbol per line (`#` starts a comment), or a `.csv`
  with a `symbol` column (plus optional `sector`), passed with `--watchlist mylist.txt`.
- **Feed choice:** lists of up to 100 stocks use REST polling unless you add `--feed ws`. Bigger lists
  always use the WebSocket (`REST_MAX_SYMBOLS` in `config.py`).
- **Demo mode** uses `nifty50.txt` unless you pass `--universe nse` or another `--watchlist`.

### 7. Start it

**When to start:**

| Mode | Start by | Why |
|---|---|---|
| Watchlist | ~09:10 | indicators are ready before 09:15 and the opening range is tracked from the first candle |
| All NSE | ~08:45, or run the pre-market backfill below | daily history for ~3,200 stocks takes ~14 minutes the first time and each morning. ⚡ alerts begin ~21 minutes after the feed connects, so connect before 09:15 to have them from 09:35. |

**Pre-market backfill for all-NSE mode** (optional; afterwards the app starts in seconds):

```bash
.venv/bin/python history.py backfill --universe nse --daily-only
```

**Start the dashboard:**

```bash
.venv/bin/python app.py                    # or --feed ws / --universe nse
```

The terminal prints a line like
`Dashboard on http://127.0.0.1:8050 (source: Dhan (live), universe: watchlist, 50 symbols, history: market.sqlite)`
and opens the dashboard in its own window: no address bar or tabs, its own icon in the taskbar (Edge's or
Chrome's app mode; with neither, or `OPEN_AS_APP_WINDOW = False`, an ordinary browser tab). Use
`--no-browser` to skip that, then open the address yourself.
The server listens on your machine only (`127.0.0.1`).

**Open it from an icon, like an app (Windows):** make the icons once, in the project folder:

| Command | What it does |
|---|---|
| `scripts\install_shortcuts.bat` | an **Intraday Screener** icon on the desktop and in the Start menu |
| `scripts\install_shortcuts.bat -AppArgs "--universe nse"` | the same, and the icon starts all-NSE mode (any `app.py` arguments; default: your saved settings) |
| `scripts\install_shortcuts.bat -Startup` | also start the screener, without opening the window, when you log in to Windows |
| `scripts\install_shortcuts.bat -Remove` | remove the icons again |

Double-click the icon. If the screener isn't running, it starts it in a console window, minimised in the
taskbar (its log is there, and **Ctrl+C** in it stops the screener), waits until it answers (up to 3 minutes)
and opens the window. If it is already running, it only opens the window. **Closing the window doesn't stop
the screener**, so the nightly backfill keeps running; the icon opens it again. To keep it on the taskbar,
right-click the open window's taskbar icon and choose **Pin to taskbar** (pinning the desktop shortcut instead
gives a second, separate taskbar icon). Problems are written to `logs\launch.log` and shown in a message box.
On a Mac, `.venv/bin/python launch.py` does the same (the screener starts in a Terminal window; the app window
needs Chrome or Edge).

**In the browser:** the alert controls, the Settings and Backtests pages and the *How to read* guide are under
the **⚙** button at the top right. Click it to open the menu; click outside it, or press <kbd>Esc</kbd>, to close it.

1. Click **⚙ → Enable sound & notifications** once, and allow notifications if the browser asks. Browsers
   block sound until you click the page: after a reload, the first click anywhere switches it back on (the
   alert bar says *Click anywhere for sound* until then).
2. Click **⚙ → Test alert**: it appears in the **alert bar** at the bottom and as a pop-up, with a soft bell if
   sound is on, plus a desktop notification if the tab is in the background.
3. Open **⚙ → Alert settings** to choose which alert types also pop up over the page (by default only
   CRITICAL feed / system problems), play a sound or notify, and the minimum severity for each.
   *Breakouts: only confirmed ones* is recommended in all-NSE mode.
4. Leave the tab open. The server pushes changes over a WebSocket about once a second (the
   **live push** badge); if that connection drops, the page polls every 3 s until it's back. Only
   changed cells are redrawn, so a row you've selected stays selected. Click any row or symbol for the
   stock's chart and details; click a column header to sort; use the filter bar and the search box.

**Stop it** with **Ctrl+C** in the terminal. Candles and alerts are saved as they arrive, so
nothing is lost. Restarting the same day restores the day's alerts (with their acknowledgements).

**Without the dashboard:** `.venv/bin/python app.py --once` runs one watchlist scan, prints the
bullish and bearish tables in the terminal, and exits.

### 8. A typical trading day

| Time (IST) | What to do |
|---|---|
| Before 08:45 | Only after a weekend or a day off with the app stopped: the token may have expired, so generate a new one and put it in `.env` (the header's **token** badge, or `manage.py check`, shows how long it has left) |
| 08:00 | Nothing to do: the running app updates the stock list (new listings, delistings, series changes) and switches to it. If the app wasn't running, it does it when you start it |
| 08:00–09:00 | Nothing to do if the app is running: it fetches whatever daily history the night run missed, so at 09:00 the day's daily history loads from the database in seconds. *All-NSE, app off overnight:* start it by 08:30 (it needs ~15–20 min of Dhan requests), or run `history.py backfill --universe nse --daily-only` |
| 08:45–09:10 | Start `app.py` (or double-click the **Intraday Screener** icon), enable alerts and click **Test alert** (both in the ⚙ menu) |
| 09:15–15:30 | Watch the strategy tabs, the candidate changes and the alerts; click a symbol to see why it is (or isn't) a candidate. In all-NSE mode the banner shows history loading until it finishes. |
| After 15:30 | Review with `history.py alerts --days 1`. Left running, it slows its polling after the close and stops asking for index candles. From 16:05 the charts, the full scan and the index candles use the day's final candles from `data/market.sqlite`, so a restart in the evening, at night or on a weekend sends Dhan almost nothing (once per stock if the day's final candles aren't stored yet; none after the nightly backfill) |
| From 21:00 | Nothing to do if the app is still running: the [nightly backfill](#dhan-request-limits-and-the-nightly-backfill) downloads the day's candles into `data/market.sqlite` (about an hour) and stops by 08:00. Stop the app with Ctrl+C any time; a missed night runs when the app is next up inside 21:00–08:00 |

### 9. Configuration reference

**Files:**

| File | What it holds |
|---|---|
| `.env` | your Dhan client ID and access token |
| `watchlist.csv` | every NSE stock with its sector (built by `universe.py build`) |
| `nifty50.txt` | the NIFTY 50, a small list for REST mode and testing |
| `sector_indices.csv` | which NSE sector index measures each sector (or *composite*) |
| `data/sources/` | the NSE files `universe.py` downloaded, with dates in `sources.json` |
| `config.py` | every setting: thresholds, periods, polling, universe, port |
| `security_ids_override.csv` | optional `symbol,security_id` rows for symbols the lookup misses |
| `data/market.sqlite` | saved candles, instrument IDs and alerts (`--db` for another file, `--no-db` to disable) |
| `nse_holidays.csv` | NSE holidays and special sessions; add next year's in December |
| `logs/screener.jsonl` | JSON log, rotated (see docs/OPERATIONS.md) |
| `data/scrip_master.csv` | Dhan's instrument list, cached and re-downloaded once a day |
| `data/dhan_usage.sqlite` | Dhan request counts per minute and per day, shared by the app and `history.py` (no token, no symbols) |
| `data/backfill.json` | when the nightly backfill last ran and what it did |

**Most-used `config.py` settings.** Most of these can also be changed while the app runs on the
[Settings page](#settings-page) (`/settings`), which saves them to `data/settings.json`. If you edit
`config.py` itself, restart the app:

| Setting | Default | Change it to… |
|---|---|---|
| `UNIVERSE` | `"watchlist"` | `"nse"` to scan every NSE stock by default |
| `PORT` | 8050 | run on another port (or use `--port`) |
| `OPEN_AS_APP_WINDOW` | True | False to open the dashboard in an ordinary browser tab instead of its own window (also on the Settings page) |
| `MIN_AVG_TURNOVER_CR`, `MIN_ATR_PCT` | 0 (off), 1.5 | a liquidity filter (e.g. 100 = ₹100 crore a day; 0 = none) and the volatility filter |
| `TABLE_CHG_PCT_MIN`, `TABLE_CHG_PCT_MAX` | none | list only stocks whose change % today is in this band, e.g. 0.3 to 1 (the dashboard's **Chg %** filter; tables only) |
| `MIN_PRICE`, `MAX_PRICE` | 0, 0 (off) | screen only stocks in a price range, e.g. `MAX_PRICE = 1000` (previous close; also on the Settings page) |
| `STRATEGIES` | see [Strategies](#strategies-and-the-setup-score) | change a strategy's thresholds, switch it off, or make a gate optional when its data is missing |
| `SCORE_WEIGHTS`, `SCORE_BOUNDS` | 20/20/15/15/10/10/5/5 | reweight the setup score, or change where a component scores full points |
| `CANDIDATE_GRACE_MINUTES` | 10 | how long a candidate may stop qualifying before it's removed |
| `ALERT_RULES` | see [Alert centre](#alert-centre) | switch an alert type off, or change its severity, threshold, scope or cooldown |
| `MIN_DIRECTIONAL_VOTES` | 4 (of 7) | 5 for stricter bullish/bearish lists |
| `EMA_STACK_VOTE`, `DAILY_EMA_STACK_VOTE` | True, True | `False` drops that EMA vote (each one removed lowers the maximum score of 9 by 1) |
| `MY_WATCHLIST_DAYS`, `MY_WATCHLIST_MAX` | 3, 100 | how many days of filings and headlines the My watchlist window lists, and how many stocks it can hold |
| `RVOL_ALERT_THRESHOLD` | 2.5 | how big a volume spike must be to alert |
| `RVOL_ALERT_MIN_BAR_VALUE` | ₹25,00,000 | ignore spikes in stocks trading less than this per minute |
| `DEEP_SCAN_MAX` | 800 | stocks in the full scan in all-NSE mode, picked by expected turnover today (fewer = fewer API calls; **600** keeps the app under Dhan's hourly limit, see [request limits](#dhan-request-limits-and-the-nightly-backfill)) |
| `DATA_API_MAX_PER_SECOND` | 4 | stay below Dhan's limit of 5 requests a second |
| `REQUEST_BUDGET_FRACTION`, `REQUEST_BACKGROUND_FRACTION` | 0.9, 0.7 | the share of each Dhan limit the app, and background work such as the backfill, may use |
| `BACKFILL_ENABLED`, `BACKFILL_START`, `BACKFILL_STOP` | True, 21:00, 08:00 | the nightly history backfill and its window |
| `DAILY_PREFETCH_ENABLED`, `DAILY_PREFETCH_START` | True, 08:00 | on trading days until 09:00, fetch the daily candles the 09:00 load needs that the night run didn't, so it loads from the database |

Every formula and threshold is explained in [technical_indicators_calculations.md](technical_indicators_calculations.md).

**`app.py` options:**

| Option | Meaning |
|---|---|
| `--universe watchlist\|nse` | what to scan (default from `UNIVERSE`) |
| `--feed auto\|rest\|ws` | live data source (`auto`: WebSocket for `nse`, REST for the watchlist) |
| `--watchlist FILE` | another symbol list |
| `--demo` | simulated data, no account needed |
| `--demo-speed N`, `--demo-start HH:MM`, `--demo-universe-size N` | demo clock speed, start time, size of a simulated all-NSE universe |
| `--port N` | dashboard port (default 8050) |
| `--db FILE`, `--no-db` | another database file, or none |
| `--once` | one REST scan printed to the terminal (watchlist mode only) |
| `--no-browser` | don't open the browser automatically |
| `-v` | verbose logging |

**API usage:**

- **Watchlist (REST) mode:** while the market is open, two small candle requests per stock every
  60 s (5-min candles for the indicators, 1-min for Bar RVOL, each fetching only new candles), plus
  one price request for all stocks every 5 s. A refresh of 50 stocks takes about 25 s.
- **Throttling:** data requests are limited to 4 a second and quote requests to 1 a second, and every data
  request is counted against Dhan's per-minute, per-hour and per-day limits too (see
  [Dhan request limits](#dhan-request-limits-and-the-nightly-backfill)).
- **Market closed:** it polls every 5 minutes.
- **All-NSE mode:** see [Scanning every NSE stock](#scanning-every-nse-stock-websocket-feed).

### 10. Check these on your first live run

- The header shows how many watchlist symbols resolved. With the default `watchlist.csv` expect about
  **3,213 of 3,226**: the 13 without a Dhan ID (suspended stocks such as `EDUCOMP`) are listed under
  *Data errors*. With `nifty50.txt` it's **50/50** (as of 24-Nov-2026, including `TMPV`). Any other
  missing symbol is listed there with the reason.
  - Only NSE equity shares are accepted. BSE-only listings, ETFs, indices, bonds and F&O contracts are skipped.
  - `BE`/`BZ` (trade-for-trade) and SME stocks are accepted, but tagged and kept out of the bullish/bearish lists.
  - Fix the spelling in your watchlist file, or add a row to `security_ids_override.csv`:
  ```csv
  symbol,security_id
  TMPV,12345
  ```
- The header benchmark says **NIFTY 50**, not *Watchlist median*. The default (`IDX_I` / `13`)
  matches the NIFTY row in Dhan's instrument list (checked 24-Nov-2026). If the index feed fails,
  the screener falls back to the median move of the stocks it scans.
- Hover over a row: the *last bar* time should run from 09:15 to 15:25 IST on 5-minute bars.
- In `--feed ws` or `--universe nse` mode, the header badge reads **WebSocket live** and shows a
  rising packets-per-second count.

### 11. Troubleshooting

| What you see | What to do |
|---|---|
| `DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN must be set` | `.env` is missing or empty (step 4), or run `--demo` |
| Red banner: *credentials rejected* / *access token expired* | generate a new token and put it in `.env`; the running app loads it within a minute |
| Red banner: *access-token renewal failed* | it retries every 5 min until the token expires; check the network, or put a fresh token in `.env` |
| Error `806` / *Data APIs not subscribed* | your Data API subscription isn't active |
| `Address already in use` | the app is already running, or pick another port: `--port 8060` |
| Symbols listed under *Data errors* | fix the spelling or add an override (step 9) |
| `NotOpenSSLWarning … LibreSSL` at startup | harmless warning from macOS's built-in Python; ignore it |
| Browser didn't open | open <http://127.0.0.1:8050> yourself |
| No sound or notifications | click **⚙ → Enable sound & notifications** (needed again after each page load), check *Alert settings*, and allow browser notifications in your system settings |
| All-NSE banner *Loading daily history* for a long time | normal on a first run (~14 min), or when the app was off overnight and started after about 08:40; leave it running overnight, or start it by 08:30, and the 09:00 load takes seconds |
| *Live feed disconnected — reconnecting* | it retries on its own (up to every 30 s). Check your internet if it lasts. |
| Empty or stale tables on a weekday | probably an exchange holiday (not detected); it shows the last session |
| `Scanning every NSE stock needs the WebSocket feed` | don't combine `--universe nse` with `--feed rest` |
| `HTTP 429` / `DH-904` / *Dhan request limit: requests refused or held back* | Dhan's rate limit. The app now waits for room and queues refused requests again, so nothing is lost; the header's **Dhan %** badge and Settings → *Dhan request limits* show which window is full. If the hour is often full, lower *Stocks in the full scan* (`DEEP_SCAN_MAX`) to 600 or 500, and don't run `history.py backfill` during market hours |
| Header badge **Dhan paused N s** | Dhan refused a request, so every request (also `history.py`'s) pauses a few seconds; it clears by itself |
| Chart: *Stored candles up to HH:MM* or *No candles stored for this chart yet* | Dhan had no room for the chart's request within 10 s: almost always a shared pause after Dhan refused requests (the note says which). A chart gets the reserve between the screener's 90% and 98% of Dhan's limits, so the screener's own load never blocks it; it shows what `data/market.sqlite` has (the nightly backfill keeps a year of 5-min candles) and tries again every 15 s. 1-min charts have only what earlier chart views stored |
| Banner *Dhan is refusing every request*, *Loading daily history 0/N* | the account's allowance at Dhan is used up although the app stays under the limits: requests made before this version counted them, or another program / computer on the same account (don't run the app on two computers at once). The app tries about once a minute and loads everything as soon as Dhan answers; if it's Dhan's daily limit, that's after Dhan's day resets |

## Stock universe and sectors (`watchlist.csv`)

`universe.py build` produces one row per NSE-listed stock. These are the columns and where each comes from:

| Column | Source |
|---|---|
| `symbol`, `company`, `series`, `isin`, `listing_date` | NSE's official equity lists: main board [`EQUITY_L.csv`](https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv) and SME [`SME_EQUITY_L.csv`](https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv). Rights-entitlement lines (`-RE1`) are dropped. |
| `board` | `MAIN` or `SME`, from which file the stock came from |
| `dhan_security_id` | Dhan's public instrument list (empty when Dhan doesn't list the stock, e.g. suspended) |
| `nse_sector` | NSE Indices' [Nifty Total Market constituents](https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv) (*Industry* column, NSE's 22 sectors), for ~750 stocks |
| `dhan_sector`, `dhan_industry` | Dhan's **Company Info API** (`POST /v2/data/companyinfo`, `metrics: ["CO"]`, Data API plan). One request per stock, cached in `data/market.sqlite` and refreshed after 30 days. |
| **`sector`** | the sector the scanner uses, always in **NSE's 22-sector names** (rules below) |
| `sector_source`, `sector_confidence` | which rule produced `sector`, and how strong the evidence was |
| `as_of` | build date |

**How `sector` is chosen:**

1. **`NSE index file`:** NSE's own sector, when the stock is in the Nifty Total Market index.
2. **`derived from Dhan industry`:** otherwise, Dhan's industry is translated to an NSE sector
   **only if** the stocks that have both labels agree strongly (at least 75% of at least 3 stocks).
   `sector_confidence` is that share.
3. **`derived from Dhan sector`:** the same rule on Dhan's broader sector, when the industry rule fails.
4. **`Dhan sector (same name as NSE)`:** when there's too little overlap to measure agreement, but
   Dhan's sector is spelled exactly like one of NSE's sector names (e.g. *Forest Materials*), that
   name is used. No confidence value is given.
5. **`unmapped`:** none of the above. The raw Dhan values stay in their own columns, and nothing is guessed.

Change the thresholds with `--min-agreement` and `--min-overlap`. Derived sectors show in *italics* in
the dashboard's Sector column, and hovering shows the source.

**What isn't used:** NSE's website shows sectors on each stock's quote page, but only through an API
behind bot protection, and BSE's company list blocks automated downloads (HTTP 403). Neither is
scraped. NSE reorganises its indices twice a year, so rebuild with `--refresh` after a rebalance.

## Daily stock-list update

Every day at **08:00 IST** (`STOCKLIST_UPDATE_TIMES`) the running app rebuilds `watchlist.csv` and
switches to it **without a restart** (`screener/stocklist.py`):

1. **Download** NSE's two stock lists (main board and SME) fresh, and the Nifty Total Market sector file
   when it is a week old: three small public files, fetched with an honest User-Agent.
2. **Match** them with today's Dhan instrument list (public; the app downloads it daily anyway).
3. **Sectors**: Dhan Company Info for at most `STOCKLIST_INFO_PER_RUN` (100) stocks, new listings first,
   then the oldest saved answers (each is refreshed after `STOCKLIST_INFO_MAX_AGE_DAYS`, 30 days; an
   answer without a sector, common for a stock listed days ago, after 7). The answers are saved, so on
   most days this is a handful of requests. A stock whose series changed (EQ → BE gives it a new Dhan
   security ID) keeps its saved sector, and a stock Dhan has no answer for isn't asked again every day.
4. **Check** the new list: an update that would drop more than `STOCKLIST_MAX_REMOVED_PCT` (2%) of the
   stocks, or half the list, is **refused** and the old file kept (that's a bad download, not the
   market). A rename is recognised by its unchanged ISIN (e.g. `LAL → MONTEIL`).
5. **Write** `watchlist.csv` only if something changed, keeping the previous copy in
   `data/sources/backups` (the last `STOCKLIST_KEEP_BACKUPS`, 14). Unchanged rows keep their `as_of`
   date, so `git diff` shows only the rows that really changed.
6. **Switch** the running screener: new stocks are subscribed on the live feed (one quick reconnect) and
   load their history in the background like at startup; removed stocks leave the tables; a stock with a
   new security ID starts afresh under it; the Announcements window learns the new company names.

| Situation | What happens |
|---|---|
| App not running (or the Mac asleep) at 08:00 | it runs as soon as the app is up; the first start ever runs one too |
| Download fails (NSE down, no internet) | old list kept; tried again every 10 min, 3 tries per update time; a MEDIUM alert says so |
| Nothing changed | nothing is written and nothing is reloaded; no alert |
| Something changed | a LOW **Stock list** alert lists the new, removed and renamed stocks |
| You run `universe.py build` or `update` yourself | the running app notices the new file within a minute and reloads it |
| A custom `--watchlist` (e.g. `nifty50.txt`) | its stocks stay the same; only their security IDs and sectors are refreshed |

**Settings → Stock list** shows the last result and the next time, and has **Update now**. The same
update from a terminal (it prints what changed):

```bash
.venv/bin/python universe.py update --dry-run   # what would change (watchlist.csv is not written)
.venv/bin/python universe.py update             # replace watchlist.csv; a running app picks it up
```

The first real run (03-Dec-2026, against the 24-Nov list) found 6 new listings, 12 removed stocks
(SKIL, EDUCOMP, …), 2 renames, 39 series changes (36 with a new security ID) and 6 newly mapped
sectors: 67 of 3,220 rows changed. A stock listed today has no history, so its indicators and RVOL stay
unavailable for its first sessions, and its sector may be unmapped until Dhan has one. A series change
also restarts the stock's candle history in the database, which is stored by security ID.

## Sector strength and market breadth

The **Sector strength** panel ranks every sector by how it's doing against NIFTY 50. Two new stock
columns show the same view per stock:
- **Sector RS:** the stock's sector vs Nifty.
- **vs Sector:** the stock vs its own sector, with **P** = its percentile among sector peers (P100 = best).

Hover for the 5, 15, 30 and 60-minute and day values. The formulas are in
[technical_indicators_calculations.md §12](technical_indicators_calculations.md#12-change--gap--and-relative-strength).

- **How a sector is measured:** 10 sectors have their own NSE sector index (NIFTY AUTO, FIN SERVICE,
  FMCG, IT, MEDIA, METAL, HEALTHCARE, REALTY, CONSR DURBL, OIL AND GAS). These stream live like NIFTY 50
  (WebSocket ticker, or the REST quote call), with 1-min candles fetched every minute for the 5–60-minute
  returns. The other 12 sectors have no matching index, so they use the **median of the sector's liquid
  EQ stocks**, labelled "median of N stocks". Edit `sector_indices.csv` to change the mapping.
- **Same start time for everything:** every 5–60-minute return starts from the same point on a 5-minute
  grid, and a missing value shows "—", never zero.
- **States:** "outperforming, falling less than Nifty" is shown separately from "outperforming, rising".
- **Breadth** (header badge, hover for more): advancing vs declining, % above VWAP, above the 5-min EMA20,
  at the day high or low, and Day RVOL above 2.5×.
- **Data state:** a red **DATA STALE** badge and banner appear when prices stop updating for 30 s
  while the market is open (`STALE_FEED_SECONDS`). **FEED DISCONNECTED** shows while the WebSocket reconnects.
- **VWAP %** is now the distance from VWAP (the VWAP price is in the tooltip). **OR** shows ▲ above,
  ▼ below or ↔ inside the opening range.

## Momentum and volume detail (RSI, MACD states, VWAP events, RVOL)

All momentum and volume indicators use **completed candles only**, so values don't flicker while a
candle forms. An indicator without enough candles shows **—** (hover to see how many it needs) and gets
no vote. The formulas and worked examples are in
[technical_indicators_calculations.md](technical_indicators_calculations.md) (§4, §8, §9, §14, §17).

| Column | What's new |
|---|---|
| **Symbol** | breakout tags moved here: the latest level crossed, plus "+N" for the others (hover for the list) |
| **VWAP %** | ↗/↘ = VWAP's slope over 15 min. **reclaim** / **lost** = price crossed VWAP by more than 0.1% and held there 60 s (hover for the time) |
| **EMA 5m** | tooltip lists the alignment checks: EMA9 > EMA20, EMA20 > EMA50, price > EMA20, EMA20 rising |
| **MACD** | histogram + state arrow: ▲ strong bullish, ↑ bullish but weakening, ↗ early bullish reversal, ↓ bearish. The 15-min MACD state is in the tooltip |
| **RSI** | Wilder's RSI(14), ↗/↘ over 3 candles; ≥ 70 and ≤ 30 highlighted. Context only |
| **DMI · ADX** | +DI/−DI · ADX in one cell, ↗/↘ = ADX rising or falling |
| **RVOL day · 5m** | Day RVOL (cumulative to the same time of day) and **5m RVOL** (the last 5-min candle vs the same time slot on the previous 20 sessions). Both need at least 10 past sessions; the tooltip shows the baseline and session count |
| row tooltip | adds pivots/CPR, intraday ATR %, Bollinger bandwidth and squeeze, OBV trend and MFI |

Each completed 5-min evaluation is also saved to the `indicator_snapshots` table in
`data/market.sqlite` (turn off with `SAVE_INDICATOR_SNAPSHOTS = False`), so you can review how a
stock's RSI, MACD state, ADX and RVOL evolved after the session:

```bash
sqlite3 -header -column data/market.sqlite \
  "SELECT bar_ts, rsi, macd_state, adx, rvol, candle_rvol FROM indicator_snapshots
   WHERE symbol = 'INFY' AND session_day = '2026-11-24' ORDER BY bar_ts"
```

## History database (SQLite)

In live mode every candle the dashboard fetches is saved to `data/market.sqlite`, along with
instrument IDs and every breakout alert. The database works as a cache. Each refresh asks
Dhan only for bars that aren't stored yet, starting from the last saved bar, which is re-fetched
in case it was still forming. Restarting mid-day restores that day's alert log, so levels that
already fired stay quiet. Demo mode keeps its data in memory, so simulated prices never mix with
real history. `--no-db` turns the database off.

Build a longer history with `history.py`:

```bash
.venv/bin/python history.py backfill --watchlist nifty50.txt   # 1 year of 5-min + 5 years of daily: NIFTY 50 stocks, NIFTY 50, sector indices
.venv/bin/python history.py backfill --watchlist nifty50.txt --days 730 --interval 5 15
.venv/bin/python history.py status                         # date range per symbol (instant, from the coverage table)
python history.py status --symbol TCS            # one symbol with exact candle counts
.venv/bin/python history.py export RELIANCE --interval 5 --from 2026-01-01 --out reliance_5m.csv
.venv/bin/python history.py export "NIFTY 50" --interval D
.venv/bin/python history.py alerts --days 10               # alerts the dashboard saved
.venv/bin/python history.py watch-report                   # do the Breakout watch signals beat chance? (HTML report)
.venv/bin/python history.py model-test                     # breakout model step 1: does it predict more than the obvious?
```

- **Incremental and resumable.** Re-running a backfill downloads only what's missing. If it stops
  part-way (network error, expired token), run it again to continue. The `coverage` table records
  the ranges already requested, so weekends and holidays aren't requested again.
- **First minute of a candle:** Dhan leaves out the minute a request starts on, so today's candles are always asked for
  from before the open. Until 28 December 2026 they weren't, and 5-min candles stored while the app ran live often lacked
  their first minute (a wrong open and too little volume). The next backfill (nightly, or
  `history.py backfill`) fetches those since 24 November again, once per stock and without extra requests.
- **Cost.** Dhan serves at most 90 days of intraday data per request and about 5 years in total.
  One year of 5-min plus five years of daily candles for the 61 series of `--watchlist nifty50.txt` (50 stocks,
  NIFTY 50, 10 sector indices) is about 430 requests (around 2 minutes at 4 requests a second) and about 90 MB.
  **Without `--watchlist`, backfill uses `watchlist.csv`: all ~3,200 stocks, about 20,000 requests (about 3 hours
  within the background share)**, so pass a watchlist unless you mean it, or leave it to the nightly backfill. 1-min candles are 5× larger, so keep long backfills at 5-min.
- **Timing.** While the app runs, it does this by itself every night from 21:00 (see
  [the nightly backfill](#dhan-request-limits-and-the-nightly-backfill)). A backfill by hand counts its
  requests with the app's in `data/dhan_usage.sqlite` and only uses the *background* share of Dhan's
  limits, so it can't push the account over them or take the screener's room; during market hours it
  therefore runs slowly. With the app stopped, `--full-speed` uses the app's share instead. The database
  itself handles both running at once.
- **Explore with SQL.** macOS includes `sqlite3`, and the `v_candles` view adds the symbol to each candle:
  ```bash
  sqlite3 -header -column data/market.sqlite \
    "SELECT ts, open, high, low, close, volume FROM v_candles
     WHERE symbol = 'RELIANCE' AND interval = 'D' ORDER BY ts DESC LIMIT 10"
  ```
  Tables: `candles` (interval `'D'` = daily, `'5'` = 5-min; timestamps in IST; intraday `ts` is the
  bar's start time), `instruments`, `coverage`, `alerts`, `indicator_snapshots`, `scanner_candidates`,
  `candidate_events`, `scanner_evaluations`, `strategy_config`, `backtest_runs`, `backtest_trades`,
  `company_info`, `candlestick_patterns` and `intraday_signals` (the [signal scanner](#intraday-signal-scanner-candlestick-patterns-with-confirmation)),
  `meta`.

## Dhan request limits and the nightly backfill

Dhan limits its Data API (candles, Company Info) **per account**: **5 requests a second, 1,000 a minute, 10,000 an hour
and 1,00,000 a day** (Dhan support, Dec 2026). Over any of them Dhan answers HTTP 429 / `DH-904` and the request is
lost. The app, `history.py`, `universe.py` and `backtest.py --fetch` all use the same account, so
(`screener/dhan_budget.py`):

- **One shared count.** Every data request is counted in `data/dhan_usage.sqlite`, by every process on the
  computer. Before a request is sent, each window is checked: the last second and the last minute (exact), the
  last 61 minutes, and today (the IST calendar day; Dhan doesn't say when its day starts).
- **Wait instead of being refused.** When a window holds 90% of Dhan's limit (`REQUEST_BUDGET_FRACTION`: 4 a second,
  900 a minute, 9,000 an hour, 90,000 a day), the request waits until there's room.
- **Background work keeps out of the way.** The nightly backfill, `history.py`, `universe.py` and `backtest.py` are
  *background* work: they only send while each window is under 70% (`REQUEST_BACKGROUND_FRACTION`: 3/s, 700/min,
  7,000/hour) and at most 35,000 a day (`REQUEST_BACKGROUND_DAY_MAX`). So the screener always keeps at least 2,000 an
  hour, and a backfill running at the same time slows down rather than starving the scan.
- **A refusal pauses everyone.** If Dhan still refuses (another computer on the same account, a limit lower than
  expected), every request in every process pauses for 2 s. Each further refusal with no request getting through in
  between doubles it, up to 60 s (`REQUEST_PAUSE_MAX_SECONDS`); as soon as a request goes through it's back to 2 s.
  Dhan's `Retry-After` is honoured. The app's own refused requests go back in its queue at once (below);
  `history.py`, `universe.py` and the backfill send a refused request again after the pause, up to 4 times.
- **Nothing is lost.** A request that still fails for the rate limit goes back in the queue: a daily-history stock
  is next in line again, a full-scan stock is due again at once, an index retries in 15 s, a backfill series is
  tried again at the end of the run. After one refused index request, the other indices wait for the next try instead
  of collecting refusals too. The error list shows **one** counted line (*Dhan request limit: …*) and at most
  one *Data error* alert per 10 minutes, not one per stock.
- **Fewer requests.** Index 1-min candles are fetched only while the market is open, plus once at start and once
  just after the close: before, they ran every minute around the clock (~15,000 a day, mostly at night).
- **A chart** waits at most 10 s for room, then shows *Waiting for room in Dhan's request limit* and retries in 15 s.

Live prices (the quote API, 1 a second) and the WebSocket feed have their own limits and aren't counted here.
Downloads of NSE's lists and Dhan's public instrument list aren't Dhan API requests either.

**Where to see it.** The header badge **Dhan N%** is the busiest of the minute, hour and day windows as a share of the
app's cap: amber from 80% or after a refusal in the last hour, red during a pause, *waiting (hour)* when requests are
held. Click it for **Settings → Dhan request limits**: every window (used / app cap / background cap / Dhan's limit),
refusals today and in the last hour, and the requests of the last 7 days.

**The nightly backfill** (`screener/backfill.py`, Settings → *Dhan request limits and history backfill*):

| | |
|---|---|
| When | once a night after a trading day, from **21:00** (`BACKFILL_START`); skipped after a weekend or holiday with nothing new |
| What | for every stock the screener follows (the same list it scans), plus NIFTY 50 and the sector indices: daily candles for 5 years (`BACKFILL_DAILY_DAYS`) and 5-min candles for 365 days (`BACKFILL_INTRADAY_DAYS`), only what `data/market.sqlite` doesn't have yet, 2 series at once (`BACKFILL_WORKERS`) |
| How long | a normal night is ~2 requests per stock: ~6,500 requests, about an hour for ~3,200 stocks. The first run fills the whole year: ~20,000 requests, about 3 hours |
| Missed | a 21:00 missed while the app was off runs as soon as the app is up, if still before the stop time |
| Stop | a run still going at **08:00** (`BACKFILL_STOP`) stops, keeps what it fetched and continues the next night, so the hour before the 09:00 daily load is free |
| Next morning | each stock's daily candle is stored once it is final (2½ h after the close, so from 18:00), up to the next trading day: at 09:00 the screener's daily-history load (*Loading daily history*) reads it all from the database in seconds instead of making ~3,200 Dhan requests (~15 min). A candle Dhan hadn't published yet is asked for again in the morning, never skipped |
| Before 09:00 | on trading days from **08:00** (`DAILY_PREFETCH_START`) the screener itself fetches the daily candles the night run didn't get (the app was off, or Dhan was late), with the banner *Getting today's daily history ready before 09:00*; nothing to do when the night run had them all. `DAILY_PREFETCH_ENABLED` = False turns it off |
| Refused | series refused for the rate limit are tried again at the end of the run; if some are still missing, the run is retried every 15 min, up to 3 times a night |
| Alerts | *History backfill done* (LOW), *paused* at the stop time (LOW), *incomplete* (MEDIUM), in the alert bar (system alerts) |
| By hand | **Run now** / **Stop** on the Settings page, or `python history.py backfill` (same work, same budget) |

The app must be running at night for this. On a Windows PC, set it not to sleep while plugged in; on a Mac,
`PREVENT_SLEEP` keeps it awake while the app runs, but closing the lid on battery still sleeps it.

## Dashboard

| Part | What it does |
|---|---|
| **Header** | market phase and IST clock, NIFTY 50 level and change, breadth, *live push* / *polling* badge, Dhan feed state and last tick (live-feed mode), DATA STALE / FEED DISCONNECTED, 🔔 unread alerts, and the **⚙** menu (top right): *Enable sound & notifications*, *Sound on / off*, *Alert settings*, *Test alert*, *Settings*, *Backtests*, *How to read*. It closes when you click outside it or press <kbd>Esc</kbd> |
| **Sector strength** | each sector's index value (where it has one), day %, RS vs NIFTY 50 for 5/15/30/60 min and the day, state and rank. Sortable |
| **Filter bar** | sector, strategy, minimum setup score, minimum Day RVOL, **Chg % from … to …** (change today vs the previous close), direction (vote bias). Applies to the candidate and vote tables. The Chg % band is checked on the server across every stock before the tables are cut to their row limit, and saved as a setting (`TABLE_CHG_PCT_MIN` / `MAX`); the others are remembered in this browser and filter the rows already on the page |
| **Tabs** | All candidates · Strong Momentum · Early Breakout · Sector Leaders · Bullish / Bearish (votes) · Breakout watch |
| **News** (📰 in the header) | alerts, possible stocks, details and all World and India headlines in one window; **E** opens / closes it ([details](#news-intelligence)) |
| **Announcements** | **📢** in the header, with the unread count: NSE corporate filings labelled bullish / bearish, one card per stock, with a search box; **N** opens / closes it ([details](#announcements-window-nse-corporate-filings)) |
| **My watchlist** | **★** in the header, with the unread count: your own stocks (☆ on a chart panel or an Announcements card) with the screener's indicators, and **📢** beside each symbol for its filings and headlines in a window of their own; **W** opens / closes it ([details](#my-watchlist-your-own-stocks-and-their-news)) |
| **Update banner** | after an update (a `git pull`, a new version) the open page says *The screener was updated* with a **Reload** button, so it doesn't keep running the old page. Click the page once afterwards to switch sound back on |
| **Tables** | click a header to sort (again to reverse, a third time for the default order); rows are updated in place, NEW / weakening / removed candidates are marked, rows with a fresh alert are highlighted |
| **Stock chart** (click a stock) | The chart only: 1m / 5m / 15m candles with VWAP and EMA 9 / 20 / 50 / 200, volume with a *usual volume* line (RVOL baseline), an RVOL panel (volume ÷ usual), MACD, RSI and ADX / +DI / −DI panels, and a crosshair readout of every value. The times are shown right under the candles as well as at the bottom, with a tag at the hovered candle, and the values line stays at the top of the panel while you scroll. It reloads after each of its candles closes; the header shows the price and change. Candles come from `data/market.sqlite`: Dhan is asked only for the ones not stored yet, and from 16:05 (35 min after the close) until the next open not at all once the day's final candles are stored Link to it with `#stock=SYMBOL`. A **Stop loss & target** strip above the candles works out both prices from your entry and draws them ([details](#stop-loss-and-target-in-the-stock-chart)) |
| **Alert bar** (bottom of the page) | the newest alert in one line, flashing in its severity colour, with the unread counts; click it, the 🔔 badge or press <kbd>A</kbd> to open the alert centre, <kbd>Esc</kbd> or <kbd>A</kbd> to close it, drag its top edge to resize (see [Alert centre](#alert-centre)) |
| **Settings** (`/settings`) | see below |
| **Backtests** (`/backtests`) | saved `backtest.py` runs: variants in-sample vs out-of-sample, equity curve, breakdowns, trades (see [Backtesting](#backtesting)) |
| **How to read** (`/how-to-read`, opens in a new tab) | a guide to the whole app: the header, every table and its colours, the candidates table column by column, stop-loss columns, Breakout watch, Trade setups, the chart, alerts, each window, backtests, shortcuts and a glossary. It shows the default thresholds; the *How to read this* panel below the tables uses your current settings |

The chart's indicators are calculated on the server from completed candles (the browser only draws
them), so the chart and the tables never disagree. In live-feed mode the table's VWAP is the
exchange's; the chart's VWAP comes from the candles, and the panel says so.

**Usual volume line and RVOL panel.** The volume panel's line is the average volume of the same time slot
over the previous `RVOL_LOOKBACK_SESSIONS` (20) sessions: the baseline of the table's *RVOL 5m*. A bar
above the line has RVOL above 1×. The RVOL panel below it draws that ratio per candle, with dashed lines
at 1× (a normal amount for that time of day) and at `CANDLE_RVOL_THRESHOLD` (2×); very tall spikes are
cut at the top (marked with a dark cap). Bars at or above the threshold are drawn solid in both panels, and
the crosshair readout gives the exact value ("RVOL 2.3× (usual 12,345)", "so far" on the forming
candle). On the 5-min chart it equals the table's 5m RVOL. The 1- and 15-min charts use their own
slots, so the busy first minute is compared with past first minutes, not with a fifth of the first
5-min candle. With fewer than `RVOL_MIN_SESSIONS` past sessions in the data the line is left out and
the note under the buttons says why.

**When the chart updates.** The chart reloads itself a few seconds (`DEEP_SETTLE_SECONDS`) after each
of its candles closes: every minute on 1m, every 5 minutes on 5m, every 15 on 15m, for any stock,
whether or not it is in the table. It doesn't move between closes, because it doesn't follow the
live ticks; the price in the panel's header refreshes about every 10 seconds. Each reload is one Dhan
candle request (a reload within 15 s of another reuses it). The first time a stock's 1-min chart is
opened, about five weeks of its 1-min candles are fetched once (one request) and kept in the database
for the usual-volume line. The line under the candle-size buttons gives the time of the next reload.

**EMA lines.** EMA 9 / 20 / 50 / 200 are on the chart's own candles (so EMA 200 on 15m covers 200 × 15
minutes), computed over the loaded history, and drawn once there are that many candles. The price scale
always fits the candles; if an EMA (usually EMA 200) is far away it runs off the panel and the panel title
says so, e.g. *EMA 200 below the scale (1,234.50)*. The crosshair readout always gives its value.

### Stop loss and target in the stock chart

Open a stock's chart, choose **Buy** or **Sell**, and type your entry (it follows the current price until you do;
*↺ current price* goes back). The strip shows the stop loss, the target and the risk and reward per share, and the
chart draws the three prices as lines. **Risk : reward** starts at 1 : 2; your ratio, the stop method and the *Lines on
chart* tick are remembered in this browser. It only calculates: it never places an order.

For a Buy (a Sell is the mirror image), with ATR = the 14-period ATR of 5-min candles, on every chart size:

1. **Level:** the nearest chart level below the entry that is 1-3 × ATR away: the low / high of the last 10 candles,
   of the day, of the opening range and of the previous day, VWAP, pivot, S1 and R1.
2. **Stop loss** = that level − 0.25 × ATR. No such level, or *ATR only*: entry − 1.5 × ATR. *My own price*: yours.
3. **Target** = entry + (entry − stop) × ratio. ⚠ names the first level standing between the entry and the target.

For intraday trades: ⚠ also appears after 14:45 (too late to enter) and when the target is too far for the time left
before the 15:15 square-off.

Prices are rounded to the stock's own NSE price step (from Dhan's instrument list, e.g. TCS ₹0.10, MARUTI ₹1). A line too far away to fit is named in the chart's title instead.
The multiples are `STOP_PLAN` in `config.py`: starting values, not tested for profitability. For learning, not advice.

### Settings page

<http://127.0.0.1:8050/settings> lists about 140 settings in eight groups: universe and session,
each strategy's gates (including on/off and *skip when data is missing*), setup-score weights and
bounds, hard filters and votes, indicator periods and timeframes, candidate lifecycle, alert types
(on/off, severity, scope, cooldown) and refresh intervals; further down, the access token, news,
announcements, the stock list, and the Dhan request limits with the nightly backfill (its panel at the
top shows the request counts and has **Run now** / **Stop**).

- All changes are **validated together** (types, ranges, and checks like MACD fast < slow), then applied
  to the running screener from its next refresh. Settings marked **restart** (universe, candle size,
  Dhan request rate) take effect when you restart `app.py`.
- They're saved to `data/settings.json` (the demo uses `data/settings.demo.json`, so experiments there
  never change the live screener) and loaded over the `config.py` defaults at start. Each field shows its
  default and has *Reset*. Delete the file to go back to `config.py` entirely.
- Dhan credentials are not settings: they stay in `.env` and never reach the browser.
- Changing strategy or score settings starts a new `config_id`, which every saved evaluation, candidate
  and alert records, so you can tell later which rules produced them.

### Local-only safety

The server listens on `127.0.0.1`. It also rejects requests whose `Host` isn't local (a guard against
DNS-rebinding pages), accepts changes (`POST`) only as JSON (other websites can't send that through
your browser without a permission check this server never grants), and accepts the `/ws` connection
only from its own page. `GET /health` returns `ok` or `degraded` (HTTP 503) for scripts.

**API** (all JSON): `/api/state`, `/api/search?q=`, `/api/stock/SYMBOL`, `/api/chart/SYMBOL?interval=1|5|15`,
`/api/explain/SYMBOL`, `/api/alerts?…`, `POST /api/alerts/ack`, `/api/settings`, `POST /api/settings`,
`/health`, and the WebSocket `/ws`.

## Strategies and the setup score

After the hard filters (ATR ≥ 1.5%, EQ series, the optional turnover minimum `MIN_AVG_TURNOVER_CR`, the optional price band `MIN_PRICE` /
`MAX_PRICE`), every stock
with intraday indicators is checked against three independent strategies from the spec. Each has its own
settings in `config.STRATEGIES` and its own reason codes, and a stock can qualify for several:

| Tab | Gates (all must pass; defaults) |
|---|---|
| **Strong Momentum** (MOM) | Day RVOL > 2.5× · sector beating NIFTY 50 · stock beating its sector · MACD line > 0 and histogram > 0 · confirmed above VWAP · RSI > 50 · ADX > 20 and +DI > −DI (optional confirmation) |
| **Early Breakout** (BRK) | Day RVOL > 2.0× · first 5-min close above the opening-range high, PDH or a tight consolidation high within the last 30 min, price still above it · 5m RVOL > 2.0× on the break or latest candle · RSI > 50 or rising · MACD bullish cross or rising histogram · ADX rising |
| **Sector Leaders** (LDR) | sector beating NIFTY 50 · stock beating its sector · top 10% of its sector · Day RVOL > 2.5× · confirmed above VWAP · EMA9 > EMA20 |

- **All candidates** lists every stock that qualifies for at least one strategy, ranked by the
  **setup score** (0–100): cumulative RVOL 20, stock vs sector 20, sector vs Nifty 15, MACD 15, VWAP
  position and slope 10, ADX and direction 10, RSI 5, EMA alignment 5. Each part is a capped linear
  scale; parts without data drop out and the score is points ÷ the points that could be scored (shown as
  "/85"). Labels: Strong ≥ 80, Good ≥ 65, Watchlist ≥ 50, Low below; "data?" when fewer than 70 points
  could be scored; those rank after the fully scored ones. **It ranks setups; it is not a probability of profit.**
- **Missing data:** a gate without data (e.g. no sector RS for a sector with too few stocks) **blocks**
  the strategy and shows as "?". To make a gate optional, add its code to the strategy's `skip_if_missing`.
- **Lifecycle:** a candidate is **NEW** for 10 minutes, then active; **weakening** when it stops
  qualifying; **removed** after 10 more minutes (greyed for 30). A change must hold 30 s to count, so a
  price flickering around a threshold doesn't flip it. Every change appears under *Candidate changes*.
- **Why / why not:** click any symbol (in any table or the search results) to see every gate with its
  value, every score component with its points, and that stock's lifecycle today.
- **Saved:** `scanner_candidates` (state, restored after a restart), `candidate_events` (audit trail),
  `scanner_evaluations` (score and every strategy's result per stock per completed candle) and
  `strategy_config` (the settings each row was evaluated with), pruned after 60 days.

```bash
sqlite3 -header -column data/market.sqlite \
  "SELECT ts, strategy, symbol, event, score, reasons FROM candidate_events
   WHERE session_day = '2026-11-24' ORDER BY id"
```

The formulas, the break detection and a worked score example are in
[technical_indicators_calculations.md §19](technical_indicators_calculations.md#19-strategies-setup-score-and-candidate-lifecycle).
The vote-based lists below are still on the **Bullish / Bearish (votes)** tab.

## How a stock is classified

Every formula, with worked examples, is in
[technical_indicators_calculations.md](technical_indicators_calculations.md).

Seven **directional votes** (the coloured dots and the EMA stack tags): five on 5-minute candles,
the opening range, and the daily EMA stack:

| Vote | Bullish | Bearish |
|---|---|---|
| VWAP | price above session VWAP | price below |
| MACD (12, 26, 9) | MACD line above signal (histogram > 0) | below |
| DMI (14) | +DI above −DI | −DI above +DI |
| Relative strength | stock % change ≥ benchmark + 0.2 | ≤ benchmark − 0.2 |
| Opening range (first 15 min) | price above OR high | price below OR low |
| EMA stack, 5-min (9, 20, 50, 200) | price > EMA9 > EMA20 > EMA50 > EMA200 | price < EMA9 < EMA20 < EMA50 < EMA200 |
| EMA stack, daily (9, 20, 50, 200) | same order on the daily EMAs (today's value moves with the live price) | the reverse |

When an EMA set is out of order (mixed) it gives no vote. The daily set also shows a 50×200
golden/death-cross tag, for information. At least **4 of 7** votes on one side, and more than the other
side, puts the stock in that list. Set `MIN_DIRECTIONAL_VOTES = 5` for a stricter list. To drop an EMA
vote, set `EMA_STACK_VOTE = False` or `DAILY_EMA_STACK_VOTE = False`. The **vote score (out of 9)** is the
number of votes plus two strength checks: **ADX ≥ 20** (a real trend, not chop) and
**Day RVOL ≥ 1.5×** (more volume so far today than usual at this time of day). Each list is ranked by
score, then ADX, and the top 5 are marked **TOP**.

Stocks go to *Neutral & filtered* when their votes are mixed, or when they fail the
tradability filters: 14-day ATR below 1.5% of price, 20-day average turnover below `MIN_AVG_TURNOVER_CR` (off by default),
or when they're outside the optional price band (`MIN_PRICE` / `MAX_PRICE`, judged on the previous
close). Stocks outside the band also get no volume-spike or breakout alerts.

## Alert centre

All alerts, of every type, are created on the server when something **changes** and saved in
`data/market.sqlite`. Nothing fires because you refreshed the page, and a restart neither loses nor
repeats an alert.

| Severity | What | Examples |
|---|---|---|
| **CRITICAL** | the data can't be trusted | feed disconnected or prices stale for 10 s, credentials rejected, the app's own loop failing |
| **HIGH** | strong setups | a stock qualifies for Strong Momentum or Early Breakout, setup score crosses 80, a confirmed breakout |
| **MEDIUM** | indicator events | Sector Leaders qualifies, a candidate loses eligibility, Day RVOL crosses 2.5×, stock or sector RS turns positive, top 10% of the sector, MACD bullish cross, VWAP reclaim/loss, unconfirmed breakout, ⚡ volume spike, data failures |
| **LOW** | information | candidate removed after the grace period, requalified, feed recovered |

- **Why it fired:** each alert's message gives the reason and the values (RVOL, stock vs sector, sector
  RS, MACD, RSI, VWAP distance, setup score…); hover it for the full snapshot taken at that moment.
- **Noise control:** indicator alerts cover only candidates and stocks with a setup score of at least 50,
  fire on a rising edge with a re-arm level (e.g. RVOL must fall below 2.0× before a second 2.5× alert),
  and have a per-stock cooldown. Repeated data failures fold into one alert with a count.
- **Alert bar and centre:** every alert goes to the bar at the bottom of the page, which shows the newest
  one and stays out of the way when closed. Open it (click, 🔔 badge or <kbd>A</kbd>) for the alert centre:
  filter by severity, setups vs system, strategy, symbol and date (older days come from the database),
  show only unread ones, and mark one (*Mark as read*) or all shown as read. Its open / closed state and height are
  remembered. The 🔔 header badge counts unread CRITICAL and HIGH alerts. System alerts are grey with a
  SYSTEM tag.
- **Pop-ups, sound, notifications:** chosen per alert type and minimum severity in *Alert settings*
  (stored in this browser). Pop-ups over the page are for CRITICAL only by default (or *nothing*). Sound
  is off until you switch it on; it plays whether the bar is open or closed, at most one sound every 2.5 s
  in a burst (CRITICAL always). The sound is a soft bell by default: one high chime for a bullish alert, a
  lower, longer one for a bearish alert, and a double chime for CRITICAL. *Alert settings → Sound* switches
  to the old beeps; **▶ Play** plays the three. Notifications need your permission and are sent while the tab is in the
  background.
- **From the terminal:** `.venv/bin/python history.py alerts --days 1 --severity HIGH CRITICAL --unacked`

Every rule, threshold and example is in
[technical_indicators_calculations.md §22](technical_indicators_calculations.md#22-alert-centre-rules-severity-deduplication);
change them in `config.ALERT_RULES`. **Alerts are informational: they are not buy or sell instructions.**

## How breakouts work

A breakout fires **once per stock per level per day**, the moment the live price
crosses the level by more than 0.05%. Levels: **OR High/Low** (only after 09:30),
**PDH/PDL** (previous day's high and low) and **52W High/Low**.

- Stocks that are already past a level when you start the app don't alert. Only a fresh cross alerts.
- Each alert shows five checks: MACD, DMI, ADX, RVOL and VWAP agreeing with its direction.
  **Confirmed** means at least 4 of 5 agree; confirmed breakouts are HIGH severity, others MEDIUM.
  Tick *Breakouts: only confirmed ones* in *Alert settings* to cut the noise.
- When the tab is in the background you also get a desktop notification and a count in the tab title.

### Volume-confirmed breakout

Every stock also gets a **price · volume** state from its last 3 completed 1-min candles
(`screener/pricevol.py`), shown as a badge next to Bar RVOL in the tables and in the stock detail:

| Badge | Price | Volume | Meaning |
|---|---|---|---|
| ↑↑ green | rises | rises | stronger breakout confirmation |
| ↑↓ amber | rises | falls | caution: the rise isn't backed by volume |
| ↓↑ red | falls | rises | stronger selling pressure |
| ↓↓ grey | falls | falls | weak selling pressure |

"Rises / falls" means a price move of at least 0.2% over those candles, and their average volume at least
1.5× (or at most 0.8×) the 20 candles before (`PV_BARS`, `PV_PRICE_MIN_PCT`, `PV_VOLUME_UP`, `PV_VOLUME_DOWN`).
A **breakout alert** judges it on the minute the breakout happens in, at that minute's volume pace so far,
and says so in its text, e.g. *Volume: price ↑ volume ↑ (+1.9% on 12× volume, this minute so far):
stronger breakout confirmation*. A breakout (or breakdown) backed by volume is **HIGH**
(`ALERT_RULES.breakout.volume_confirmed_high`); one on falling volume says *caution*.

### Breakout watch (before the break)

A breakout alert fires once the level has broken. **Breakout watch** (`screener/watch.py`) gives a heads-up
*before*, from the 1-min candles, and keeps score of how often a breakout really followed:

- **Coiling** (LOW alert): price at most 1.5% below a level (opening-range high, previous day high, 52-week
  high or today's high) that has been **tested at least twice**, while the last 5 candles have **shrunk to half**
  the size of the 20 before them. Sellers are drying up under the level.
- **Pressing** (MEDIUM alert): price at most 0.3% below the level, the last 3 candles traded at least 1.2×
  the volume of the 20 before them, and price is above VWAP.

Only stocks that pass the hard filters are watched, one signal of a kind per stock per level (and none within
15 minutes), none after 15:10. Every signal is saved (`watch_signals` table) and measured for 10 minutes: did
price clear the level by the breakout buffer, how fast, and the best and worst move in that time.

The **Breakout watch** tab lists the day's signals with what followed, and the **hit rate** today, over the
last 7 days and since the start (pick a date to see an older day). For DWARKESH on 27 Nov it would have said at 09:33 *coiling 0.89% below PDH 46.30: tested 2 times
(09:24, 09:28)*, four minutes before the 09:37 breakout.

Read the hit rate after 2–3 weeks, not 2–3 days, and compare it with chance: on the simulated demo (a random
walk) about 4 in 10 "coiling" stocks touch their level within 10 minutes anyway. A heads-up is a reason to
look at the chart, not to buy; many coils break down instead. Thresholds: Settings → Breakout watch; the
two alert types can be switched off or re-graded under Alerts. In watchlist mode it needs the 1-min candles
(`RVOL_SPIKE_ENABLED` with `RVOL_SPIKE_INTERVAL_MIN = 1`, the default). Details and the formulas:
`technical_indicators_calculations.md` §20.1.

#### Breakout watch report: the signals against chance

```bash
.venv/bin/python history.py watch-report                        # Windows: scripts\run.bat history.py watch-report
.venv/bin/python history.py watch-report --from 2026-12-01 --to 2026-12-19 --no-open
```

The report (`screener/watch_report.py`) compares the saved signals with **similar stocks that had no signal**,
because a stock sitting just under a level crosses it fairly often anyway. It reads only the database (no
Dhan requests) and writes `data/reports/breakout-watch-FROM_TO.html`, which it opens in the browser.

- **Both groups are measured the same way**, from the stored 5-min candles: each candle close from 09:30 to
  15:10 of a filter-passing stock under a resistance zone (the watch's own levels, at most 1.5% away) is a
  sample. A signal is measured from the first candle close after it. Every other sample is a no-signal sample,
  except the minutes just after one of that stock's signals.
- **Matched:** each signal is compared with no-signal samples just as far below their level, moving as much
  (quiet / normal / lively) and at the same time of day. The **edge** is the signals' break-out rate minus
  that expected rate, with a 95% range. If the range includes 0, the signals can't be told apart from chance yet.
  A verdict needs about 30 signals.
- **By stock** and **Every signal** list the stocks by name: each stock's signals and how they went, and every
  signal with its time, level, distance and result, filtered by stock or signal type (click a stock in the first
  table). A few signals per stock show which stocks fired, not that one stock's signals are better.
- It also shows how often *any* stock near a level breaks out (by distance, volatility and time of day) and the
  live measure from the `watch_signals` table. The live measure counts breaks inside the signal's own candle,
  which the 5-min comparison can't see; those signals are listed as left out.
- The default period is the days with signals. The no-signal side uses only those days. Run it after a few weeks
  of live mode, and again as data builds up. It ranks the signals; it isn't a trading result (no costs, entries or exits).

#### Breakout model, step 1: does it predict more than the obvious?

```bash
.venv/bin/python -m pip install -r requirements.txt            # once: scikit-learn (Windows: scripts\run.bat -m pip install -r requirements.txt)
.venv/bin/python history.py model-test                         # Windows: scripts\run.bat history.py model-test
.venv/bin/python history.py model-test --from 2026-01-01 --fold-days 20 --min-train-days 60 --no-open
```

A learning experiment (`screener/breakout_model.py`): can a model trained on the stored candles give better odds
that a stock just under a level breaks it within 10 minutes? It reads only the database (no Dhan requests), takes a
few minutes on a year of history and writes `data/models/breakout-model-test-FROM_TO.html`.

- **Data:** the Breakout watch report's points (every 5-min close of a liquid EQ stock under a level at most 1.5%
  away) with 25 features known at that close: distance and type of the level, tests, squeeze, volume, VWAP, the
  day's change and range, ATR, NIFTY 50 and market breadth. Label: a high in the next 10 minutes cleared the level.
- **Walk-forward:** blocks of 20 days, each predicted by models trained only on the days before it, so every
  prediction is for a day the model never saw.
- **Yardstick:** a *distance model* that knows only how far below the level the stock is, how much it moves and
  the time of day. Much of a short-term "breakout" is mechanics (a stock 0.01% under a level needs a 0.06% tick),
  so the question is what the other features add. Gradient boosting and logistic regression use all the features.
- **Scores:** the error removed against the yardstick (95% range from resampling whole days), AUC (ranking; 0.5 =
  a coin) and the break rate of the top 10% each one ranks highest, plus block-by-block results and which
  features the model leans on.
- **First result on the Mac's history** (254 days, 1.18 million points): the distance model alone ranks with AUC
  0.904; all 25 features 0.908, removing 1.7% more error (95% range 1.4–2.0%), better in 10 of 10 blocks. Real but
  small: most of what is predictable is how close the stock is. Step 2 (a rule-based trade on the top picks, after
  costs) is the test that matters. The app runs without scikit-learn; only this command needs it.

## Scanning every NSE stock (WebSocket feed)

`app.py --universe nse` takes every **NSE equity share** from Dhan's instrument list and subscribes
them all on **one Dhan WebSocket connection**, in Quote mode. Dhan allows 5,000 instruments per
connection and 100 per subscribe message.

An NSE stock here means: exchange NSE, cash segment, instrument type **ES (equity share)**, and a
stock series. In Dhan's list on 24-Nov-2026 that gives **3,213 stocks**:

| Series | Stocks | What it means | What you get |
|---|---|---|---|
| EQ | 2,419 | normal, intraday allowed | everything |
| BE / BZ | 180 / 32 | trade-for-trade, delivery only | live data and ⚡ alerts, tagged `BE`/`BZ`, listed under *filtered* |
| SM / ST / SZ | 479 / 102 / 1 | SME platform, traded in lots | live data and ⚡ alerts, tagged, listed under *filtered* |

The same list also has 361 ETFs and 22 NSE test instruments in the EQ series, plus thousands of
bonds and G-secs. These are excluded. To change which series count as stocks, or which get the full
treatment, edit `NSE_STOCK_SERIES` and `INTRADAY_SERIES` in `config.py`.

| What | Which stocks | Where it comes from |
|---|---|---|
| Price, day volume, day open/high/low, VWAP, % change, relative strength | **all** (3,213) | WebSocket Quote packets (VWAP = Dhan's average trade price), prev close packet |
| 1-min candles → **Bar RVOL ⚡ alerts** | **all** | built from the ticks (as in the reference project) |
| PDH/PDL, 52-week levels, ATR, turnover (the filters) | **all** | daily candles over REST, loaded in the background, cached in SQLite |
| MACD, +DI/−DI, ADX, Day RVOL, opening range → **bullish/bearish lists, breakout alerts** | the **800 most active stocks that pass the filters** (`DEEP_SCAN_MAX`), by *expected turnover today*: the 20-day average, or today's traded value so far scaled to a full day, whichever is larger. A stock already in keeps its place unless a newcomer is 25% ahead (`DEEP_SCAN_KEEP_MARGIN`); re-picked every minute | 5-min candles over REST, fetched right after each 5-min candle closes (+5 s): strategy candidates first, then the stocks with the biggest 1-min volume bursts in that candle (from the feed), then by turnover. A whole pass of 800 takes about 3½ minutes at Dhan's rate |

Why not the full indicator scan for all 3,213? That would need about 3,200 REST requests every
5 minutes (more than 13 minutes per pass at Dhan's rate). Stocks that fail the turnover and ATR
filters (or aren't EQ series) would land in *Neutral & filtered* anyway. They still get live prices and ⚡ spike alerts.

- **Daily history.** The first run downloads 990 days of daily candles for every stock, enough
  for a settled daily EMA200; each morning it then tops up yesterday's candle for each stock. Either
  way that's about 3,200 requests. Each one waits about a second for Dhan's answer, so the app keeps 4
  in flight at once (`HISTORY_WORKERS`) and finishes in about **14 minutes** (one at a time took ~55).
  Load order: your priority list (`nifty50.txt`), then EQ stocks by today's traded value from the live
  feed (the busiest, often the movers, first), then BE/SME. The full indicator scan doesn't wait for
  the whole load: it starts on the stocks already loaded and shares every step with it. Those requests
  don't have to happen at 09:00: the nightly backfill stores each day's final daily candle, and from 08:00
  the app fetches whatever is still missing, so the 09:00 load normally reads the database in seconds
  (7.7 s for 3,221 stocks measured on a Mac). Started after about 08:40 with nothing stored overnight,
  it falls back to the requests above. Stocks join the lists as their history loads; the banner shows progress.
- **Keep the Mac awake.** A sleeping Mac freezes the whole screener: no prices, no candles, no
  alerts. In live mode the app runs macOS `caffeinate -i` while it's open (`PREVENT_SLEEP`), so the Mac
  doesn't idle-sleep; the display can still turn off. Closing the lid on battery still sleeps it. After
  any pause the app raises a HIGH *Computer asleep* alert with the times, shows a banner and reconnects
  the feed at once. If the 5-min refresh makes no progress for 2 minutes while the market is open
  (network or Dhan trouble), you get a CRITICAL *Indicator refresh* alert and an INDICATORS BEHIND
  badge; every Dhan request gives up after 30 s (`API_REQUEST_DEADLINE_SECONDS`), DNS lookups included.
- **Bar RVOL needs 20 live candles**, so spike alerts begin about 21 minutes after the feed connects.
  Start the app before 09:15 to have them from 09:35. The candle the feed connected in is ignored
  because it's partial. After a reconnect, volume traded while disconnected is not dumped into one
  candle, so a reconnect never causes a fake spike.
- **Noise control.** A ⚡ alert needs the spike candle to trade at least ₹25 lakh
  (`RVOL_ALERT_MIN_BAR_VALUE`), which filters out thinly traded stocks. Breakout alerts only fire for
  stocks that pass the filters (`BREAKOUT_ALERTS_REQUIRE_FILTERS`). With this many stocks, ticking
  *Breakouts: only confirmed ones* in *Alert settings* is recommended.
- **Dashboard.** Each table shows the top 100 (`DASHBOARD_MAX_ROWS`) with the full count. Use the
  search box to find any stock.
- **API usage.** About 3,200 daily requests a day (the night before, or from 08:00), then one request per full-scan stock every 5 minutes, plus
  NIFTY 50 and the sector indices every minute while the market is open. That's about **12 × `DEEP_SCAN_MAX` + 660 an
  hour**: 800 stocks ≈ 10,260 an hour, over Dhan's limit of **10,000 an hour** (Dec 2026: 5/s, 1,000/min,
  10,000/hour, 1,00,000/day per account); 600 ≈ 7,900; 500 ≈ 6,700. The app no longer gets refused for it (it
  waits for room, see [Dhan request limits](#dhan-request-limits-and-the-nightly-backfill)), but at 800 the scan
  falls a little behind every hour, so **600** is the better setting. The WebSocket itself isn't counted per request.
- **Feed health.** The header badge shows the connection, how many instruments are streaming, and
  packets per second. The feed reconnects automatically, backing off up to 30 s. A "token expired"
  or "not subscribed" disconnect stops it and shows a red banner.

## Volume-spike alerts (Bar RVOL)

The method comes from the reference `intraday_scanner` project (`src/engines/rvol_engine.py`):

```
Bar RVOL = volume of the latest completed 1-min candle
           / average volume of the 20 completed candles before it
```

- Only **completed** candles count: a candle still forming is never compared.
- The bands match the reference: LOW below 0.8, NORMAL below 1.2, HIGH below 2.0, VERY HIGH 2.0 or more.
  The *Bar RVOL* column marks VERY HIGH values and shows ⚡ above 2.5×.
- An **alert fires when Bar RVOL is greater than 2.5×**. It goes to the alert centre and the database,
  and pops up as a toast (unless you switch that type off in *Alert settings*). Green or red on the
  alert is the spike candle's own direction.
- Every candle completed since the previous refresh is checked, so a slow refresh can't skip a spike.
- **Start time.** The 20-candle look-back runs into the previous session (as in the reference).
  So before 09:35, each candle is compared with yesterday's closing minutes, and almost any busy
  day looks like a spike at the open. By default (`RVOL_ALERT_FROM = "auto"`) alerts therefore start
  from the 09:35 candle, the first whose average is entirely from today. Set `"09:15"` to alert
  from the first candle.
- **No repeats.** At most one alert per stock every 10 minutes. Candles that finished more than
  5 minutes ago don't alert, for example when you start the app mid-session.
- **Delay.** Candles are fetched every 60 s, so an alert arrives about 1–1.5 minutes after the
  spike candle closes.
- **Three different RVOLs.** *Day RVOL* (today's total volume vs the same time on the previous 20
  sessions) still drives the score. *5m RVOL* compares the last 5-min candle with the same time slot on
  those sessions. *Bar RVOL* catches sudden bursts, such as block deals or news.

Settings: `RVOL_ALERT_THRESHOLD`, `RVOL_SPIKE_INTERVAL_MIN`, `RVOL_SPIKE_LOOKBACK_BARS`,
`RVOL_ALERT_FROM`, `RVOL_ALERT_COOLDOWN_MIN`, `RVOL_ALERT_MAX_AGE_MIN` and `RVOL_SPIKE_ENABLED`
in `config.py`.

## Backtesting

`backtest.py` replays saved history through the **same** indicator, relative-strength, filter,
strategy and score code as the dashboard, one 5-minute candle close at a time, and simulates a long
trade whenever a strategy starts qualifying. **It is a simulation on past data with your
assumptions, not a prediction, and it never places orders.**

```bash
.venv/bin/python backtest.py --demo                        # simulated history: checks the tool, means nothing about markets
.venv/bin/python backtest.py                               # your SQLite history, NIFTY 50 stocks, no network
.venv/bin/python backtest.py --from 2026-09-01 --to 2026-11-23 --strategies early_breakout
.venv/bin/python backtest.py --stop-atr 2 --target-r 2 --exit-on-lost 2 --slippage-bps 5
.venv/bin/python backtest.py --variant "RVOL 2.0: STRATEGIES.strong_momentum.cum_rvol_min=2.0; STRATEGIES.sector_leaders.cum_rvol_min=2.0"
```

**What you need first.** At least 11 sessions of 5-min candles for the stocks, NIFTY 50 and the NSE
sector indices (RVOL compares with 10 earlier sessions; sector RS needs the index candles). Your
database starts with what the dashboard has cached. For a meaningful test, fetch more once, outside
market hours: `.venv/bin/python history.py backfill --watchlist nifty50.txt --days 180` (the NIFTY 50 stocks, NIFTY 50 and the 10 sector
indices; about 300 Dhan requests, around 2 minutes). Without index candles, Strong Momentum and Sector Leaders
can't qualify, and the report says so. `--fetch` makes `backtest.py` fill gaps from Dhan itself.

**How a trade is simulated**

- **Signal:** a strategy starts qualifying at a candle's close (decided from candles up to that close only).
- **Entry:** the next candle's open plus slippage. No entries after 14:45; one trade per strategy, stock and day.
- **Exits (user-defined examples, not recommendations):** stop at 1.5 × the 5-min ATR, optional target
  (`--target-r`), optional exit after N closes without qualifying (`--exit-on-lost`), square-off at 15:15.
  Candle highs and lows decide stops and targets; if both are touched in one candle, the stop counts.
- **Costs:** brokerage (₹20 or 0.03% per order), STT, exchange and SEBI charges, stamp duty and GST,
  plus 3 bps slippage per side, all in `config.BACKTEST["costs"]`. These approximate Indian intraday
  equity charges at the time of writing: **check your broker's current charge sheet** and set your own.
- **Size:** ₹1,00,000 per trade (`--capital`).

**What you get** (printed, saved as `data/backtests/<id>.md` / `.json`, in the `backtest_runs` /
`backtest_trades` tables, and on the dashboard's **Backtests** page, <http://127.0.0.1:8050/backtests>):
trades, win rate, average net return with a 95% interval, expectancy in ₹, profit factor, maximum
drawdown, average MFE / MAE (how far trades went for and against you), exit reasons, and breakdowns by
time of day, setup score, sector and exit. Each is shown **in-sample** (the first 70% of sessions) and
**out-of-sample** (the rest), for every variant.

**How to read it**

- Pick settings using the **in-sample** sessions only, then judge them on the **out-of-sample** ones.
  A variant that wins in-sample but not out-of-sample (highlighted on the page) was probably fitted to noise.
- **Fewer than 30 trades** (⚠) are too few to tell skill from luck. If the 95% interval includes 0, the
  test hasn't shown an edge either way.
- Don't tune to the latest session, and remember costs: many small intraday edges disappear after them.

**Limitations:** decisions are made at candle closes (the live screener also reacts between closes, and
its 30-second candidate confirmation becomes "held at the close"); today's stock list and sector mapping
are used for the whole period (survivorship bias); 5-min candles can't show the order of moves inside a
candle; liquidity and partial fills aren't modelled.

## Tuning

Every threshold lives in `config.py`, including the candle interval, opening-range length,
MACD/DMI periods, filters, the vote and score rules, breakout buffer and polling rates.
Treat each value as a hypothesis to test, not a rule.

## Known limitations

- The WebSocket client is tested against a fake Dhan server (connect, subscribe batches,
  binary packets, reconnect, token-expiry disconnect) and its packet decoding matches the
  official `dhanhq` SDK, but it has not yet been run against the real Dhan feed.

- Exchange holidays come from `nse_holidays.csv`, which you update each December when NSE publishes
  the next year's list (the 2026 rows were cross-checked from two broker pages; verify them against NSE's circular).
- Breakouts trigger on price ticks, not candle closes, so some will reverse straight away
  (false breakouts). A good exercise is to add a candle-close confirmation option.
- Indicators ignore the still-forming candle, so they lag a live chart by up to one candle (by design).
- Day RVOL averages the previous 20 sessions (`RVOL_LOOKBACK_SESSIONS`). To have them, the screener
  loads 35 calendar days of 5-min candles per stock (`WARMUP_CALENDAR_DAYS`). That's one request per
  stock, and an existing database tops up the extra days once. With fewer than 10 past sessions (e.g. a
  recent listing) Day RVOL and 5m RVOL show "—".
- Demo-mode prices are random walks. They exercise the code but teach nothing about real markets.
- The strategies and setup-score weights are the spec's **initial** values. None of them has been
  backtested yet (step 7), so treat a qualified candidate as "worth a look", not as a signal.
- The strategies are long-side only, as in the spec. Bearish setups appear only on the votes tab.
- Strategies need intraday indicators, so in all-NSE mode only the full-scan stocks (the 800 most active by
  expected turnover today, among those that pass the filters) can qualify.
- Alerts appear in the browser only while the dashboard is open; email / Telegram channels aren't built
  (the alert centre has a `sinks` hook for them).
- The alert thresholds, scopes and cooldowns are first guesses. Expect to tune them after a few live
  sessions (`ALERT_RULES`).

## News Intelligence

The **📰** icon in the header (with the number of unread alerts; or press <kbd>E</kbd>) opens the News window: World and India news,
read every 5 minutes from 32 public feeds, turned into events and the NSE stocks they may concern.

- **One alert per event**, however many papers report it, with every article linked.
- **Possible stocks:** companies the news names, and companies in the business it is about, with the relationship (direct or
  indirect), a relevance score and the reason. *"Delhi plans 6,130 electric buses"* lists JBMA and OLECTRA (makers), TMCV, ASHOKLEY
  (through Switch Mobility) and EICHERMOT (joint venture), and says that nothing has been awarded.
- **Certainty:** planned, expected, rumoured and confirmed are told apart.
- **Market check** from the screener's own readings: confirms, disagrees or pending, and who in the group reacts.
- **Switch** in its *Settings* tab, without a restart. Unread alerts stay.

Your own feeds: `news_sources.json` (copy `news_sources.example.json`). Themes and companies: `company_relationships.json`.
Rules, not a language model: they can misread a story, and relevance is not a chance of profit. Everything else, including how each
source is read: [docs/news-intelligence.md](docs/news-intelligence.md).

## Announcements window (NSE corporate filings)

The **📢 Announcements** window (from its icon in the header, which shows the unread count) labels the companies' filings on
NSE bullish or bearish with a rule engine, and alerts you to the new ones (`screener/announcements.py`,
`static/js/announce.js`). It reads NSE's public RSS of corporate announcements (the file nseindia.com
links as its "Corporate announcements" RSS) with a plain download: no Dhan request, nothing scraped.

- **When:** every 15 minutes (`ANNOUNCE_INTERVAL_MIN`) between **05:00–09:15** and **15:30–23:00** IST,
  every day (`ANNOUNCE_WINDOWS`), plus a check at startup inside those times and **Check now** in the
  window (works any time). No checks during market hours or overnight. A check missed while the
  computer slept is made on waking if it's still inside a window.
- **What it keeps:** filings of listed stocks: the company name matched to `watchlist.csv`, or the NSE
  symbol at the start of the attachment's file name. Mutual-fund NAVs (most of the feed), debt issuers
  and REITs are skipped.
- **Rules:** `announcement_rules.json`, checked top to bottom: *bullish* / *bearish* rules with a weight (1 weak,
  2 moderate, 3 strong), *watch* (important, direction unknown: results, fund raising, mergers, exchange
  questions) and *ignore* (routine: NAVs, newspaper ads, trading window, investor meets, debt filings…).
  A filing's score = bullish weights − bearish weights. Phrases are plain words with `*` (any ending), `~`
  (words in between) and `re:` (a regular expression); the file explains them. Edit it while the app
  runs: it's reloaded at the next check, the filings already there are re-labelled, and a mistake is
  shown in the window (the last good rules stay in use). The window's **rules** link lists them.
- **Duplicates removed:** the same filing seen again (same link), the same text filed twice, the XBRL copy
  NSE asks for next to most PDF filings, and one piece of news filed under several categories (e.g. a
  resignation filed as *Resignation*, *Change in Management* and its XBRL copy). They're folded into one
  line ("also filed 16:20 XBRL").
- **Grouped per stock:** every filing a stock makes between one session's open and the next open is one
  card, so two filings for a stock are one alert. Filings after 09:15 belong to the next session; Friday
  evening's to Monday's. The window shows today's session until 15:30, then the next one; older ones are
  in its date list.
- **Alerts:** a card alerts when it has a filing whose sentiment is in `ANNOUNCE_ALERT_ON` (bullish, bearish)
  with a score of at least `ANNOUNCE_MIN_WEIGHT` (2), and the stock is inside your price band
  (`ANNOUNCE_PRICE_BAND`, using `MIN_PRICE` / `MAX_PRICE`). A new alert beeps once per check (with the
  dashboard's sound switch on, and the window's 🔔), flashes the window and opens it (untick *open on new
  alerts* to stop that). Weaker filings, *watch* ones and stocks outside the band are under the Bullish /
  Bearish / Other tabs.
- **Search:** the box at the top of the window finds a stock or a word in the session's filings: symbol,
  company, sector, subject, filing text or rule name. Several words must all match (`tata order`). The tab
  counts show the matches under each tab, and the search also finds stocks outside your price band. It
  stays while you change tabs or the session date; <kbd>Esc</kbd> in the box clears it.
- **Using the window:** click 📢 or press **N** to open it, – or **N** to put it back; drag it by the title bar
  (double-click resets the place). A filing stays unread until you press *Mark as read* on its card, or *Mark all as
  read*. It opens by itself for new alerts only if you tick *open on new alerts*. Symbols the
  screener follows open the stock detail panel; *filing ↗* opens the PDF on NSE.
- **Where it opens:** left in the top half of the screen, the window hangs from its title bar and opens
  downwards; in the bottom half it sits on its bottom edge and opens upwards. Either way it is only as tall as
  the room there (the list scrolls), so the title bar stays on screen and you can always close it again. The
  same goes for the My watchlist windows, and the window you last clicked comes in front of the others.
- **Settings page:** *Announcements* (all of the above; switching it off needs a restart). Kept for 30 days
  (`ANNOUNCE_KEEP_DAYS`) in the database's `announcements` table (schema v10).

These are keyword rules: they tell you what *kind* of news a filing is (an order win, a buyback, an
auditor resigning), not how big it is. An order worth 1% of sales and one worth half the company both
score +2, so open the filing before reading anything into it. NSE's feed holds the current day only and
restarts at midnight: a filing made between 23:00 and midnight is never seen by a check (the next is at
05:00), and filings made during market hours (there are many) show up at 15:30.

## My watchlist (your own stocks and their news)

**My watchlist** is your own list of stocks to follow, separate from `watchlist.csv` (the stocks the screener
scans). Any listed NSE stock can be on it, also one the screener doesn't scan (it then gets news only, no
chart). It is saved in `data/my_watchlist.json` (the demo uses `my_watchlist.demo.json`), so every browser
and the app window share it, and `scripts/backup.sh` keeps a copy.

- **Add or remove a stock:** the **☆ Add to My watchlist** button on a stock's chart panel (★ = on it; click
  again to take it off), the ☆ on an Announcements card, or the box at the top of the window (type a symbol
  or part of the company name and pick a suggestion). **×** at the end of a row removes it.
- **The window:** a violet window, opened from **★** in the header (<kbd>W</kbd> opens or closes it,
  drag it by its title bar, double-click resets the place; see [where it opens](#announcements-window-nse-corporate-filings)).
  It is a table of your stocks, one row each, with the same live columns as the screener's tables: setup score,
  strategies, LTP, Chg %, RVOL, vs Sector, Sector RS, MACD, RSI, DMI · ADX, VWAP %, EMA 5m and Break. Click a
  column to sort, a symbol to open its chart panel. A stock the screener doesn't scan is marked *not scanned*
  and has news only (dashes in the indicator columns).
- **📢 beside the symbol** (*📢 3 · 1 new*: its items in the last 3 days, and how many are new) opens that
  stock's news in a window of its own, top right; *📢 all news* under the table opens everyone's. ✎ next to
  it sets the words its headlines are matched on (below). The news window lists the news of the last 3 days
  (`MY_WATCHLIST_DAYS`), newest first, under *All · Filings · Headlines*; <kbd>Esc</kbd> or × closes it:
  - **NSE filings** from the [Announcements window](#announcements-window-nse-corporate-filings)'s feed:
    every filing that isn't routine, of any strength (bullish, bearish, *watch* and other), inside or outside
    your price band. Duplicates are folded the same way.
  - **Headlines** from the [News](#news-intelligence) feeds that name the company: its name without
    "Limited" (*Tata Motors*, *Bharti Airtel*; for "… India Limited" also without "India"), or the symbol in
    capitals (*TATAMOTORS*, *ITC*). **✎** on a stock sets your own words instead, e.g. *TCS, Tata Consultancy*
    or *L&T*, any case, whole words; *Company name* goes back to the default.
- **New items:** an item is new when the app first sees it after you added the stock. A new one flashes
  the ★ icon, opens the news window if you ticked *open on new news*, plays its own chime (three rising notes, or two quick beeps with the
  *beep* sound; the dashboard's sound switch and the window's 🔔 must be on) and, while the tab is in the
  background, sends a desktop notification if you allowed them. Closing a stock's news window or its
  *Mark as read* marks that stock's news read; *Mark all as read* in the title bar marks everyone's.
- **Nothing extra is downloaded:** it reads the filings and headlines the app already fetches, at their
  times (Announcements every 15 minutes 05:00–09:15 and 15:30–23:00; News every `NEWS_POLL_MINUTES`).
  No Dhan requests. Up to 100 stocks (`MY_WATCHLIST_MAX`).

Headlines are matched by name, so an article that only says "the Tata group company" or "RIL" is missed
until you add that word, and a common word in a company name can match unrelated news. Read the item
before acting on it.

## Intraday signal scanner (candlestick patterns with confirmation)

A plugin you switch on and off while the app runs (**📡 Signals** in the header, or Settings → Signal scanner).
It checks the stocks of NIFTY 500, NIFTY MIDCAP 150 and NIFTY SMALLCAP 250 (from NSE Indices' official files,
duplicates removed, priced below ₹1000) for a **candlestick pattern on a completed candle** (60 min by default;
5, 15 and 30 too) and lists it when the readings agree:

- **Bullish confirmed:** a bullish pattern, RVOL ≥ 2.5 (the candle vs the same candle of the last 20 sessions),
  MACD above its signal, RSI > 50, ADX ≥ 20 with +DI > −DI, price above VWAP, stronger than NIFTY 50 and than
  its sector. **Bearish confirmed** is the mirror image. EMA 9 > 20 > 50 adds points.
- **Developing:** the pattern and the volume are there, something else isn't yet; the window says what.
- 16 patterns: Bullish / Bearish Engulfing, Hammer, Shooting Star, Morning / Evening Star, Three White Soldiers,
  Three Black Crows, Piercing Line, Dark Cloud Cover, Bullish / Bearish Marubozu, Tweezer Bottom / Top, Inside
  Bar (a signal only once a close breaks the mother candle) and Doji (neutral, never a signal on its own).
- A score of 0–100 from configurable weights: Strong from 80, Moderate from 65. With the default weights a
  confirmed signal always scores 80 or more.

**Using it:** click **📡 Signals: OFF** → switch *Intraday Signal Scanner* ON. It is saved, so it starts with the
app next time. *Open scanner window* (or <kbd>I</kbd>) shows the five tabs: Bullish confirmed, Bearish confirmed,
Developing bullish, Developing bearish and Signal history. Click a header to sort, double-click a row for the
chart; tick the candle sizes to scan at the top. Closing the window doesn't stop the scanner; **Stop** pauses it
(still ON), **OFF** stops it and frees its memory. An error stops only the scanner (**Restart** retries).

**No extra Dhan requests:** it reads the candles in `data/market.sqlite`, the screener's full scan and the live
feed. Each confirmed signal is saved once to the `intraday_signals` table, with its values when it qualified.
Every pattern goes to `candlestick_patterns`. The rules, the formulas and every setting are in
[docs/intraday-signal-scanner.md](docs/intraday-signal-scanner.md).

A rule set, not a forecast: for learning, not advice.

## Stop-loss and target levels

A plugin you switch on and off while the app runs: tick **Enable Automatic Stop-Loss / Target Price Identification** above
the stock tables. Each listed stock then gets an entry, a stop-loss, one or two targets, risk and reward per share, the
RRR, the methods used, a confidence score and a status, right after its *Chg %*.

- **Stop-loss methods:** Swing High / Low, VWAP, EMA, ATR, Breakout Candle. **Target methods:** Support / Resistance,
  Fibonacci Extension, Risk-Reward, Chart Pattern. Choose one of each, or *Automatic*: every method is tried and the best
  valid pair wins (weights in Settings). Prices are never averaged; hover a cell for the reasons.
- **Valid** needs at least 1:2 (configurable), a stop at most 2% away and no major support / resistance before the target.
  Otherwise the stock is **Invalid**, with the reason: no target is made up. **Pending** = candles or prices missing or old.
  In quiet markets most stocks are Invalid.
- **Intraday only:** no new levels after 14:45, targets must be reachable before the 15:15 square-off, and a trade still
  marked as entered then shows *Square off*. Both times are settings.
- **✓** marks a trade you took: its levels are frozen for the day and the stop never moves away. A note, not an order.
- **OFF** stops the calculations only; the last levels stay, greyed. Everything else in the app is unaffected.

Direction: BUY for strategy candidates, otherwise the vote bias. No Dhan requests, and **it never places an order**.
Confidence is not a probability of profit. Rules, settings and examples: [docs/risk-levels.md](docs/risk-levels.md).

## Trade setups

The **Trade setups** tab finds LONG and SHORT setups with three strategies (Morning Breakout, Pullback Continuation, High-Volume Breakout): a
15-minute trend, a signal on a completed 5-minute candle, and an entry only when price crosses the trigger. It then follows the stop, three targets
and the exit, and keeps the results. OFF until you tick **Find trade setups**; strategies and thresholds change without a restart. **It never places
an order.** `backtest_setups.py` tests the same code on your saved candles; with the default settings it lost money after costs, so treat it as a
learning tool. Rules, results and limits: [docs/trade-setups.md](docs/trade-setups.md).

## Stock Discovery

**🔎 Discovery** in the header opens a page that scores every scanned stock on five signals (company news, volume, breakout, relative strength, participation) and sorts them into
stages: early, momentum confirmed, entry ready, in a trade. It also has the companies' **quarterly results** from their own NSE filings, with growth and charts, and your watchlist with
notes, tags and alerts. *What happened after* measures how the finds went. No Dhan requests, no orders. Rules, limits and how to add past quarters: [docs/stock-discovery.md](docs/stock-discovery.md).

## Access-token auto-renewal

Dhan access tokens last 24 hours. Dhan's `RenewToken` call swaps a token that's **still valid** for a
new 24-hour one and expires the old one at once. The app makes that call itself
(`screener/token_manager.py`, live mode only) and switches to the new token without a restart: the REST
client, the live feed (it reconnects in about a second), log masking and `.env` all get it.

**When it renews** (IST, every day; change it on the Settings page under *Access token*, or in `config.py`):

| Rule | Setting | Default |
|---|---|---|
| At each of these times, if the token is at least an hour old | `TOKEN_RENEW_TIMES`, `TOKEN_RENEW_MIN_AGE_MINUTES` | 08:00 and 15:40; 60 min |
| When the app starts, if less than this is left | `TOKEN_RENEW_ON_START_HOURS_LEFT` | 12 hours |
| When the app stops (Ctrl+C), so the next start has about 24 hours | `TOKEN_RENEW_ON_EXIT` | on |
| At any time, when less than this is left (a missed schedule) | `TOKEN_RENEW_SAFETY_MINUTES` | 60 min |
| After a failure, until the token expires | `TOKEN_RENEW_RETRY_MINUTES` | every 5 min |
| All of the above | `TOKEN_AUTO_RENEW` | on |

A time missed while the computer slept is caught up when it wakes. Times before the app started aren't
(the startup rule covers those).

**What that means in practice**

- **App left running:** fully automatic.
- **Started every trading morning, stopped after the close:** automatic. The renewal when you stop it
  carries the token to the next morning, and the start renews it again.
- **A weekend or holiday with the app stopped** (or the computer off for more than a day): the token
  expires and Dhan won't renew an expired token. Generate a new one on web.dhan.co and put it in `.env`.

**Where to see it:** the header's **token … left** badge (hover for the plan and the last result), the
*Access token* panel on the Settings page (with **Renew now**), `/api/token`, `/health`, and alerts of
type *Access token*: LOW when it's renewed, CRITICAL when a renewal fails, the token expires, or the
new token couldn't be saved to `.env`.

**Things to know**

- Renewing expires the old token **everywhere**. A `history.py` or `backtest.py` still running with it
  fails; they read `.env` when they start, so run them again. Use one renewal mechanism only; a second
  one (a cron job, another copy of the app) would expire this app's token.
- `.env` is rewritten safely (temporary file, then swapped in) with mode 600; other lines are kept. The
  token is never logged or sent to the browser. An environment variable `DHAN_ACCESS_TOKEN` overrides
  `.env` when the app starts, so don't set one if you use auto-renewal.
- Dhan's docs say `RenewToken` works for tokens generated on Dhan Web. They don't show the reply format
  (the app accepts the likely field names) or say whether a renewed token can be renewed again (forum
  users say it can). The first real renewal confirms both: check the *Access token* alert.

## Operations, diagnostics and security

- **[docs/OPERATIONS.md](docs/OPERATIONS.md):** the daily routine, `manage.py check` diagnostics, the
  JSON logs (`logs/screener.jsonl`, with request and cycle ids, credentials redacted), the holiday calendar,
  backups and restore, the recovery playbook with its test plan, and troubleshooting.
- **[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md):** what's protected and how (no order endpoints,
  credentials never logged or sent to the browser, local-only server, cross-site and clickjacking guards,
  content-security policy), with the findings: make `.env` private (`chmod 600 .env`) and move to a
  supported Python (3.9 is end-of-life).

```bash
.venv/bin/python manage.py check      # everything in place? token expiry, database, calendar, logs …
scripts/backup.sh                     # database + settings + data files -> backups/<timestamp>/
```

## Project layout

```
app.py                  FastAPI server (pages, JSON API, /ws push), CLI, starts the engine thread
launch.py               the desktop icon: starts the screener if it isn't running, then opens its app window
manage.py               `check` (diagnostics) and `backup`
pyproject.toml          package metadata, dependencies, console scripts, pytest settings
scripts/                setup.sh, start.sh, demo.sh, backup.sh (macOS / Linux); setup.bat, start.bat, demo.bat,
                        backup.bat, check.bat, run.bat, install_shortcuts.bat / .ps1 (desktop icon) (Windows)
nse_holidays.csv        NSE trading holidays and special sessions (update each December)
history.py              backfill / status / export / alerts / watch-report / model-test for the SQLite history
backtest.py             replay saved history through the strategies (simulation only) and save a report
config.py               all thresholds and settings (+ .env loader)
universe.py             builds watchlist.csv: NSE lists + NSE sectors + Dhan IDs + Dhan Company Info (build / update / report)
watchlist.csv           every NSE stock with its sector (generated; the app updates it every morning)
nifty50.txt             small symbol list (NIFTY 50) for REST mode and tests
screener/indicators.py  EMA, MACD + states, RSI, ATR, +DI/-DI/ADX, VWAP, opening range, RVOL, Bollinger, OBV, MFI, CPR
screener/engine.py      metrics, classification, breakout tracker, polling loop
screener/strategies.py  the three strategies: gates, reason codes, missing-data policy
screener/scoring.py     the 100-point setup score (bounded components, effective denominator)
screener/candidates.py  candidate lifecycle (new / active / weakening / removed) and its events
screener/alerts.py      alert centre: transition rules, severity, dedup / cooldown, feed monitor, persistence
screener/watch.py       Breakout watch: coiling / pressing a level before the break, and the measured hit rate
screener/watch_report.py  Breakout watch report: the signals against similar stocks without one (HTML)
screener/breakout_model.py  breakout model step 1: dataset, walk-forward test against simple yardsticks (HTML)
screener/announcements.py  NSE corporate announcements: feed, rule engine, duplicate folding, per-stock cards, schedule
screener/mywatchlist.py My watchlist: your own stocks (data/my_watchlist.json), their filings and the headlines naming them
screener/signal_scanner/  Intraday signal scanner plugin: plugin / controller (lifecycle), service, candles, patterns,
                        relative strength, qualification, scoring, repository, universe, API (docs/intraday-signal-scanner.md)
announcement_rules.json the bullish / bearish / watch / ignore rules for announcements (edit it)
screener/dhan_client.py read-only DhanHQ v2 client (instruments, candles, LTP, company info)
screener/dhan_budget.py the shared Dhan request budget: per-second/minute/hour/day counts in data/dhan_usage.sqlite, shared pause
screener/backfill.py    history backfill (history.py and the nightly run): incremental download, schedule, retries
screener/universe.py    stock list + sector assignment (downloads, joins, Dhan→NSE sector crosswalk, daily update + diff)
screener/stocklist.py   08:00 stock-list update: schedule, catch-up, retries, reload of the running screener
screener/relative_strength.py  horizon returns, sector RS vs Nifty, stock vs sector, breadth
sector_indices.csv      NSE sector -> NSE sector index (or composite), versioned
screener/demo_client.py simulated market with the same interface
screener/store.py       SQLite schema and queries (candles, alerts, snapshots, candidates, evaluations)
screener/cache.py       wraps a client: serves candles from SQLite, fetches only missing ranges
screener/live_feed.py   Dhan WebSocket client, binary packet decoder, 1-min candle builder, demo feed
screener/live_engine.py all-NSE mode: live rows for every stock + background history / deep scan
screener/push.py        WebSocket deltas: keyed state, per-browser change tracking, one shared snapshot per tick
screener/settings.py    editable-settings schema, validation, live apply, data/settings.json
screener/market_calendar.py  trading days, holidays, special sessions, market phase
screener/clock.py       the IST clock (independent of the computer's timezone)
screener/app_window.py  opens the dashboard in an Edge / Chrome app window (no address bar), else a browser tab
screener/logs.py        console + JSON-lines logging, correlation ids, secret redaction
screener/token_manager.py  access-token auto-renewal: schedule, RenewToken call, .env rewrite, hot swap
screener/backtest.py    causal features, candle-close replay, trade simulation, costs, metrics, reports
static/index.html       dashboard page; static/css/app.css; static/js/app.js (state, tables, alerts, detail)
static/manifest.webmanifest, static/icons/  the app's name, colours and icon (window, taskbar, shortcuts)
screener/risk_management/   stop-loss and target levels (plugin); static/js/risk.js is its dashboard part
screener/news_intelligence/   news events -> stocks -> alerts (plugin); static/js/newsintel.js is its window
screener/ticks.py        NSE price steps per stock (Dhan's instrument list, else the bands)
static/js/plan.js       the chart panel's stop loss & target strip (measurements: screener/trade_plan.py)
static/js/chart.js      SVG candle / volume / RVOL / MACD / RSI / ADX chart for the stock panel
static/js/announce.js, static/js/mywatchlist.js  the floating Announcements and My watchlist windows
static/js/scanner.js    the 📡 Signals header control and the Intraday signals window
static/js/floatwin.js   dragging and placing those windows (top half opens downwards, bottom half upwards)
static/settings.html    settings page (static/js/settings.js)
static/backtests.html   saved backtest runs (static/js/backtests.js)
static/how-to-read.html the How to read guide to the whole app (static, no scripts)
tests/                  pytest suite
```
