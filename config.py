"""All tunable settings in one place. Edit freely - every threshold here is a
starting point to test, not a proven rule."""
from __future__ import annotations

import os
import warnings
from pathlib import Path

# macOS' system Python is built with LibreSSL; urllib3 warns about it on every start. Harmless for
# Dhan's HTTPS endpoints, so keep the console quiet.
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "market.sqlite"   # candles, instrument IDs and alerts (live mode only)
WATCHLIST_FILE = ROOT / "watchlist.csv"    # every NSE stock + sector; build with: python universe.py build
NIFTY50_FILE = ROOT / "nifty50.txt"         # small list for REST mode and tests
REST_MAX_SYMBOLS = 100                      # larger watchlists use the WebSocket feed automatically
SECURITY_ID_OVERRIDES = ROOT / "security_ids_override.csv"
HOLIDAY_FILE = ROOT / "nse_holidays.csv"   # NSE trading holidays + special sessions (update each December)
LOG_DIR = ROOT / "logs"                     # JSON-lines logs (rotated), see screener/logs.py
LOG_LEVEL = "INFO"


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines) so credentials never live in code."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")

# --- Dhan credentials (from environment or .env - never hard-code them) -------
DHAN_CLIENT_ID = os.getenv("DHAN_CLIENT_ID", "")
DHAN_ACCESS_TOKEN = os.getenv("DHAN_ACCESS_TOKEN", "")

# --- Access-token auto-renewal (screener/token_manager.py) ----------------------
# Dhan tokens last 24 h; Dhan's RenewToken call swaps the current (still valid) token for a new 24-hour
# one and expires the old one at once. The running app renews at these times and switches to the new
# token without a restart; it also saves it in .env. Live mode only. All times IST, every day.
TOKEN_AUTO_RENEW = True
TOKEN_RENEW_TIMES = ("08:00", "15:40")  # pick times the app is usually running, a few hours apart
TOKEN_RENEW_ON_EXIT = True              # also renew when the app stops, so the next start has ~24 h left
TOKEN_RENEW_ON_START_HOURS_LEFT = 12.0  # at startup, renew if less than this many hours are left
TOKEN_RENEW_SAFETY_MINUTES = 60         # renew at any time when less than this is left (missed schedule)
TOKEN_RENEW_MIN_AGE_MINUTES = 60        # skip a scheduled / exit renewal when the token is younger than this
TOKEN_RENEW_RETRY_MINUTES = 5           # after a failed renewal, try again this often until the token expires
TOKEN_VALIDITY_HOURS = 24               # Dhan's token lifetime (used when the token has no "issued at")
TOKEN_RENEW_URL = "https://api.dhan.co/v2/RenewToken"

# --- News: the collector (screener/news.py) and News Intelligence (screener/news_intelligence/) --------------
# Public RSS feeds; only the headline, time, the publisher's short summary and the link are read. "group": World,
# India or India markets. "interval_min": this feed less often than NEWS_POLL_MINUTES. Sites without a usable feed of
# their own come through Google News searches (every 15 min: Google refuses more). More feeds: news_sources.json.
NEWS_ENABLED = True             # collecting, analysing and alerting; switchable while the app runs
NEWS_POLL_MINUTES = 5           # 0 = only at NEWS_FETCH_TIMES
NEWS_FETCH_TIMES = ("06:00", "08:00", "10:00", "12:00", "14:00", "18:00", "20:00", "22:00")
NEWS_KEEP_DAYS = 3
NEWS_SOURCES_FILE = ROOT / "news_sources.json"              # your own feeds (see docs/news-intelligence.md)
NEWS_COMPANIES_FILE = ROOT / "company_relationships.json"   # themes and which listed companies are exposed to them
_GN = "https://news.google.com/rss/search?hl=en-IN&gl=IN&ceid=IN:en&q="


def _google(name: str, group: str, query: str, **kw) -> dict:
    return {"name": name, "group": group, "url": _GN + query, "google": True, "interval_min": 15, **kw}


NEWS_FEEDS = [
    # India
    {"name": "Trade Brains", "group": "India", "url": "https://tradebrains.in/feed/"},
    _google("Upstox", "India", "site:upstox.com/news+when:1d", publisher_is_feed=True),
    _google("Moneycontrol", "India", "site:moneycontrol.com/news/business/economy+when:1d", publisher_is_feed=True),
    {"name": "Economic Times", "group": "India", "url": "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms"},
    {"name": "ET Industry", "group": "India", "url": "https://economictimes.indiatimes.com/industry/rssfeeds/13352306.cms"},
    {"name": "ET Markets", "group": "India", "url": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"},
    {"name": "Mint", "group": "India", "url": "https://www.livemint.com/rss/economy"},
    {"name": "Mint Companies", "group": "India", "url": "https://www.livemint.com/rss/companies"},
    {"name": "Mint Industry", "group": "India", "url": "https://www.livemint.com/rss/industry"},
    {"name": "Business Standard", "group": "India", "url": "https://www.business-standard.com/rss/economy-102.rss"},
    {"name": "BS Companies", "group": "India", "url": "https://www.business-standard.com/rss/companies-101.rss"},
    {"name": "BS Industry", "group": "India", "url": "https://www.business-standard.com/rss/industry-217.rss"},
    {"name": "CNBC-TV18", "group": "India", "url": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/business.xml"},
    _google("Financial Express", "India", "site:financialexpress.com+when:1d", publisher_is_feed=True),
    {"name": "Business Upturn", "group": "India", "url": "https://www.businessupturn.com/feed/"},
    {"name": "NDTV Profit", "group": "India", "url": "https://www.ndtvprofit.com/stories.rss"},
    # official
    {"name": "DD India", "group": "India", "url": "https://ddindia.co.in/feed/"},
    _google("PIB", "India", "site:pib.gov.in+when:1d", publisher_is_feed=True, official=True),
    {"name": "Ministry of Heavy Industries", "group": "India", "official": True, "interval_min": 60, "url": "https://heavyindustries.gov.in/rss.xml"},
    {"name": "RBI press releases", "group": "India", "official": True, "url": "https://www.rbi.org.in/pressreleases_rss.xml",
     "title_excludes": r"auction|result|money market operations|weekly statistical|reserve money|lending facility|"
                       r"variable rate|treasury bill|government securities"},          # routine market operations
    # world
    _google("Reuters", "World", "site:reuters.com+when:1d", publisher_is_feed=True),
    {"name": "Bloomberg Markets", "group": "World", "url": "https://feeds.bloomberg.com/markets/news.rss"},
    {"name": "Bloomberg Economics", "group": "World", "url": "https://feeds.bloomberg.com/economics/news.rss"},
    {"name": "CNBC Economy", "group": "World", "url": "https://www.cnbc.com/id/20910258/device/rss/rss.html"},
    {"name": "CNBC World", "group": "World", "url": "https://www.cnbc.com/id/100727362/device/rss/rss.html"},
    {"name": "BBC Business", "group": "World", "url": "https://feeds.bbci.co.uk/news/business/rss.xml"},
    {"name": "BBC World", "group": "World", "url": "https://feeds.bbci.co.uk/news/world/rss.xml"},
    {"name": "Al Jazeera", "group": "World", "url": "https://www.aljazeera.com/xml/rss/all.xml",
     "link_contains": "/economy/"},                      # its only feed covers everything: keep the economy section
    # India markets (mostly about individual stocks)
    {"name": "Mint Markets", "group": "India markets", "url": "https://www.livemint.com/rss/markets"},
    {"name": "BS Markets", "group": "India markets", "url": "https://www.business-standard.com/rss/markets-106.rss"},
    {"name": "CNBC-TV18 Markets", "group": "India markets", "url": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml"},
    _google("Moneycontrol Markets", "India markets", "site:moneycontrol.com/news/business/markets+when:1d", publisher_is_feed=True, title_excludes=r"forum"),
]
NEWS_SOURCES = tuple(f["name"] for f in NEWS_FEEDS)     # the ones switched on (Settings page)
# Alerts
NEWS_ALERT_MIN_PRIORITY = "medium"      # critical, high, medium or low
NEWS_ALERT_MIN_RELEVANCE = 50           # the most relevant stock must reach this (0-100)
NEWS_ALERT_MAX_AGE_HOURS = 6            # older news read for the first time is listed without an alert
NEWS_CRITICAL_VALUE_CR = 1000           # a confirmed contract / policy of at least this (Rs crore) is critical ...
NEWS_HIGH_VALUE_CR = 250                # ... and of this, high
NEWS_SHOW_MIN_RELEVANCE = 35            # stocks below this aren't listed
NEWS_MAX_STOCKS = 10                    # per event
NEWS_READ_POLICY = "manual"             # alerts count as read only when you mark them ("manual") or when you open the window ("open")
NEWS_ICON_PLACE = "header"              # header, left or right (floating at the edge of the screen)
NEWS_RELEVANCE_WEIGHTS = {"business": 30, "company": 20, "event": 15, "financial": 15, "source": 10, "freshness": 10}
# Market confirmation, from the screener's own rows
NEWS_CONFIRM_SECONDS = 30
NEWS_CONFIRM_MIN_MOVE_PCT = 0.5
NEWS_CONFIRM_MIN_RVOL = 1.5

# NSE corporate announcements (screener/announcements.py): the dashboard's floating Announcements window.
# NSE's public RSS of filings, labelled bullish / bearish by the rules in announcement_rules.json (edit it:
# the app reloads it at the next check). Checked every ANNOUNCE_INTERVAL_MIN minutes, only inside
# ANNOUNCE_WINDOWS (IST, every day): nothing during market hours or 23:00-05:00.
ANNOUNCE_ENABLED = True
ANNOUNCE_URL = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
ANNOUNCE_RULES_FILE = ROOT / "announcement_rules.json"
ANNOUNCE_INTERVAL_MIN = 15
ANNOUNCE_WINDOWS = ("05:00-09:15", "15:30-23:00")
ANNOUNCE_ALERT_ON = ("bullish", "bearish")     # also "watch": results, fund raising, mergers (direction unknown)
ANNOUNCE_MIN_WEIGHT = 2         # alert when the rules' score is at least this (1 weak, 2 moderate, 3 strong)
ANNOUNCE_PRICE_BAND = True      # alert only for stocks inside MIN_PRICE / MAX_PRICE (when a band is set)
ANNOUNCE_KEEP_DAYS = 30

# My watchlist (screener/mywatchlist.py): your own stocks, separate from watchlist.csv, added and removed on the
# dashboard (☆) and saved in data/my_watchlist.json. Its violet window lists their filings and the headlines
# that name them, and chimes for new ones.
MY_WATCHLIST_DAYS = 3           # filings and headlines of the last N days
MY_WATCHLIST_MAX = 100          # stocks on it at most

# --- Daily stock-list update (screener/stocklist.py) ---------------------------
# Every morning: download NSE's stock lists + Dhan's instrument list, rebuild watchlist.csv (new listings in,
# delisted stocks out, series and name changes) and switch the running screener to it, without a restart.
# Also reloads watchlist.csv when it changes on disk (e.g. after `python universe.py build`).
STOCKLIST_UPDATE_ENABLED = True
STOCKLIST_UPDATE_TIMES = ("08:00",)   # IST, every day; a time missed while the app was off or asleep runs at start / wake
STOCKLIST_INFO_PER_RUN = 100          # Dhan Company Info (sector) requests per update: new stocks first, then the oldest
STOCKLIST_INFO_MAX_AGE_DAYS = 30      # a saved Company Info answer is refreshed after this many days (within the limit)
STOCKLIST_MAX_REMOVED_PCT = 2.0       # refuse an update that would drop more than this % of the list (bad download)
STOCKLIST_KEEP_BACKUPS = 14           # previous watchlist.csv copies kept in data/sources/backups

# --- Polling ------------------------------------------------------------------
LTP_POLL_SECONDS = 5            # live prices: Dhan quote API allows 1 req/sec, 1000 instruments/req
CANDLE_POLL_SECONDS = 60        # indicator refresh: one intraday-candle request per stock
CLOSED_MARKET_POLL_SECONDS = 300
DATA_API_MAX_PER_SECOND = 4     # Dhan's FAQ: Data APIs allow 5 requests/sec - stay just below

# --- Dhan request budget (screener/dhan_budget.py) ------------------------------
# Dhan's Data API limits per account (Dhan support, Dec 2026). Over any of them Dhan refuses with HTTP 429
# / DH-904. The app, history.py, universe.py and backtest.py count their requests in data/dhan_usage.sqlite
# and wait for room instead of being refused; after a refusal they all pause together.
DATA_API_LIMITS = {"second": 5, "minute": 1000, "hour": 10000, "day": 100000}
REQUEST_BUDGET_FRACTION = 0.9       # use at most 90% of each limit (the rest covers clock drift, other tools)
REQUEST_BACKGROUND_FRACTION = 0.7   # background work (the nightly backfill) only while each window is under 70%
REQUEST_BACKGROUND_DAY_MAX = 35000  # ... and at most this many background requests per IST day (a trading day
                                    # of the screener needs ~50,000-60,000 at 600 stocks in the full scan)
REQUEST_PAUSE_MAX_SECONDS = 60      # after refusals the shared pause doubles from 2 s up to this

# --- Nightly history backfill (screener/backfill.py) -----------------------------
# While the app runs: every evening after a trading day, download the day's candles for every stock the
# screener follows (plus NIFTY 50 and the sector indices) into data/market.sqlite, as `history.py backfill`
# does. Incremental: a normal night is ~2 requests per stock (~45 min for ~3,200 stocks); the first run
# fills BACKFILL_INTRADAY_DAYS of 5-min candles (a few hours, continued the next night if not finished).
BACKFILL_ENABLED = True
BACKFILL_START = "21:00"        # IST; a start missed while the app was off runs when it is up, until the stop
BACKFILL_STOP = "08:00"         # IST; a run still going stops here (and continues the next night), so the
                                # 09:00 daily load and the scan find Dhan's hourly limit unused
BACKFILL_WORKERS = 2            # series downloaded at once (each waits ~1 s for Dhan's answer)
BACKFILL_INTRADAY_DAYS = 365    # 5-min history kept (backtests, the chart, RVOL baselines)
BACKFILL_DAILY_DAYS = 1825      # daily history kept (5 years)
BACKFILL_INTERVALS = (5,)       # intraday candle sizes downloaded
# The night run fetches each stock's daily candle once it is final (from 18:00), so the 09:00 daily-history
# load reads the database in seconds. On a trading morning, from DAILY_PREFETCH_START until 09:00, the
# screener fetches whatever is still missing (the PC was off overnight, or Dhan hadn't published a candle).
DAILY_PREFETCH_ENABLED = True
DAILY_PREFETCH_START = "08:00"  # IST, before 09:00

# --- Candles / indicators -----------------------------------------------------
CANDLE_INTERVAL_MIN = 5         # Dhan supports 1, 5, 15, 25, 60
WARMUP_CALENDAR_DAYS = 35       # 5-min history: indicator warm-up + Day RVOL baseline (20 sessions + holidays)
RVOL_LOOKBACK_SESSIONS = 20     # previous sessions averaged for "normal" volume at this time of day
OPENING_RANGE_MIN = 15
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
MACD_CROSS_LOOKBACK_BARS = 3
EMA_PERIODS = (9, 20, 50, 200)  # trend EMAs on the same 5-min candles
EMA_SLOPE_BARS = 3              # EMA20 slope over this many completed candles
RSI_PERIOD = 14
RSI_SLOPE_BARS = 3
ADX_SLOPE_BARS = 3              # "ADX rising" compares with this many candles ago
ADX_STRONG_MIN = 25             # spec 4.7: ADX > 20 developing trend, > 25 stronger trend (display only)
MACD_CONTEXT_INTERVAL_MIN = 15  # MACD on 15-min candles for trend context (spec 4.5)
INTRADAY_ATR_PERIOD = 14        # ATR on 5-min candles, shown as % of price

# "Stop loss & target" in the chart panel (screener/trade_plan.py, static/js/plan.js). A calculator, not advice.
STOP_PLAN = {
    "swing_bars": 10,              # swing low / high = the extremes of the last N completed 5-min candles today
    "min_atr": 1.0,                # a chart level counts for the stop when it is this far from the entry ...
    "max_atr": 3.0,                # ... up to this far (x the 5-min ATR); the nearest one is used
    "cushion_atr": 0.25,           # the stop sits this far beyond that level
    "fallback_atr": 1.5,           # no such level, or "ATR only": this far from the entry (as BACKTEST's stop)
}
VWAP_SLOPE_MINUTES = 15         # VWAP slope window
VWAP_CROSS_BUFFER_PCT = 0.1     # price must clear VWAP by this % ...
VWAP_CONFIRM_SECONDS = 60       # ... and stay there this long before a reclaim / loss counts
RVOL_MIN_SESSIONS = 10          # fewer valid past sessions -> RVOL "unavailable" (spec 4.1)
CANDLE_RVOL_THRESHOLD = 2.0     # same-slot 5-min candle RVOL highlight (spec 4.2 default)
CUM_RVOL_THRESHOLD = 2.5        # cumulative RVOL highlight / primary filter (spec 4.1)
BB_PERIOD, BB_STD = 20, 2.0     # optional: Bollinger Bands
BB_SQUEEZE_LOOKBACK, BB_SQUEEZE_PCTL = 120, 0.10   # squeeze = bandwidth in its lowest 10% of 120 candles
MFI_PERIOD = 14                 # optional: Money Flow Index
OBV_TREND_BARS = 10             # optional: OBV rising / falling over this many candles
SAVE_INDICATOR_SNAPSHOTS = True # store each completed 5-min evaluation in SQLite (indicator_snapshots)
EMA_CROSS_FAST, EMA_CROSS_SLOW = 9, 20   # "9x20" crossover tag
EMA_CROSS_LOOKBACK_BARS = 3
DAILY_EMA_PERIODS = (9, 20, 50, 200)          # daily EMAs; today's value moves with the live price
DAILY_EMA_CROSS_FAST, DAILY_EMA_CROSS_SLOW = 50, 200   # "50x200" golden / death cross tag
DAILY_EMA_CROSS_LOOKBACK_DAYS = 5
DAILY_EMA_STACK_VOTE = True                   # daily stack up = bullish vote, down = bearish, mixed = none
DMI_PERIOD = 14
DAILY_ATR_PERIOD = 14
AVG_TURNOVER_DAYS = 20
DAILY_HISTORY_DAYS = 990        # ~680 sessions: settles the daily EMA200; still one Dhan request per stock

# --- Filters (stocks failing these go to the "filtered" table) -----------------
MIN_AVG_TURNOVER_CR = 0.0       # 20-day average turnover, Rs crore; 0 = off (no turnover filter)
MIN_ATR_PCT = 1.5               # 14-day ATR as % of price

# --- Bullish / bearish classification -----------------------------------------
# Directional votes: price vs VWAP, MACD vs signal, +DI vs -DI, relative strength vs
# benchmark, price vs opening range, and (EMA_STACK_VOTE) the EMA 9/20/50/200 stack.
EMA_STACK_VOTE = True           # stack up = bullish vote, stack down = bearish, mixed = no vote
MIN_DIRECTIONAL_VOTES = 4       # of 7 (fewer if an EMA vote is switched off); 5 gives a stricter list
RS_MIN_PCT = 0.2                # stock % change minus benchmark % change
# Two strength checks add to the score: trend strength and participation.
ADX_TREND_MIN = 20.0
RVOL_MIN = 1.5
TOP_N = 5

# --- Breakout alerts ----------------------------------------------------------
BREAKOUT_BUFFER_PCT = 0.05      # price must clear the level by this % to count
MIN_CONFIRMATIONS = 4           # of 5 (MACD, DMI, ADX, RVOL, VWAP) to label an alert "confirmed"

# --- Breakout watch (screener/watch.py): a heads-up BEFORE a breakout, and how often one followed ------
# Coiling (LOW alert): price at most WATCH_MAX_DIST_PCT below a resistance level (opening-range high,
# previous day high, 52-week high, today's high) that was tested WATCH_MIN_TESTS times, while the last
# WATCH_SQUEEZE_BARS 1-min candles shrank to WATCH_SQUEEZE_RATIO of the 20 before them.
# Pressing (MEDIUM alert): at most WATCH_PRESS_DIST_PCT below the level, the last WATCH_PRESS_BARS candles'
# volume at least WATCH_PRESS_VOLUME x the 20 before, and price above VWAP.
# Every signal is saved with what happened in the next WATCH_OUTCOME_MINUTES: the dashboard's Breakout
# watch tab shows the hit rate. Give it 2-3 weeks before reading anything into it.
WATCH_ENABLED = True
WATCH_MAX_DIST_PCT = 1.5        # coiling: price at most this far below the level
WATCH_TOUCH_PCT = 0.15          # a test: a candle's high within this % of the level (its low at or under it)
WATCH_MIN_TESTS = 2
WATCH_SQUEEZE_BARS = 5          # coiling: the recent candles ...
WATCH_SQUEEZE_RATIO = 0.5       # ... average high-low range at most this x the 20 candles before them
WATCH_PRESS_DIST_PCT = 0.3      # pressing: price at most this far below the level
WATCH_PRESS_BARS = 3            # pressing: the recent candles' average volume ...
WATCH_PRESS_VOLUME = 1.2        # ... at least this x the 20 candles before them
WATCH_MIN_AVG_BAR_VALUE = 5_00_000   # Rs traded per 1-min candle on average: skips illiquid stocks
WATCH_COOLDOWN_MIN = 15         # at most one signal of a kind per stock in this window
WATCH_OUTCOME_MINUTES = 10      # a hit = price cleared the level by BREAKOUT_BUFFER_PCT within this
WATCH_UNTIL = "15:10"           # no new signals after this (IST)

# --- Stop-loss and target levels (screener/risk_management/): a plugin, OFF until you switch it on -----------
# Entry, stop-loss, targets, RRR and a confidence score for the listed stocks. Suggestions, never orders; no Dhan
# requests. The multiples and weights are starting values, not tested for profitability. See docs/risk-levels.md.
RISK_ENABLED = False
RISK_STOP_METHOD = "auto"        # auto, swing, vwap, ema, atr, breakout
RISK_TARGET_METHOD = "auto"      # auto, support_resistance, fibonacci, risk_reward, chart_pattern
RISK_RRR = 2.0                   # the Risk-Reward method's target: 1 : this
RISK_MIN_RRR = 2.0               # a setup below this is INVALID
RISK_TIMEFRAME = 5               # candle size measured (minutes): 5 or 15
RISK_BUFFER_MODE = "atr"         # room beyond a level: "atr" (RISK_BUFFER_ATR) or "percent" (RISK_BUFFER_PCT)
RISK_BUFFER_ATR = 0.25
RISK_BUFFER_PCT = 0.10
RISK_SWING_LEFT = 3              # a swing: beyond this many candles before it ...
RISK_SWING_RIGHT = 3             # ... and after it (it is confirmed once these have completed)
RISK_SWING_MIN_ATR = 0.5         # ... after a move of at least this x ATR on both sides
RISK_VWAP_MAX_ATR = 2.5          # VWAP further away than this isn't used
RISK_EMA_PERIODS = (9, 20, 50)
RISK_ATR_PERIOD = 14
RISK_ATR_MULT = 1.5              # 0.5 - 4.0
RISK_BREAKOUT_BARS = 12          # a breakout candle closes beyond this many candles before it ...
RISK_BREAKOUT_MAX_AGE = 12       # ... and it (or a chart pattern's break) is at most this many candles old
RISK_MIN_SL_ATR = 0.5            # a closer stop is inside normal noise
RISK_MAX_SL_PCT = 2.0            # a stop further than this % of the price is rejected
RISK_MIN_TARGET_ATR = 1.0
RISK_MAX_TARGET_ATR = 12.0
RISK_MAJOR_LEVEL = 0.7           # support / resistance this strong (0-1) may not stand before a target
RISK_MAX_STALE_CANDLES = 2       # the newest completed candle may be missing by this many
RISK_LAST_ENTRY = "14:45"        # intraday: no new levels after this (IST; as BACKTEST's last_entry) ...
RISK_EXIT_TIME = "15:15"         # ... and positions are squared off by this; targets must be reachable before it
RISK_NET_COSTS = False           # also show the RRR after costs (BACKTEST["costs"], capital_per_trade)
RISK_TRAIL_STOP = False          # entered trades: let the stop follow the price (only ever closer)
RISK_REFRESH_SECONDS = 5
RISK_STOP_WEIGHTS = {"swing": 30, "atr": 25, "vwap": 20, "ema": 15, "breakout": 10}           # Automatic; 0 = never
RISK_TARGET_WEIGHTS = {"support_resistance": 35, "risk_reward": 30, "fibonacci": 20, "chart_pattern": 15}

# --- Trade setups (screener/trade_setups/, docs/trade-setups.md): three strategies on 5-min candles, a 15-min trend
# filter and 1-min entries, followed to the exit. Recommendations only, never an order. The entry cut-off and square-off
# are RISK_LAST_ENTRY / RISK_EXIT_TIME. Untested starting values: run backtest_setups.py before trusting any of them.
SETUPS_ENABLED = False
SETUPS_STRATEGIES = {
    "morning_breakout": {"enabled": True, "direction": "both", "rvol_min": 2.0, "adx_min": 20, "adx_required": False, "require_vwap": False,
                         "require_trend": False, "require_rs": False, "start": "09:30", "until": "11:30", "consol_bars": 4, "consol_max_atr": 4.0,
                         "buffer_atr": 0.05, "max_extension_atr": 0.5, "expiry_min": 20, "retest": True, "entry_volume": 0.0,
                         "stop_method": "structure", "stop_buffer_atr": 0.25, "min_rr": 1.5, "t1": 1.0, "t2": 2.0, "t3": 3.0},
    "pullback": {"enabled": True, "direction": "both", "rvol_min": 1.5, "adx_min": 20, "adx_required": False, "require_vwap": True,
                 "require_trend": True, "require_rs": False, "start": "09:45", "until": "14:30", "pullback_bars": 6,
                 "buffer_atr": 0.05, "max_extension_atr": 0.5, "expiry_min": 15, "entry_volume": 0.0,
                 "stop_method": "swing", "stop_buffer_atr": 0.25, "min_rr": 1.5, "t1": 1.0, "t2": 2.0, "t3": 3.0},
    "volume_breakout": {"enabled": True, "direction": "both", "rvol_min": 2.5, "adx_min": 20, "adx_required": False, "require_vwap": True,
                        "require_trend": False, "require_rs": True, "start": "09:45", "until": "14:30", "consol_bars": 6, "consol_max_atr": 3.0,
                        "buffer_atr": 0.05, "max_extension_atr": 0.5, "expiry_min": 20, "retest": True, "entry_volume": 0.0,
                        "stop_method": "structure", "stop_buffer_atr": 0.25, "min_rr": 1.5, "t1": 1.0, "t2": 2.0, "t3": 3.0},
}
SETUPS_WEIGHTS = {"rvol": 15, "adx_di": 15, "macd": 10, "ema": 10, "vwap": 10, "rsi": 10, "rs": 15, "price_action": 15}
SETUPS_MIN_CONFIDENCE = 0        # a confirmed signal below this isn't followed (0 = all)
SETUPS_BOOK_1 = 0.5              # share of the position booked at target 1 ...
SETUPS_BOOK_2 = 0.3              # ... and at target 2; the rest at target 3 or the trailing stop
SETUPS_BREAKEVEN = True          # after target 1 the stop moves to the entry price
SETUPS_TRAIL = "ema9"            # then follows: ema9, swing or off (only ever closer)
SETUPS_ATR_STOP_MULT = 1.5       # the "atr" stop method
SETUPS_MIN_STOP_ATR = 0.5        # a closer stop is moved out to this
SETUPS_MAX_STOP_PCT = 2.0        # a stop further than this % of the price: no setup
SETUPS_MAX_PER_DAY = 2           # per stock, strategy and direction
SETUPS_WATCH_MAX = 40            # rows without a signal yet: only the highest confidence ones are listed
SETUPS_KEEP_MINUTES = 45         # finished setups stay in the table this long
SETUPS_REFRESH_SECONDS = 1

# --- Stock Discovery (screener/discovery/, docs/stock-discovery.md) and quarterly results (screener/financial_results/).
# Everything but the two downloads below comes from what the screener already measures. Weights and limits are untested
# starting values from the spec.
DISCOVERY_ENABLED = True
DISCOVERY_WEIGHTS = {"catalyst": 20, "volume": 25, "breakout": 20, "relative_strength": 20, "participation": 15}
DISCOVERY_SIGNALS = {"catalyst": True, "volume": True, "breakout": True, "relative_strength": True, "participation": True}
DISCOVERY_CATALYST_WEIGHTS = {"financial": 30, "business": 20, "novelty": 15, "order_value": 15, "source": 10, "market": 10}
DISCOVERY_UNIVERSE = "all"         # all (in the scan), nifty500, midcap150, smallcap250 or watchlist (My watchlist only)
DISCOVERY_MIN_PRICE = 0.0
DISCOVERY_MAX_PRICE = 0.0          # 0 = no limit
DISCOVERY_MIN_TURNOVER_CR = 1.0    # average traded value a day, Rs crore
DISCOVERY_NEAR_PCT = 0.5           # price this close to a level = approaching it (PRE_BREAKOUT)
DISCOVERY_EARLY_RVOL = 1.5
DISCOVERY_EARLY_MAX_MOVE = 4.0     # % today: after a bigger move it isn't early any more
DISCOVERY_MOMENTUM_RVOL = 2.0
DISCOVERY_FRESH_HOURS = 24
DISCOVERY_ALERT_SCORE = 85         # an alert when a stock with a stage reaches this score (0 = none)
DISCOVERY_REFRESH_SECONDS = 5
DELIVERY_ENABLED = True            # NSE's daily delivery file, once per session in the evening
DELIVERY_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{day}.csv"
RESULTS_ENABLED = True             # NSE's feed of quarterly results (its 20 newest filings) and each filing's XBRL file
RESULTS_FEED_URL = "https://nsearchives.nseindia.com/content/RSS/Integrated_Filing_Financials.xml"
RESULTS_POLL_MINUTES = 5
RESULTS_STRONG_GROWTH = 20         # % growth that counts as strong

# --- Intraday signal scanner (screener/signal_scanner/): a plugin, OFF until you switch it on ---------------
# Candlestick pattern + RVOL + MACD + RSI + ADX/DI + VWAP + EMA + relative strength (vs NIFTY 50 and the stock's
# sector) on completed candles of the chosen timeframes, for the stocks of the chosen NSE indices under a maximum
# price. It only reads what the screener already has (the live feed, the screener's rows, the database): no new
# subscriptions, and no Dhan requests unless SIGNAL_SCANNER_FETCH_HISTORY is on. Switched on / off, started,
# stopped and restarted from the dashboard (the 📡 Signals control) while the app runs. Every value below can be
# changed in Settings → Signal scanner without restarting the app; a change of the universe, the timeframes or
# the history fetch restarts only the scanner. The rules are documented in docs/intraday-signal-scanner.md.
SIGNAL_SCANNER_ENABLED = False
SIGNAL_SCANNER_UNIVERSE = ("NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250")   # NSE index constituent files
SIGNAL_SCANNER_MAX_PRICE = 1000.0          # only stocks below this price (Rs); 0 = no limit
SIGNAL_SCANNER_TIMEFRAMES = (60,)          # candle sizes scanned (minutes): 5, 15, 30, 60; 60 = 09:15, 10:15, ...
SIGNAL_SCANNER_PATTERNS = (
    "Bullish Engulfing", "Hammer", "Morning Star", "Three White Soldiers", "Piercing Line", "Bullish Marubozu",
    "Tweezer Bottom", "Bearish Engulfing", "Shooting Star", "Evening Star", "Three Black Crows", "Dark Cloud Cover",
    "Bearish Marubozu", "Tweezer Top", "Inside Bar", "Doji")
SIGNAL_SCANNER_PATTERN_LOOKBACK = 1        # the pattern must end on one of the last N completed candles
SIGNAL_SCANNER_PATTERN_TREND = True        # reversal patterns need the opposite move before them
SIGNAL_SCANNER_PATTERN_TOLERANCES = {
    "doji_body": 0.10,        # Doji: body at most 10 % of the candle's range
    "small_body": 0.30,       # a "small" body (star): at most 30 % of its range ...
    "star_body": 0.50,        # ... and at most half the body of the candle before it
    "long_body": 1.00,        # a "long" body: at least 1.0 x the average body of the previous avg_bars candles ...
    "long_body_range": 0.60,  # ... and at least 60 % of its own range
    "shadow_ratio": 2.0,      # Hammer / Shooting Star: the long shadow at least 2 x the body
    "opposite_shadow": 0.15,  # ... and the other shadow at most 15 % of the range
    "marubozu_shadow": 0.05,  # Marubozu: each shadow at most 5 % of the range
    "soldier_body": 0.50,     # Three soldiers / crows: each body at least 50 % of its range ...
    "soldier_shadow": 0.30,   # ... and the closing-side shadow at most 30 % of the range
    "tweezer_pct": 0.10,      # Tweezers: the two lows (highs) within 0.10 % of the price
    "trend_bars": 5,          # the move before a reversal pattern: close vs the close this many candles earlier
    "avg_bars": 10,           # candles averaged for "long body"
    "inside_confirm_bars": 2, # an inside bar's breakout counts when a close clears the mother candle within N candles
}
SIGNAL_SCANNER_RVOL_MIN = 2.5              # RVOL at least this
SIGNAL_SCANNER_RVOL_MODE = "candle"        # candle = the pattern candle vs the same candle of the last 20 sessions;
                                           # day = today's volume so far vs the same time of day
SIGNAL_SCANNER_MACD_MODE = "signal"        # signal = MACD above (below) its signal line; fresh_cross = crossed in the
                                           # last SIGNAL_SCANNER_MACD_CROSS_BARS candles; signal_and_zero = also above (below) 0
SIGNAL_SCANNER_MACD_CROSS_BARS = 3
SIGNAL_SCANNER_RSI_LEVEL = 50.0            # bullish above, bearish below
SIGNAL_SCANNER_RSI_OVERBOUGHT = 70.0       # bullish preferred 50-70, bearish preferred 30-50 (full points);
SIGNAL_SCANNER_RSI_OVERSOLD = 30.0         # beyond them the condition still passes, with partial points
SIGNAL_SCANNER_ADX_MIN = 20.0              # trend strength needed (plus +DI > -DI bullish, -DI > +DI bearish)
SIGNAL_SCANNER_ADX_STRONG = 25.0           # strong trend: full points (between the two: partial points)
SIGNAL_SCANNER_VWAP_REQUIRED = True        # price above (below) VWAP is mandatory
SIGNAL_SCANNER_VWAP_BUFFER_PCT = 0.0       # ... by at least this %
SIGNAL_SCANNER_EMA_MODE = "optional"       # optional = EMA 9 > 20 > 50 adds points; mandatory = also required
SIGNAL_SCANNER_EMA_REQUIRE_200 = False     # the alignment also needs EMA 50 above (below) EMA 200
SIGNAL_SCANNER_RS_PERIOD = "day"           # RS used by the rules: 60m, day (from the previous close), 5d, or all three
SIGNAL_SCANNER_RS_NIFTY_MIN = 0.0          # RS vs NIFTY 50 above this (bearish: below minus this), percentage points
SIGNAL_SCANNER_RS_SECTOR_MIN = 0.0         # RS vs the sector above this
SIGNAL_SCANNER_RS_SECTOR_REQUIRED = True   # off: RS vs sector only adds points (stocks without a sector can qualify)
SIGNAL_SCANNER_WEIGHTS = {"pattern": 15, "rvol": 15, "macd": 10, "rsi": 10, "adx": 10, "vwap": 10, "ema": 10,
                          "rs_nifty": 10, "rs_sector": 10}   # score = points earned / sum of weights x 100
SIGNAL_SCANNER_PARTIAL_CREDIT = 0.5        # share of a condition's points when it passes outside its preferred range
SIGNAL_SCANNER_STRONG_SCORE = 80           # score bands: Strong from here, Moderate from the next, Weak below
SIGNAL_SCANNER_MODERATE_SCORE = 65
SIGNAL_SCANNER_MIN_SCORE = 0               # hide signals and setups scoring below this
SIGNAL_SCANNER_REFRESH_SECONDS = 5         # price, VWAP and RS (they move between candle closes) re-checked this often
SIGNAL_SCANNER_FETCH_HISTORY = False       # True: fill missing candle history from Dhan once per stock, on the
                                           # background share of the request budget (as the nightly backfill)

# --- Bar RVOL spike alerts (method from the reference intraday_scanner project) ---
# Bar RVOL = volume of the latest *completed* candle / mean volume of the 20 completed
# candles before it. Computed on its own 1-minute candles (one extra API call per stock
# per refresh). Only NSE cash-market (EQ series) stocks are ever screened.
RVOL_SPIKE_ENABLED = True
RVOL_SPIKE_INTERVAL_MIN = 1     # candle size for Bar RVOL (the reference uses 1-minute)
RVOL_SPIKE_LOOKBACK_BARS = 20
RVOL_ALERT_THRESHOLD = 2.5      # alert when Bar RVOL is greater than this
# Volume-confirmed breakout (screener/pricevol.py): is volume backing the price move over the last
# PV_BARS completed 1-min candles? price up + volume up = stronger breakout confirmation; price up + volume
# down = caution; price down + volume up = stronger selling; price down + volume down = weak selling.
PV_BARS = 3                     # candles in the window (a breakout alert also counts the forming minute)
PV_PRICE_MIN_PCT = 0.2          # price "rises" / "falls" when it moved at least this much over them
PV_VOLUME_UP = 1.5              # volume "rises" at or above this x the average of the 20 candles before
PV_VOLUME_DOWN = 0.8            # volume "falls" at or below this
# First bar that may alert. "auto" = 09:15 + LOOKBACK x INTERVAL (09:35 for 20 x 1-min), i.e. the
# first bar whose 20-bar average is entirely today's. Earlier bars are compared with yesterday's
# closing minutes, so any busy day "spikes" at the open. Set "09:15" to alert from the first bar.
RVOL_ALERT_FROM = "auto"
RVOL_ALERT_COOLDOWN_MIN = 10    # at most one RVOL alert per stock in this window
RVOL_ALERT_MAX_AGE_MIN = 5      # don't alert on bars that finished longer ago (e.g. app started late)
RVOL_SPIKE_HISTORY_DAYS = 5     # calendar days of 1-min candles to load (covers weekends)

RVOL_ALERT_MIN_BAR_VALUE = 25_00_000   # Rs traded in the spike bar (volume x price); filters illiquid noise

# --- Universe and live feed ---------------------------------------------------
# "watchlist": the stocks in --watchlist (watchlist.csv by default; REST if <= REST_MAX_SYMBOLS, else WebSocket).
# "nse": every NSE equity share (3,213 in Dhan's list on 24-Nov-2026) over the Dhan WebSocket feed.
UNIVERSE = "watchlist"
# Which NSE series count as stocks (instrument type ES; ETFs, bonds and test symbols never do):
#   EQ normal (2,419) | BE/BZ trade-for-trade, delivery only (180/32) | SM/ST/SZ SME platform (479/102/1)
NSE_STOCK_SERIES = ("EQ", "BE", "BZ", "SM", "ST", "SZ")
# Only these get the full indicator scan, the bullish/bearish lists and breakout pop-ups,
# because the others can't be traded intraday like normal stocks. All series get live data
# and RVOL spike alerts.
INTRADAY_SERIES = ("EQ",)
WS_URL = "wss://api-feed.dhan.co?version=2&token={token}&clientId={client_id}&authType=2"
WS_MAX_INSTRUMENTS = 5000       # Dhan limit per connection (100 per subscribe message)
LIVE_REBUILD_SECONDS = 2        # how often the live tables are recomputed from the feed
PUSH_INTERVAL_SECONDS = 1.0     # how often the dashboard WebSocket sends changes
LIVE_BAR_HISTORY = 120          # 1-min bars kept in memory per stock (Bar RVOL needs ~32)
DEEP_REFRESH_SECONDS = 300      # longest a full-scan stock goes without a refresh while the market is open
DEEP_SETTLE_SECONDS = 5         # each stock is refreshed right after every 5-min candle closes, this many seconds
                                # later (time for Dhan to publish it); candidates and 1-min volume bursts go first
API_REQUEST_DEADLINE_SECONDS = 30   # a Dhan request still unanswered by then fails (covers a hung DNS lookup)
SLEEP_GAP_SECONDS = 30          # a pause this long between live refreshes means the computer slept (or froze)
PREVENT_SLEEP = True            # macOS, live mode: keep the Mac awake while the app runs (caffeinate -i).
                                # The display can still turn off; closing the lid on battery still sleeps it.
DEEP_SCAN_MAX = 800             # filter-passing stocks in the full indicator scan, by expected turnover today
DEEP_SCAN_KEEP_MARGIN = 0.25    # a stock in the scan stays unless a newcomer's expected turnover is 25% higher
DEEP_SCAN_ALL_IF_UNDER = 100    # small universes (a watchlist) get the full scan for every stock
HISTORY_CALLS_PER_STEP = 8      # REST calls per background step (keeps the worker responsive)
HISTORY_WORKERS = 4             # Dhan requests in flight at once (each waits ~1 s for its answer); the rate
                                # limiter still caps the total at DATA_API_MAX_PER_SECOND
BREAKOUT_ALERTS_REQUIRE_FILTERS = True   # no breakout pop-ups for illiquid / quiet stocks
DASHBOARD_MAX_ROWS = 100        # rows sent per table (search finds the rest)
# Dashboard view filter: list only stocks whose change % today (vs the previous close) is inside this
# band, e.g. 0.3 and 1.0; None = no limit. Applied to the bullish / bearish / neutral / strategy tables
# before they're cut to DASHBOARD_MAX_ROWS, so every matching stock can appear. Strategies, scores and
# alerts are unaffected. Set from the dashboard's filter bar (saved like any other setting).
TABLE_CHG_PCT_MIN = None
TABLE_CHG_PCT_MAX = None

# --- Sector strength and market breadth (spec 4.3 / 4.4) -----------------------
SECTOR_INDEX_FILE = ROOT / "sector_indices.csv"   # NSE sector -> NSE sector index, or "composite"
SECTOR_COMPOSITE_MIN_TURNOVER_CR = 10.0           # composite = median of the sector's EQ stocks above this
SECTOR_COMPOSITE_MIN_MEMBERS = 3                  # fewer stocks with data -> sector return unavailable
INDEX_BARS_REFRESH_SECONDS = 60                   # 1-min candles for NIFTY 50 + sector indices (REST)
BREADTH_RVOL_THRESHOLD = 2.5                      # breadth counts stocks with Day RVOL above this
STALE_FEED_SECONDS = 30                           # no price update for this long while open -> DATA STALE
FEED_RECONNECT_STALE_SECONDS = 60                 # live feed connected but silent this long while open -> reconnect

# --- Strategies and the setup score (spec §5, §6, M7) ---------------------------
# Hard filters (turnover, ATR, series, price band) run first; only stocks that pass, and that have
# intraday indicators, are evaluated. Each strategy has its own gates and reason codes; a stock may
# qualify for several. Missing-data policy: a gate whose data is unavailable BLOCKS the strategy
# (reported as "blocked: data unavailable"), unless its code is listed in "skip_if_missing", in which
# case it is skipped and the skip is reported. Comparisons are strict (">"), as in the spec.
# Price band on the previous close (Rs; 0 = off). Yesterday's close, not the live price, so the set of
# stocks is fixed for the day: one that rallies through MAX_PRICE stays in. Stocks outside the band also
# get no volume-spike or breakout alerts and don't use full-scan slots.
MIN_PRICE = 0.0                 # e.g. 50 = skip stocks that closed below Rs 50
MAX_PRICE = 0.0                 # e.g. 1000 = only stocks that closed at or below Rs 1,000
STRATEGIES = {
    "strong_momentum": {
        "name": "Strong Momentum", "short": "MOM", "enabled": True,
        "cum_rvol_min": 2.5,        # CUM_RVOL: Day (cumulative) RVOL >
        "sector_rs_min": 0.0,       # SECTOR_RS: sector return - NIFTY 50 return >
        "vs_sector_min": 0.0,       # STOCK_VS_SECTOR: stock return - sector return >
        "rs_horizon": "day",        # "day", "60m", "30m", "15m" or "5m"
        "rsi_min": 50.0,            # RSI_ABOVE
        "adx_gate": True,           # ADX_DI: the spec's configurable confirmation
        "adx_min": 20.0,
        "skip_if_missing": [],
    },
    "early_breakout": {
        "name": "Early Breakout", "short": "BRK", "enabled": True,
        "cum_rvol_min": 2.0,        # CUM_RVOL
        "levels": ["or_high", "pdh", "consolidation"],   # LEVEL_BREAK: any of these
        "max_age_min": 30,          # the first 5-min close above the level must be this recent
        "candle_rvol_min": 2.0,     # VOLUME_EXPANSION: same-slot 5m RVOL of the break or latest candle
        "rsi_min": 50.0,            # RSI_OK: RSI > this, or RSI rising
        "skip_if_missing": [],
    },
    "sector_leaders": {
        "name": "Sector Leaders", "short": "LDR", "enabled": True,
        "sector_rs_min": 0.0, "vs_sector_min": 0.0, "rs_horizon": "day",
        "top_pct": 10.0,            # SECTOR_TOP_PCT: within the top 10% of the sector (percentile >= 90)
        "min_peers": 3,             # fewer sector peers with data -> percentile unavailable
        "cum_rvol_min": 2.5,
        "ema9_gt_ema20": True,      # EMA9_GT_EMA20 (configurable)
        "skip_if_missing": [],
    },
}
# Consolidation high for Early Breakout: the highest high of the CONSOLIDATION_BARS completed candles
# before a candle, counted only when their whole range is at most CONSOLIDATION_MAX_ATR_MULT x the
# intraday ATR (a tight base). Today's candles only.
CONSOLIDATION_BARS = 12         # 1 hour of 5-min candles
CONSOLIDATION_MAX_ATR_MULT = 3.0

# Setup score: 100 points across eight components, each a bounded (clamped) linear function, so one
# extreme value can't dominate. SCORE_BOUNDS = (value scoring 0, value scoring full points).
# A component without data is left out and the effective denominator shrinks; the score shown is
# points / denominator x 100. Below SCORE_MIN_DENOMINATOR the label is "insufficient data".
# This is a scanner / setup score, NOT a probability of profit.
SCORE_WEIGHTS = {"cum_rvol": 20, "vs_sector": 20, "sector_rs": 15, "macd": 15,
                 "vwap": 10, "adx": 10, "rsi": 5, "ema": 5}
SCORE_BOUNDS = {"cum_rvol": (1.0, 4.0), "vs_sector": (0.0, 2.0), "sector_rs": (0.0, 1.0),
                "vwap_slope": (0.0, 0.2), "adx": (15.0, 35.0), "di_spread": (0.0, 20.0)}
SCORE_RS_HORIZON = "day"
SCORE_MIN_DENOMINATOR = 70
SCORE_LABELS = ((80, "Strong candidate"), (65, "Good candidate"), (50, "Watchlist"), (0, "Low priority"))

# Candidate lifecycle: new -> active -> weakening (no longer qualifies) -> removed (after the grace
# period). A change of "qualifies / doesn't" must hold CANDIDATE_CONFIRM_SECONDS before it counts.
CANDIDATE_CONFIRM_SECONDS = 30
CANDIDATE_NEW_MINUTES = 10      # "NEW" badge for this long
CANDIDATE_GRACE_MINUTES = 10    # weakening this long -> removed
CANDIDATE_REMOVED_SHOW_MINUTES = 30   # removed candidates stay visible (greyed) this long
SAVE_SCANNER_EVALUATIONS = True # one row per stock per completed 5-min candle (scanner_evaluations)
HISTORY_RETENTION_DAYS = 60     # snapshots, evaluations and candidate events older than this are pruned

# --- Alert centre (spec §8, M8) -----------------------------------------------
# Every alert is generated on the server from a state transition, deduplicated by a unique key,
# rate-limited by a per-stock cooldown, saved in SQLite (alerts table) and can be acknowledged.
# Severity is an operational priority (CRITICAL > HIGH > MEDIUM > LOW), not a prediction.
# scope decides which stocks an indicator alert covers, so 500 stocks don't flood the centre:
#   "candidates" = current candidates of any strategy (new / active / weakening)
#   "watch"      = candidates + stocks with a setup score >= ALERT_WATCH_MIN_SCORE
#   "scored"     = every stock that passes the hard filters and has intraday indicators
# hysteresis / rearm: after firing, the value must fall back below this before it can fire again.
ALERT_WATCH_MIN_SCORE = 50
ALERT_RULES = {
    "strategy_qualified": {"enabled": True, "severity": {"strong_momentum": "HIGH", "early_breakout": "HIGH",
                                                         "sector_leaders": "MEDIUM"},
                           "downgrade_below_score": 50},     # one level lower when the setup score is below this
    "strategy_lost": {"enabled": True, "severity": "MEDIUM"},          # stopped qualifying (weakening)
    "strategy_removed": {"enabled": True, "severity": "LOW"},          # grace period over
    "strategy_requalified": {"enabled": True, "severity": "LOW"},
    "score_cross": {"enabled": True, "thresholds": {"80": "HIGH", "65": "MEDIUM"}, "hysteresis": 5,
                    "scope": "candidates", "cooldown_min": 15},
    "rvol_cross": {"enabled": True, "severity": "MEDIUM", "threshold": 2.5, "rearm_below": 2.0,
                   "scope": "scored", "cooldown_min": 30},
    "rs_positive": {"enabled": True, "severity": "MEDIUM", "hysteresis": 0.1, "horizon": "day",
                    "scope": "watch", "cooldown_min": 30},
    "sector_top": {"enabled": True, "severity": "MEDIUM", "top_pct": 10.0, "rearm_below": 80.0, "min_peers": 3,
                   "scope": "watch", "cooldown_min": 30},
    "sector_rs_positive": {"enabled": True, "severity": "MEDIUM", "hysteresis": 0.1, "horizon": "day",
                           "cooldown_min": 30},
    "macd_bullish": {"enabled": True, "severity": "MEDIUM", "scope": "watch", "cooldown_min": 15},
    "vwap_cross": {"enabled": True, "severity": "MEDIUM", "scope": "watch", "cooldown_min": 15},
    "breakout": {"enabled": True, "severity": "MEDIUM", "severity_confirmed": "HIGH",    # OR / PDH / PDL / 52W
                 "volume_confirmed_high": True},   # HIGH also when volume confirms the move (screener/pricevol.py)
    "rvol": {"enabled": True, "severity": "MEDIUM"},                                       # 1-min Bar RVOL spike
    "watch_coiling": {"enabled": True, "severity": "LOW"},       # Breakout watch: coiling under a level
    "watch_pressing": {"enabled": True, "severity": "MEDIUM"},   # Breakout watch: pressing a level
    "watchlist": {"enabled": True, "severity": "HIGH"},          # a condition set for a stock on My watchlist (screener/discovery/watch_alerts.py)
    "discovery": {"enabled": True, "severity": "MEDIUM"},        # Stock Discovery: a score reaches DISCOVERY_ALERT_SCORE
    "feed": {"enabled": True, "after_seconds": 10},   # disconnected / stale this long -> CRITICAL; recovery -> LOW
    "data_error": {"enabled": True, "severity": "MEDIUM", "cooldown_min": 10},   # repeats within 10 min are counted
    "auth": {"enabled": True, "severity": "CRITICAL"},
    "token": {"enabled": True},          # access-token renewal: renewed -> LOW; failed / expired -> CRITICAL
    "stocklist": {"enabled": True},      # daily stock-list update: changes applied -> LOW; failed / refused -> MEDIUM
    "backfill": {"enabled": True},       # nightly history backfill: done -> LOW; failed / incomplete -> MEDIUM
    "refresh": {"enabled": True, "after_seconds": 120},   # 5-min indicator refresh stuck -> CRITICAL; moving -> LOW
    "sleep": {"enabled": True, "severity": "HIGH"},       # the computer slept / froze during market hours
}
ALERT_MEMORY = 1000             # alerts kept in memory (all of today's are also in SQLite)
ALERT_SNAPSHOT_MAX = 200        # newest alerts sent to the dashboard every refresh

# --- Backtesting (spec M10, §14) -----------------------------------------------
# Signals: a strategy starts qualifying at a completed 5-min candle's close -> entry at the next candle's
# open (long only, like the strategies). Exits and position size are USER-DEFINED example parameters to
# test, not recommendations. Charges approximate Indian intraday equity costs at the time of writing:
# check your broker's current charge sheet and set your own.
BACKTEST = {
    "capital_per_trade": 100_000,      # Rs per trade; quantity = floor(capital / entry price)
    "starting_equity": 500_000,        # for drawdown as a % of equity
    "last_entry": "14:45",             # no new entries after this time
    "exit_time": "15:15",              # square off at the first candle starting at or after this time
    "stop_atr_mult": 1.5,              # stop = entry - k x intraday ATR at the signal (None = no stop)
    "stop_pct": None,                  # or a fixed % stop (used when stop_atr_mult is None)
    "target_r": None,                  # take profit at this multiple of the risk (None = no target)
    "exit_on_lost_bars": None,         # exit when the strategy hasn't qualified for this many closes (None = off)
    "max_trades_per_stock_day": 1,     # per strategy
    "in_sample_fraction": 0.7,         # first 70% of sessions in-sample, the rest out-of-sample
    "costs": {
        "slippage_bps": 3.0,           # per side, applied to the fill price
        "brokerage_per_order": 20.0,   # Rs per executed order, capped by ...
        "brokerage_pct": 0.03,         # ... this % of the order value (whichever is lower)
        "stt_sell_pct": 0.025,         # securities transaction tax, intraday, sell side
        "exchange_txn_pct": 0.00297,   # NSE transaction charge, both sides
        "sebi_per_crore": 10.0,        # SEBI fee, both sides
        "stamp_buy_pct": 0.003,        # stamp duty, buy side
        "gst_pct": 18.0,               # on brokerage + exchange + SEBI charges
    },
}
BACKTEST_DIR = DATA_DIR / "backtests"

# --- Benchmark (for relative strength). Falls back to the watchlist average. ---
BENCHMARK = {"name": "NIFTY 50", "security_id": "13", "segment": "IDX_I", "instrument": "INDEX"}

# --- Dashboard server ---------------------------------------------------------
HOST = "127.0.0.1"              # local only
PORT = 8050
OPEN_AS_APP_WINDOW = True       # at start, open the dashboard in its own window (Edge / Chrome app mode, no
                                # address bar); False = an ordinary browser tab. See launch.py for the desktop icon
