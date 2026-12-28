"""SQLite storage for candles, instrument IDs and breakout alerts.

Timestamps are stored as IST wall-clock text, so they sort correctly and are
readable in any SQLite browser:
  daily candles    interval = 'D'  ts = 'YYYY-MM-DD'
  intraday candles interval = '5'  ts = 'YYYY-MM-DD HH:MM:SS'  (bar start time)

The `coverage` table records which time range has already been requested from
Dhan for each series, so holidays/weekends are not re-requested and an
interrupted backfill resumes where it stopped.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime
from pathlib import Path

import pandas as pd

SCHEMA_VERSION = 15
DAILY = "D"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS instruments (
    symbol      TEXT NOT NULL,
    segment     TEXT NOT NULL DEFAULT 'NSE_EQ',
    security_id TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (symbol, segment)
);

CREATE TABLE IF NOT EXISTS candles (
    segment     TEXT NOT NULL,
    security_id TEXT NOT NULL,
    interval    TEXT NOT NULL,          -- 'D' daily, or minutes: '1', '5', '15', '25', '60'
    ts          TEXT NOT NULL,          -- IST; bar start time for intraday
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    volume      INTEGER,
    PRIMARY KEY (segment, security_id, interval, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS coverage (
    segment      TEXT NOT NULL,
    security_id  TEXT NOT NULL,
    interval     TEXT NOT NULL,
    fetched_from TEXT NOT NULL,
    fetched_to   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (segment, security_id, interval)
);

CREATE TABLE IF NOT EXISTS candle_repairs (     -- v13: series whose candles from before 28-Dec-2026 were fetched again (cache.py)
    segment TEXT NOT NULL, security_id TEXT NOT NULL, interval TEXT NOT NULL, repaired_at TEXT,
    PRIMARY KEY (segment, security_id, interval)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS alerts (
    id              INTEGER PRIMARY KEY,
    session_day     TEXT NOT NULL,
    time            TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    level_name      TEXT NOT NULL,
    direction       TEXT NOT NULL,
    level           REAL,
    price           REAL,
    confirmed       INTEGER,
    confirmed_count INTEGER,
    confirmations   TEXT,               -- JSON {"MACD": true, ...}
    bias            TEXT,
    adx             REAL,
    rvol            REAL,
    source          TEXT,
    created_at      TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'breakout',   -- breakout, rvol, strategy_qualified, feed, ... (alerts.KINDS)
    text            TEXT,                               -- the message: why it fired, with the values
    extra           TEXT,                               -- JSON: values snapshot, reasons, bar_rvol, ...
    severity        TEXT,                               -- CRITICAL / HIGH / MEDIUM / LOW (v6)
    category        TEXT,                               -- setup / system
    strategy        TEXT,
    sector          TEXT,
    ts              TEXT,                               -- full IST timestamp
    alert_key       TEXT,                               -- unique event key (deduplication)
    count           INTEGER NOT NULL DEFAULT 1,         -- repeats folded into this alert
    acknowledged_at TEXT
);
CREATE INDEX IF NOT EXISTS alerts_by_day ON alerts (session_day);

-- Dhan Company Info cache (sector / industry per stock), refreshed by universe.py.
CREATE TABLE IF NOT EXISTS company_info (
    segment     TEXT NOT NULL,
    security_id TEXT NOT NULL,
    symbol      TEXT,
    sector      TEXT,
    industry    TEXT,
    market_cap  REAL,
    raw         TEXT,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (segment, security_id)
);

-- One row per stock per completed 5-min candle evaluation (spec M5), for review / backtesting.
CREATE TABLE IF NOT EXISTS indicator_snapshots (
    symbol      TEXT NOT NULL,
    interval    TEXT NOT NULL,
    bar_ts      TEXT NOT NULL,          -- IST start time of the completed candle
    session_day TEXT NOT NULL,
    rsi REAL, macd REAL, macd_signal REAL, macd_hist REAL, macd_state TEXT,
    adx REAL, plus_di REAL, minus_di REAL,
    ema9 REAL, ema20 REAL, ema50 REAL, ema200 REAL, vwap REAL,
    atr_intraday_pct REAL, rvol REAL, candle_rvol REAL, bb_bandwidth REAL, mfi REAL,
    saved_at    TEXT NOT NULL,
    PRIMARY KEY (symbol, interval, bar_ts)
) WITHOUT ROWID;

-- Strategy settings in force (spec M7): evaluations and candidates point at the config they used.
CREATE TABLE IF NOT EXISTS strategy_config (
    config_id   TEXT PRIMARY KEY,       -- first 12 hex chars of the SHA-1 of config_json
    config_json TEXT NOT NULL,
    first_used  TEXT NOT NULL
);

-- Latest lifecycle state per strategy and stock for a session (restored after a restart).
CREATE TABLE IF NOT EXISTS scanner_candidates (
    session_day     TEXT NOT NULL,
    strategy        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    state           TEXT NOT NULL,      -- new / active / weakening / removed
    first_qualified TEXT NOT NULL,
    state_since     TEXT NOT NULL,
    last_qualified  TEXT,
    lost_at         TEXT,
    entries         INTEGER NOT NULL DEFAULT 1,
    entry_price     REAL, entry_score REAL, peak_score REAL,
    last_reasons    TEXT,               -- JSON list of reason codes when it stopped qualifying
    config_id       TEXT,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (session_day, strategy, symbol)
) WITHOUT ROWID;

-- Audit trail of every lifecycle transition.
CREATE TABLE IF NOT EXISTS candidate_events (
    id          INTEGER PRIMARY KEY,
    session_day TEXT NOT NULL,
    ts          TEXT NOT NULL,
    strategy    TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    event       TEXT NOT NULL,          -- qualified / requalified / weakening / removed
    state       TEXT NOT NULL,
    price REAL, score REAL,
    reasons     TEXT,                   -- JSON list of failed / missing gate codes
    entries     INTEGER,
    config_id   TEXT,
    UNIQUE (session_day, ts, strategy, symbol, event)
);
CREATE INDEX IF NOT EXISTS ix_candidate_events_day ON candidate_events (session_day);

-- One row per stock per completed 5-min candle: the setup score and every strategy's outcome.
CREATE TABLE IF NOT EXISTS scanner_evaluations (
    symbol            TEXT NOT NULL,
    interval          TEXT NOT NULL,
    bar_ts            TEXT NOT NULL,
    session_day       TEXT NOT NULL,
    price             REAL,
    setup_score       REAL, score_points REAL, score_denominator REAL, score_label TEXT,
    qualified         TEXT,             -- comma-separated strategy keys that qualified
    results           TEXT,             -- JSON {strategy: [status, failed codes, missing codes]}
    parts             TEXT,             -- JSON {component: [points, max]}
    config_id         TEXT,
    saved_at          TEXT NOT NULL,
    PRIMARY KEY (symbol, interval, bar_ts)
) WITHOUT ROWID;

-- Backtests (spec M10): one row per run, one per simulated trade (simulation only, never orders).
CREATE TABLE IF NOT EXISTS backtest_runs (
    run_id       TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    label        TEXT,
    source       TEXT,
    config_id    TEXT,
    symbols      INTEGER,
    sessions     TEXT,                  -- JSON list of the test sessions
    in_sample    TEXT,                  -- JSON list
    out_of_sample TEXT,                 -- JSON list
    backtest_json TEXT,                 -- exits, sizing, costs used
    summary_json TEXT                   -- per variant / strategy / sample metrics and breakdowns
);
CREATE TABLE IF NOT EXISTS news (               -- v8: the news articles (screener/news.py)
    link         TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    summary      TEXT,
    source       TEXT,
    feed         TEXT,
    grp          TEXT,                            -- World | India | India markets
    published_at TEXT NOT NULL,                   -- IST
    fetched_at   TEXT,
    themes       TEXT,                            -- JSON list
    regions      TEXT,                            -- JSON list
    official     INTEGER NOT NULL DEFAULT 0
    -- v12 adds (see _migrate): published_utc, dated (0 = the feed gave no time: first seen then), content_hash,
    -- updated_at (the publisher changed it), dup_of (the same headline came first from this link)
);
CREATE INDEX IF NOT EXISTS news_by_time ON news (published_at);

-- v12: News Intelligence (screener/news_intelligence/). Its times are UTC ('...Z'); the dashboard shows IST.
CREATE TABLE IF NOT EXISTS news_sources (        -- how each feed is doing (the list itself: config.py + news_sources.json)
    name            TEXT PRIMARY KEY,
    base_url        TEXT,
    feed_url        TEXT,
    source_type     TEXT,                        -- rss | google_news | official
    enabled         INTEGER,
    last_checked_at TEXT,
    last_success_at TEXT,
    status          TEXT,                        -- ok | unchanged | error text
    failures        INTEGER NOT NULL DEFAULT 0,  -- in a row: the wait doubles with each
    etag            TEXT,
    last_modified   TEXT
);
CREATE TABLE IF NOT EXISTS news_events (         -- one real-world event, however many articles report it
    id            INTEGER PRIMARY KEY,
    event_title   TEXT NOT NULL,
    event_description TEXT,
    event_category TEXT,                         -- JSON list
    event_type    TEXT,
    event_date    TEXT,                          -- first published (UTC)
    event_status  TEXT,                          -- confirmed | proposed | expected | rumour | speculation | analyst | historical ...
    evidence      TEXT,                          -- official | reported | unverified
    impact        TEXT,
    scope         TEXT,                          -- company | sector | market | global
    region        TEXT,                          -- India | Global
    priority      TEXT,
    confidence    INTEGER,                       -- how sure the rules are about what happened, 0-100
    themes        TEXT,                          -- JSON list of theme ids
    entities      TEXT,                          -- JSON
    created_at    TEXT NOT NULL,
    updated_at    TEXT,
    expires_at    TEXT
);
CREATE INDEX IF NOT EXISTS news_events_by_date ON news_events (event_date);
CREATE TABLE IF NOT EXISTS news_event_articles (
    link      TEXT PRIMARY KEY,                  -- news.link: an article belongs to one event
    event_id  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS news_event_articles_by_event ON news_event_articles (event_id);
CREATE TABLE IF NOT EXISTS news_stock_mapping (
    id                INTEGER PRIMARY KEY,
    event_id          INTEGER NOT NULL,
    symbol            TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    direct            INTEGER NOT NULL,
    named             INTEGER NOT NULL,          -- 1 = the news names it; 0 = inferred from its business
    relevance_score   INTEGER,
    components        TEXT,                      -- JSON: points per part of the score
    explanation       TEXT,
    sentiment         TEXT,
    market_status     TEXT,
    market_detail     TEXT,                      -- JSON
    UNIQUE (event_id, symbol)
);
CREATE TABLE IF NOT EXISTS news_alerts (
    id            INTEGER PRIMARY KEY,
    event_id      INTEGER NOT NULL UNIQUE,       -- one alert per event, never one per article
    symbol        TEXT,                          -- its most relevant stock (all of them: news_stock_mapping)
    priority      TEXT,
    alert_message TEXT,
    market_confirmation_status TEXT,
    is_read       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT,
    read_at       TEXT,
    cleared_at    TEXT
);
CREATE INDEX IF NOT EXISTS news_alerts_unread ON news_alerts (is_read, cleared_at);
CREATE TABLE IF NOT EXISTS company_profiles (    -- what company_relationships.json says about a listed company
    symbol     TEXT PRIMARY KEY,
    profile    TEXT NOT NULL,                    -- JSON: aliases, subsidiaries, joint_ventures, parent, brands, products ...
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS company_relationships (
    symbol            TEXT NOT NULL,
    theme             TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    direct            INTEGER NOT NULL,
    strength          REAL NOT NULL,
    effect            INTEGER NOT NULL,          -- +1 gains when the theme's news is good (or its price rises), -1 loses
    note              TEXT,
    PRIMARY KEY (symbol, theme)
);

CREATE TABLE IF NOT EXISTS watch_signals (      -- v9: Breakout watch signals and what followed (screener/watch.py)
    id               INTEGER PRIMARY KEY,
    session_day      TEXT NOT NULL,
    ts               TEXT NOT NULL,             -- IST, when the signal fired
    symbol           TEXT NOT NULL,
    kind             TEXT NOT NULL,             -- coiling | pressing
    level_name       TEXT NOT NULL,             -- the zone's lowest level: OR High | PDH | 52W High | Day high
    zone             TEXT,                      -- every level in the zone, e.g. 'PDH 46.30 / OR High + Day high 46.35'
    level            REAL NOT NULL,
    price            REAL,
    dist_pct         REAL,                      -- % below the level at the signal
    tests            INTEGER,
    squeeze_ratio    REAL,                      -- recent candle size / normal
    vol_ratio        REAL,                      -- recent volume / normal
    vwap             REAL,
    detail           TEXT,                      -- JSON: test times, candle sizes, levels, sector, text
    window_min       INTEGER,                   -- minutes measured
    outcome          TEXT,                      -- NULL while measuring; broke | no_break | no_data
    broke_at         TEXT,
    minutes_to_break REAL,
    max_gain_pct     REAL,                      -- best move from the signal price within the window
    max_drop_pct     REAL,                      -- worst move
    resolved_at      TEXT
);
CREATE INDEX IF NOT EXISTS watch_by_day ON watch_signals (session_day);

CREATE TABLE IF NOT EXISTS announcements (      -- v10: NSE corporate announcements (screener/announcements.py)
    id           INTEGER PRIMARY KEY,
    link         TEXT NOT NULL UNIQUE,         -- the filing's attachment on nsearchives.nseindia.com
    symbol       TEXT NOT NULL,
    company      TEXT,
    subject      TEXT,                         -- NSE's category, e.g. 'Bagging/Receiving of orders/contracts'
    body         TEXT,                         -- the company's description
    published_at TEXT NOT NULL,                -- IST
    fetched_at   TEXT,
    session_day  TEXT NOT NULL,                -- the session it is for (filings after a session opens: the next one)
    xbrl         INTEGER NOT NULL DEFAULT 0,   -- 1 = NSE's XBRL copy of a filing
    sentiment    TEXT,                         -- bullish | bearish | watch | ignore | other, by the current rules
    score        INTEGER,
    rules        TEXT,                         -- JSON list of the rule ids it matched
    new_event    INTEGER NOT NULL DEFAULT 0,   -- 1 = news when it arrived (not a copy of a filing already there)
    seen_at      TEXT                          -- read in the Announcements window
);
CREATE INDEX IF NOT EXISTS announcements_by_day ON announcements (session_day, symbol);

CREATE TABLE IF NOT EXISTS candlestick_patterns (   -- v11: Intraday signal scanner (screener/signal_scanner/)
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol           TEXT NOT NULL,
    pattern_name     TEXT NOT NULL,
    direction        TEXT NOT NULL,                 -- bullish / bearish / neutral
    timeframe        INTEGER NOT NULL,              -- candle size, minutes
    candle_timestamp TEXT NOT NULL,                 -- the pattern's last candle (start time, IST)
    reference_price  REAL,                          -- that candle's close
    detail           TEXT,                          -- JSON, e.g. an inside bar's breakout levels
    created_at       TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS patterns_by_key ON candlestick_patterns (symbol, pattern_name, timeframe, candle_timestamp);
CREATE INDEX IF NOT EXISTS patterns_by_time ON candlestick_patterns (candle_timestamp);

CREATE TABLE IF NOT EXISTS intraday_signals (       -- v11: confirmed signals of the Intraday signal scanner
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol           TEXT NOT NULL,
    company_name     TEXT,
    direction        TEXT NOT NULL,                 -- bullish / bearish
    pattern_name     TEXT NOT NULL,
    timeframe        INTEGER NOT NULL,
    ltp              REAL,
    rvol             REAL,
    macd             REAL,
    macd_signal      REAL,
    rsi              REAL,
    adx              REAL,
    plus_di          REAL,
    minus_di         REAL,
    vwap             REAL,
    ema_alignment    TEXT,
    rs_nifty         REAL,
    rs_sector        REAL,
    rs_detail        TEXT,                          -- JSON: every RS period, the sector and its benchmark
    signal_score     INTEGER,
    signal_category  TEXT,                          -- Strong / Moderate / Weak
    candle_timestamp TEXT NOT NULL,                 -- the pattern candle (start time, IST)
    signal_timestamp TEXT NOT NULL,                 -- when it first qualified (IST)
    session_day      TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS signals_by_key ON intraday_signals (symbol, direction, timeframe, candle_timestamp);
CREATE INDEX IF NOT EXISTS signals_by_day ON intraday_signals (session_day, direction);

CREATE TABLE IF NOT EXISTS backtest_trades (
    run_id TEXT NOT NULL, variant TEXT NOT NULL, strategy TEXT NOT NULL, symbol TEXT NOT NULL, sector TEXT,
    session_day TEXT NOT NULL, sample TEXT, signal_time TEXT, entry_time TEXT NOT NULL, entry REAL, exit_time TEXT,
    exit REAL, exit_reason TEXT, qty INTEGER, stop REAL, target REAL, gross_pnl REAL, costs REAL, net_pnl REAL,
    ret_pct REAL, net_ret_pct REAL, mfe_pct REAL, mae_pct REAL, r_multiple REAL, hold_min INTEGER,
    setup_score REAL, score_label TEXT, rvol REAL, breakout TEXT,
    PRIMARY KEY (run_id, variant, strategy, symbol, session_day, entry_time)
) WITHOUT ROWID;

-- Convenience view for ad-hoc SQL: candles with the trading symbol attached.
CREATE VIEW IF NOT EXISTS v_candles AS
SELECT i.symbol, c.*
FROM candles c
LEFT JOIN instruments i ON i.security_id = c.security_id AND i.segment = c.segment;
-- v14: trade setups (screener/trade_setups/repository.py)
CREATE TABLE IF NOT EXISTS trading_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL, symbol TEXT NOT NULL, security_id TEXT, strategy TEXT NOT NULL, direction TEXT NOT NULL,
    candle TEXT NOT NULL, state TEXT NOT NULL, reason TEXT, confidence INTEGER, signal_price REAL,
    planned_entry REAL, trigger_price REAL, stop REAL, target1 REAL, target2 REAL, target3 REAL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    data TEXT NOT NULL                                  -- the whole setup (JSON), to carry on after a restart
);
CREATE UNIQUE INDEX IF NOT EXISTS trading_signals_once ON trading_signals (day, symbol, strategy, direction, candle)
    WHERE planned_entry IS NOT NULL;
CREATE INDEX IF NOT EXISTS trading_signals_day ON trading_signals (day, symbol);
CREATE TABLE IF NOT EXISTS trade_records (
    signal_id INTEGER PRIMARY KEY REFERENCES trading_signals (id),
    day TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL, direction TEXT NOT NULL,
    entry_kind TEXT, entry_time TEXT NOT NULL, entry_price REAL NOT NULL, first_stop REAL NOT NULL, stop REAL NOT NULL,
    target1 REAL, target2 REAL, target3 REAL, exits TEXT, exit_time TEXT, exit_reason TEXT,
    result_r REAL, net_pct REAL
);
CREATE TABLE IF NOT EXISTS trade_state_history (
    signal_id INTEGER NOT NULL REFERENCES trading_signals (id), seq INTEGER NOT NULL,
    from_state TEXT, to_state TEXT NOT NULL, at TEXT NOT NULL, reason TEXT, price REAL,
    PRIMARY KEY (signal_id, seq)
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS strategy_performance AS
    SELECT strategy, direction, COUNT(*) AS trades, SUM(net_pct > 0) AS wins, AVG(result_r) AS avg_r, AVG(net_pct) AS avg_net_pct,
           SUM(CASE WHEN net_pct > 0 THEN net_pct END) AS won_pct, -SUM(CASE WHEN net_pct <= 0 THEN net_pct END) AS lost_pct
    FROM trade_records WHERE net_pct IS NOT NULL GROUP BY strategy, direction;
-- v15: quarterly results (screener/financial_results/) and Stock Discovery (screener/discovery/)
CREATE TABLE IF NOT EXISTS financial_results (      -- one row per filing: a revised filing is a new row, earlier ones stay
    link TEXT PRIMARY KEY, symbol TEXT NOT NULL, company TEXT, nature TEXT NOT NULL, period_end TEXT NOT NULL, months INTEGER NOT NULL,
    audited INTEGER, published_utc TEXT NOT NULL, time_known INTEGER NOT NULL DEFAULT 1, fetched_utc TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0, note TEXT, rounding TEXT, format TEXT, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS financial_results_symbol ON financial_results (symbol, period_end);
CREATE TABLE IF NOT EXISTS financial_queue (        -- filings still to read, so an import carries on after a restart
    link TEXT PRIMARY KEY, published_utc TEXT, revision INTEGER NOT NULL DEFAULT 0, note TEXT, tries INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'waiting', error TEXT, added_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery_daily (
    symbol TEXT NOT NULL, day TEXT NOT NULL, traded INTEGER, delivered INTEGER, pct REAL, turnover_lakh REAL, trades INTEGER, PRIMARY KEY (symbol, day)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS delivery_by_day ON delivery_daily (day);
CREATE TABLE IF NOT EXISTS discovery_events (       -- the first time a stock reached a stage that day, and what the price did afterwards
    day TEXT NOT NULL, symbol TEXT NOT NULL, direction TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL, price REAL NOT NULL, score INTEGER, reasons TEXT, parts TEXT,
    last_price REAL, best_pct REAL, worst_pct REAL, PRIMARY KEY (day, symbol, direction, stage)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS discovery_history (      -- the readings at each 5-min candle: watchlist stocks and the high scores
    symbol TEXT NOT NULL, ts TEXT NOT NULL, direction TEXT, score INTEGER, stage TEXT, ltp REAL, rvol REAL, rs_nifty REAL, rs_sector REAL, adx REAL, breakout TEXT, parts TEXT, PRIMARY KEY (symbol, ts)
) WITHOUT ROWID;
"""


def fmt_ts(value, interval: str) -> str:
    ts = pd.Timestamp(value)
    return ts.strftime("%Y-%m-%d") if interval == DAILY else ts.strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(text: str) -> datetime:
    return pd.Timestamp(text).to_pydatetime()


def _now_text() -> str:
    from .clock import stamp
    return stamp()                     # IST, whatever timezone the computer uses


class MarketStore:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self._lock, self.conn:
            if self.path != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")   # lets you read the DB while the app writes
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))

    def _migrate(self) -> None:
        """v1 -> v2: alerts gained kind/text/extra (RVOL alerts). v5 -> v6: the alert-centre columns."""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(alerts)")}
        for name, ddl in (("kind", "TEXT NOT NULL DEFAULT 'breakout'"), ("text", "TEXT"), ("extra", "TEXT"),
                          ("severity", "TEXT"), ("category", "TEXT"), ("strategy", "TEXT"), ("sector", "TEXT"),
                          ("ts", "TEXT"), ("alert_key", "TEXT"), ("count", "INTEGER NOT NULL DEFAULT 1"),
                          ("acknowledged_at", "TEXT")):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE alerts ADD COLUMN {name} {ddl}")
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(news)")}
        for name, ddl in (("published_utc", "TEXT"), ("dated", "INTEGER NOT NULL DEFAULT 1"), ("content_hash", "TEXT"),
                          ("updated_at", "TEXT"), ("dup_of", "TEXT")):
            if name not in have:                           # v11 -> v12
                self.conn.execute(f"ALTER TABLE news ADD COLUMN {name} {ddl}")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS alerts_by_key ON alerts (alert_key)")
        # pre-v6 rows (breakout / Bar RVOL alerts): the same defaults the alert centre uses
        self.conn.execute("UPDATE alerts SET severity = CASE WHEN kind = 'breakout' AND confirmed = 1 THEN 'HIGH' "
                          "ELSE 'MEDIUM' END, category = 'setup' WHERE severity IS NULL")

    @property
    def label(self) -> str:
        return "in-memory (not saved)" if self.path == ":memory:" else Path(self.path).name

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ------------------------------------------------------------ instruments
    def upsert_instruments(self, mapping: dict[str, str], segment: str = "NSE_EQ") -> None:
        now = _now_text()
        with self._lock, self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO instruments (symbol, segment, security_id, updated_at) VALUES (?, ?, ?, ?)",
                [(s, segment, str(sid), now) for s, sid in mapping.items()],
            )

    def instruments(self, segment: str = "NSE_EQ") -> dict[str, str]:
        with self._lock:
            rows = self.conn.execute("SELECT symbol, security_id FROM instruments WHERE segment = ?", (segment,))
            return {r["symbol"]: r["security_id"] for r in rows}

    # ---------------------------------------------------------------- candles
    def upsert_candles(self, segment: str, security_id: str, interval: str, df: pd.DataFrame) -> int:
        if df is None or df.empty:
            return 0
        rows = [
            (segment, str(security_id), interval, fmt_ts(ts, interval),
             float(r.open), float(r.high), float(r.low), float(r.close),
             None if pd.isna(r.volume) else int(r.volume))
            for ts, r in zip(df.index, df.itertuples(index=False))
        ]
        with self._lock, self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        return len(rows)

    def load_candles(self, segment: str, security_id: str, interval: str, start, end) -> pd.DataFrame:
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, open, high, low, close, volume FROM candles "
                "WHERE segment = ? AND security_id = ? AND interval = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (segment, str(security_id), interval, fmt_ts(start, interval), fmt_ts(end, interval)),
            ).fetchall()
        df = pd.DataFrame([tuple(r) for r in rows], columns=["ts", "open", "high", "low", "close", "volume"])
        df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("ts")), name="ts")
        return df.astype(float)

    def last_ts(self, segment: str, security_id: str, interval: str) -> datetime | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT MAX(ts) FROM candles WHERE segment = ? AND security_id = ? AND interval = ?",
                (segment, str(security_id), interval),
            ).fetchone()
        return parse_ts(row[0]) if row and row[0] else None

    # --------------------------------------------------------------- coverage
    def coverage(self, segment: str, security_id: str, interval: str) -> tuple[datetime, datetime] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT fetched_from, fetched_to FROM coverage WHERE segment = ? AND security_id = ? AND interval = ?",
                (segment, str(security_id), interval),
            ).fetchone()
        return (parse_ts(row[0]), parse_ts(row[1])) if row else None

    def candles_repaired(self, segment: str, security_id: str, interval: str) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1 FROM candle_repairs WHERE segment = ? AND security_id = ? AND interval = ?",
                                     (segment, str(security_id), interval)).fetchone() is not None

    def mark_candles_repaired(self, segment: str, security_id: str, interval: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO candle_repairs VALUES (?, ?, ?, ?)", (segment, str(security_id), interval, _now_text()))

    def extend_coverage(self, segment: str, security_id: str, interval: str, start, end) -> None:
        """Union the recorded fetched range with [start, end]. Callers only ever
        extend contiguously, so the union never hides a gap."""
        cur = self.coverage(segment, security_id, interval)
        start, end = pd.Timestamp(start).to_pydatetime(), pd.Timestamp(end).to_pydatetime()
        if cur:
            start, end = min(start, cur[0]), max(end, cur[1])
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO coverage VALUES (?, ?, ?, ?, ?, ?)",
                (segment, str(security_id), interval,
                 start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"), _now_text()),
            )

    def trim_coverage(self, segment: str, security_id: str, interval: str, end) -> None:
        """Cut the recorded fetched range back to `end` (never forward), so the next request past `end`
        asks Dhan again: for a range fetched before Dhan had its last candle."""
        cur = self.coverage(segment, security_id, interval)
        end = pd.Timestamp(end).to_pydatetime()
        if not cur or cur[1] <= end:
            return
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE coverage SET fetched_to = ?, updated_at = ? WHERE segment = ? AND security_id = ? AND interval = ?",
                (max(end, cur[0]).strftime("%Y-%m-%d %H:%M:%S"), _now_text(), segment, str(security_id), interval),
            )

    # ----------------------------------------------------------------- alerts
    EXTRA_FIELDS = ("bar_rvol", "bar_time", "bar_volume", "bar_avg_volume", "bar_change_pct", "series",
                    "values", "reasons", "examples", "label", "strategy_name", "last_seen", "group",
                    "volume_state", "volume_confirmed", "volume_caution", "pv_state", "watch_id")

    def insert_alert(self, alert: dict, session_day, source: str | None = None) -> None:
        """Insert once: a repeated id or alert_key is ignored (deduplication)."""
        extra = {k: alert[k] for k in self.EXTRA_FIELDS if alert.get(k) is not None}
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO alerts (id, session_day, time, symbol, level_name, direction, level, price, "
                "confirmed, confirmed_count, confirmations, bias, adx, rvol, source, created_at, kind, text, extra, "
                "severity, category, strategy, sector, ts, alert_key, count, acknowledged_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (alert["id"], str(session_day), alert["time"], alert.get("symbol") or "", alert.get("level_name") or "",
                 alert.get("direction") or "", alert.get("level"), alert.get("price"), int(bool(alert.get("confirmed"))),
                 alert.get("confirmed_count"), json.dumps(alert.get("confirmations") or {}), alert.get("bias"),
                 alert.get("adx"), alert.get("rvol"), source, _now_text(), alert.get("kind", "breakout"),
                 alert.get("text"), json.dumps(extra, default=str) if extra else None, alert.get("severity"),
                 alert.get("category"), alert.get("strategy"), alert.get("sector"), alert.get("ts"),
                 alert.get("alert_key"), alert.get("count") or 1, alert.get("acknowledged_at")),
            )

    def update_alert(self, alert: dict) -> None:
        """Message, count and extra of an existing alert (repeats folded into it)."""
        extra = {k: alert[k] for k in self.EXTRA_FIELDS if alert.get(k) is not None}
        with self._lock, self.conn:
            self.conn.execute("UPDATE alerts SET text = ?, count = ?, extra = ? WHERE id = ?",
                              (alert.get("text"), alert.get("count") or 1,
                               json.dumps(extra, default=str) if extra else None, alert["id"]))

    def ack_alerts(self, ids: list[int], when: str) -> int:
        if not ids:
            return 0
        with self._lock, self.conn:
            q = ",".join("?" * len(ids))
            return self.conn.execute(f"UPDATE alerts SET acknowledged_at = ? WHERE acknowledged_at IS NULL AND id IN ({q})",
                                     (when, *ids)).rowcount

    def query_alerts(self, day: str | None = None, since: str | None = None, severity: list[str] | None = None,
                     category: str | None = None, strategy: str | None = None, symbol: str | None = None,
                     kind: list[str] | None = None, unacked: bool = False, limit: int = 500) -> list[dict]:
        """Alert history with the alert centre's filters (newest first)."""
        where, args = [], []
        if day:
            where.append("session_day = ?"); args.append(day)
        if since:
            where.append("session_day >= ?"); args.append(since)
        if severity:
            where.append(f"severity IN ({','.join('?' * len(severity))})"); args += list(severity)
        if kind:
            where.append(f"kind IN ({','.join('?' * len(kind))})"); args += list(kind)
        if category:
            where.append("category = ?"); args.append(category)
        if strategy:
            where.append("strategy = ?"); args.append(strategy)
        if symbol:
            where.append("symbol LIKE ?"); args.append(f"%{symbol.strip().upper()}%")
        if unacked:
            where.append("acknowledged_at IS NULL")
        sql = "SELECT * FROM alerts" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self.conn.execute(sql, (*args, int(limit))).fetchall()
        return [self._alert_row(r) for r in rows]

    def alerts_for_day(self, session_day) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM alerts WHERE session_day = ? ORDER BY id", (str(session_day),)
            ).fetchall()
        return [self._alert_row(r) for r in rows]

    def recent_alerts(self, since_day: date) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM alerts WHERE session_day >= ? ORDER BY id", (str(since_day),)
            ).fetchall()
        return [self._alert_row(r) for r in rows]

    def max_alert_id(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT MAX(id) FROM alerts").fetchone()
        return int(row[0] or 0)

    @staticmethod
    def _alert_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["confirmations"] = json.loads(d.get("confirmations") or "{}")
        d["confirmed"] = bool(d["confirmed"])
        d.update(json.loads(d.pop("extra", None) or "{}"))
        d["acknowledged"] = bool(d.get("acknowledged_at"))
        for k in ("severity", "category", "strategy", "sector", "ts", "alert_key"):
            if d.get(k) is None:
                d.pop(k, None)                # let alerts.normalise() fill defaults for pre-v6 rows
        if not d.get("text"):
            verb = "broke above" if d["direction"] == "up" else "broke below"
            d["text"] = f"{d['symbol']} {verb} {d['level_name']} {d['level']:,.2f} at {d['price']:,.2f}"
        return d

    # ----------------------------------------------------------- company info
    def upsert_company_info(self, segment: str, security_id: str, symbol: str | None, co: dict) -> None:
        def num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO company_info VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (segment, str(security_id), symbol, (co.get("SECTOR") or None), (co.get("INDUSTRY") or None),
                 num(co.get("MARKET_CAP")), json.dumps(co), _now_text()),
            )

    def company_info(self, segment: str = "NSE_EQ") -> dict[str, dict]:
        """{security_id: {"sector", "industry", "market_cap", "fetched_at", "symbol"}}"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT security_id, symbol, sector, industry, market_cap, fetched_at FROM company_info WHERE segment = ?",
                (segment,)).fetchall()
        return {r["security_id"]: dict(r) for r in rows}

    # ------------------------------------------------------ indicator snapshots
    SNAPSHOT_COLS = ("rsi", "macd", "macd_signal", "macd_hist", "macd_state", "adx", "plus_di", "minus_di",
                     "ema9", "ema20", "ema50", "ema200", "vwap", "atr_intraday_pct", "rvol", "candle_rvol",
                     "bb_bandwidth", "mfi")

    def save_indicator_snapshots(self, interval, session_day: str, batch: list[tuple]) -> int:
        """batch: [(symbol, bar_ts, {field: value})]"""
        now = _now_text()
        rows = [(sym, str(interval), pd.Timestamp(bar).strftime("%Y-%m-%d %H:%M:%S"), session_day,
                 *[vals.get(c) for c in self.SNAPSHOT_COLS], now) for sym, bar, vals in batch]
        q = ",".join("?" * (5 + len(self.SNAPSHOT_COLS)))
        with self._lock, self.conn:
            self.conn.executemany(
                f"INSERT OR REPLACE INTO indicator_snapshots (symbol, interval, bar_ts, session_day, "
                f"{', '.join(self.SNAPSHOT_COLS)}, saved_at) VALUES ({q})", rows)
        return len(rows)

    def indicator_snapshots(self, symbol: str, session_day: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM indicator_snapshots WHERE symbol = ? AND session_day = ? ORDER BY bar_ts",
                                     (symbol, session_day)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------- strategies (schema v5)
    def save_strategy_config(self, config_id: str, config_json: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO strategy_config VALUES (?, ?, ?)",
                              (config_id, config_json, _now_text()))

    def upsert_candidate(self, session_day: str, it: dict, config_id: str | None = None) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO scanner_candidates (session_day, strategy, symbol, state, first_qualified,"
                " state_since, last_qualified, lost_at, entries, entry_price, entry_score, peak_score, last_reasons,"
                " config_id, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_day, it["strategy"], it["symbol"], it["state"], it["first_qualified"], it["state_since"],
                 it.get("last_qualified"), it.get("lost_at"), it.get("entries", 1), it.get("entry_price"),
                 it.get("entry_score"), it.get("peak_score"), json.dumps(it.get("last_reasons") or []),
                 config_id, _now_text()))

    def candidates_for_day(self, session_day: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM scanner_candidates WHERE session_day = ?", (session_day,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["last_reasons"] = json.loads(d["last_reasons"] or "[]")
            out.append(d)
        return out

    def insert_candidate_event(self, session_day: str, ev: dict, config_id: str | None = None) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO candidate_events (session_day, ts, strategy, symbol, event, state, price,"
                " score, reasons, entries, config_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_day, ev["ts"], ev["strategy"], ev["symbol"], ev["event"], ev["state"], ev.get("price"),
                 ev.get("score"), json.dumps(ev.get("reasons") or []), ev.get("entries"), config_id))

    def candidate_events_for_day(self, session_day: str, limit: int = 300) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM candidate_events WHERE session_day = ? ORDER BY id DESC LIMIT ?",
                                     (session_day, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = json.loads(d["reasons"] or "[]")
            d["time"] = d["ts"][11:19]
            out.append(d)
        return out

    def save_scanner_evaluations(self, interval, session_day: str, batch: list[dict], config_id: str | None = None) -> int:
        now = _now_text()
        rows = [(b["symbol"], str(interval), pd.Timestamp(b["bar"]).strftime("%Y-%m-%d %H:%M:%S"), session_day,
                 b.get("price"), b.get("score"), b.get("points"), b.get("denominator"), b.get("label"),
                 ",".join(b.get("qualified") or []), json.dumps(b.get("results") or {}),
                 json.dumps(b.get("parts") or {}), config_id, now) for b in batch]
        with self._lock, self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO scanner_evaluations (symbol, interval, bar_ts, session_day, price, setup_score,"
                " score_points, score_denominator, score_label, qualified, results, parts, config_id, saved_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        return len(rows)

    def scanner_evaluations(self, symbol: str, session_day: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM scanner_evaluations WHERE symbol = ? AND session_day = ? ORDER BY bar_ts",
                                     (symbol, session_day)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["results"], d["parts"] = json.loads(d["results"] or "{}"), json.loads(d["parts"] or "{}")
            out.append(d)
        return out

    # --------------------------------------------------------------- backtests
    TRADE_COLS = ("variant", "strategy", "symbol", "sector", "day", "sample", "signal_time", "entry_time", "entry",
                  "exit_time", "exit", "exit_reason", "qty", "stop", "target", "gross_pnl", "costs", "net_pnl", "ret_pct",
                  "net_ret_pct", "mfe_pct", "mae_pct", "r_multiple", "hold_min", "setup_score", "score_label", "rvol",
                  "breakout")

    def save_backtest(self, rep: dict) -> None:
        summary = {"variants": [{k: v for k, v in x.items()} for x in rep["variants"]], "strategies": rep["strategies"],
                   "coverage": rep.get("coverage")}
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO backtest_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rep["run_id"], rep["created"], rep.get("label"), rep.get("source"), rep.get("config_id"),
                 rep.get("symbols"), json.dumps(rep["sessions"]), json.dumps(rep["in_sample_sessions"]),
                 json.dumps(rep["out_of_sample_sessions"]), json.dumps(rep["backtest"], default=str),
                 json.dumps(summary, default=str)))
            cols = ", ".join("session_day" if c == "day" else c for c in self.TRADE_COLS)
            q = ",".join("?" * (len(self.TRADE_COLS) + 1))
            self.conn.executemany(f"INSERT OR REPLACE INTO backtest_trades (run_id, {cols}) VALUES ({q})",
                                  [(rep["run_id"], *[t.get(c) for c in self.TRADE_COLS]) for t in rep["trades"]])

    def backtest_runs(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT run_id, created_at, label, source, symbols, sessions FROM backtest_runs "
                                     "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "sessions": len(json.loads(r["sessions"] or "[]"))} for r in rows]

    def backtest_trades(self, run_id: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM backtest_trades WHERE run_id = ? ORDER BY session_day, entry_time",
                                     (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def prune_history(self, keep_days: int, today: date | None = None) -> dict[str, int]:
        """Delete snapshots, evaluations and candidate history older than `keep_days` (spec §10 retention)."""
        cutoff = str((pd.Timestamp(today or date.today()) - pd.Timedelta(days=keep_days)).date())
        out = {}
        with self._lock, self.conn:
            for table in ("indicator_snapshots", "scanner_evaluations", "candidate_events", "scanner_candidates"):
                out[table] = self.conn.execute(f"DELETE FROM {table} WHERE session_day < ?", (cutoff,)).rowcount
        return out

    # ------------------------------------------------------------------ news
    def save_news(self, items: list[dict]) -> int:
        rows = [(i["link"], i["title"], i.get("summary"), i.get("source"), i.get("feed"), i.get("group"), i["published"],
                 i.get("fetched_at"), json.dumps(i.get("themes") or []), json.dumps(i.get("regions") or []),
                 int(bool(i.get("official"))), i.get("published_utc"), int(i.get("dated", True)), i.get("hash"),
                 i.get("updated_at"), i.get("dup_of")) for i in items]
        with self._lock, self.conn:
            cur = self.conn.executemany(
                "INSERT OR REPLACE INTO news (link, title, summary, source, feed, grp, published_at, fetched_at, themes, "
                "regions, official, published_utc, dated, content_hash, updated_at, dup_of) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        return cur.rowcount

    def load_news(self, since: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM news WHERE published_at >= ? ORDER BY published_at DESC", (since,)).fetchall()
        return [{"link": r["link"], "title": r["title"], "summary": r["summary"] or "", "source": r["source"], "feed": r["feed"],
                 "group": r["grp"], "published": r["published_at"], "fetched_at": r["fetched_at"],
                 "themes": json.loads(r["themes"] or "[]"), "regions": json.loads(r["regions"] or "[]"),
                 "official": bool(r["official"]), "published_utc": r["published_utc"], "dated": bool(r["dated"]),
                 "hash": r["content_hash"], "updated_at": r["updated_at"], "dup_of": r["dup_of"]} for r in rows]

    def save_news_sources(self, rows: list[dict]) -> None:
        cols = ("name", "base_url", "feed_url", "source_type", "enabled", "last_checked_at", "last_success_at", "status",
                "failures", "etag", "last_modified")
        with self._lock, self.conn:
            self.conn.executemany(f"INSERT OR REPLACE INTO news_sources ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                                  [tuple(r.get(c) for c in cols) for r in rows])

    def load_news_sources(self) -> dict[str, dict]:
        with self._lock:
            return {r["name"]: dict(r) for r in self.conn.execute("SELECT * FROM news_sources")}

    def prune_news(self, before: str) -> int:
        with self._lock, self.conn:
            return self.conn.execute("DELETE FROM news WHERE published_at < ?", (before,)).rowcount

    def news_last_fetched(self) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT MAX(fetched_at) FROM news").fetchone()
        return row[0] if row else None

    # ------------------------------------------------------- announcements
    def save_announcements(self, items: list[dict]) -> int:
        rows = [(i["id"], i["link"], i["symbol"], i.get("company"), i.get("subject"), i.get("text"), i["published"],
                 i.get("fetched_at"), i["session_day"], int(bool(i.get("xbrl"))), i.get("sentiment"), i.get("score"),
                 json.dumps(i.get("rules") or []), int(bool(i.get("new_event"))), i.get("seen_at")) for i in items]
        with self._lock, self.conn:
            cur = self.conn.executemany(
                "INSERT OR IGNORE INTO announcements (id, link, symbol, company, subject, body, published_at, fetched_at, "
                "session_day, xbrl, sentiment, score, rules, new_event, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows)
        return cur.rowcount

    def load_announcements(self, since_day: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM announcements WHERE session_day >= ? ORDER BY id", (since_day,)).fetchall()
        return [{"id": r["id"], "link": r["link"], "symbol": r["symbol"], "company": r["company"] or "", "subject": r["subject"] or "",
                 "text": r["body"] or "", "published": r["published_at"], "fetched_at": r["fetched_at"],
                 "session_day": r["session_day"], "xbrl": bool(r["xbrl"]), "sentiment": r["sentiment"], "score": r["score"] or 0,
                 "rules": json.loads(r["rules"] or "[]"), "new_event": bool(r["new_event"]), "seen_at": r["seen_at"]}
                for r in rows]

    def update_announcement_labels(self, items: list[dict]) -> int:
        with self._lock, self.conn:
            cur = self.conn.executemany("UPDATE announcements SET sentiment = ?, score = ?, rules = ? WHERE id = ?",
                                        [(i["sentiment"], i["score"], json.dumps(i["rules"]), i["id"]) for i in items])
        return cur.rowcount

    def mark_announcements_seen(self, ids: list[int], at: str) -> int:
        with self._lock, self.conn:
            cur = self.conn.executemany("UPDATE announcements SET seen_at = ? WHERE id = ? AND seen_at IS NULL",
                                        [(at, i) for i in ids])
        return cur.rowcount

    def prune_announcements(self, before_day: str) -> int:
        with self._lock, self.conn:
            return self.conn.execute("DELETE FROM announcements WHERE session_day < ?", (before_day,)).rowcount

    def max_announcement_id(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT MAX(id) FROM announcements").fetchone()
        return int(row[0] or 0)

    # --------------------------------------------------------- breakout watch
    WATCH_DETAIL = ("test_times", "recent_range", "base_range", "levels", "sector", "text", "time")

    def insert_watch_signal(self, s: dict) -> None:
        detail = {k: s.get(k) for k in self.WATCH_DETAIL if s.get(k) is not None}
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO watch_signals (id, session_day, ts, symbol, kind, level_name, zone, level, price, "
                "dist_pct, tests, squeeze_ratio, vol_ratio, vwap, detail, window_min, outcome, broke_at, minutes_to_break, "
                "max_gain_pct, max_drop_pct, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (s["id"], s["session_day"], s["ts"], s["symbol"], s["kind"], s["level_name"], s.get("zone"), s["level"],
                 s.get("price"), s.get("dist_pct"), s.get("tests"), s.get("squeeze_ratio"), s.get("vol_ratio"), s.get("vwap"),
                 json.dumps(detail, default=str), s.get("window_min"), s.get("outcome"), s.get("broke_at"),
                 s.get("minutes_to_break"), s.get("max_gain_pct"), s.get("max_drop_pct"), s.get("resolved_at")))

    def update_watch_outcome(self, s: dict) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE watch_signals SET outcome = ?, broke_at = ?, minutes_to_break = ?, max_gain_pct = ?, "
                "max_drop_pct = ?, resolved_at = ? WHERE id = ?",
                (s.get("outcome"), s.get("broke_at"), s.get("minutes_to_break"), s.get("max_gain_pct"),
                 s.get("max_drop_pct"), s.get("resolved_at"), s["id"]))

    def watch_signals(self, day: str | None = None, since: str | None = None, before: str | None = None,
                      limit: int = 5000) -> list[dict]:
        """Breakout watch signals, oldest first (filters: one day, from a day, before a day)."""
        where, args = [], []
        for cond, val in (("session_day = ?", day), ("session_day >= ?", since), ("session_day < ?", before)):
            if val:
                where.append(cond)
                args.append(str(val))
        sql = "SELECT * FROM watch_signals" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self.conn.execute(sql, (*args, int(limit))).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d.update(json.loads(d.pop("detail", None) or "{}"))
            if d.get("price") is not None:                 # the watcher keeps measuring from these
                d["max_price"] = d["price"] * (1 + (d.get("max_gain_pct") or 0) / 100)
                d["min_price"] = d["price"] * (1 + (d.get("max_drop_pct") or 0) / 100)
            out.append(d)
        return out

    def watch_counts(self, before: str | None = None) -> dict[str, dict]:
        """Measured and broken-out signals per kind (for the hit rate in the alert text)."""
        sql = ("SELECT kind, COUNT(*) AS measured, SUM(outcome = 'broke') AS broke FROM watch_signals "
               "WHERE outcome IN ('broke', 'no_break')" + (" AND session_day < ?" if before else "") + " GROUP BY kind")
        with self._lock:
            rows = self.conn.execute(sql, (str(before),) if before else ()).fetchall()
        return {r["kind"]: {"measured": int(r["measured"] or 0), "broke": int(r["broke"] or 0)} for r in rows}

    def max_watch_id(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT MAX(id) FROM watch_signals").fetchone()
        return int(row[0] or 0)

    # ------------------------------------------------------------------ stats
    def coverage_summary(self, symbol: str | None = None, rows: bool = False) -> list[dict]:
        """What is stored, per series, from the coverage table (instant even for a multi-GB database).
        With rows=True, also the exact candle count and first/last candle of each series: a quick index
        lookup per series, so meant for one symbol (--symbol)."""
        q = ("SELECT COALESCE(i.symbol, v.segment || ':' || v.security_id) AS symbol, v.segment, v.security_id, "
             "v.interval, v.fetched_from AS first, v.fetched_to AS last FROM coverage v "
             "LEFT JOIN instruments i ON i.security_id = v.security_id AND i.segment = v.segment")
        args: tuple = ()
        if symbol:
            q += " WHERE UPPER(COALESCE(i.symbol, v.segment || ':' || v.security_id)) = ?"
            args = (symbol.upper(),)
        with self._lock:
            out = [dict(r) for r in self.conn.execute(q + " ORDER BY symbol, v.interval", args).fetchall()]
            if rows:
                for r in out:
                    n, a, b = self.conn.execute(
                        "SELECT COUNT(*), MIN(ts), MAX(ts) FROM candles WHERE segment = ? AND security_id = ? "
                        "AND interval = ?", (r["segment"], r["security_id"], r["interval"])).fetchone()
                    r.update(rows=n, first=a or r["first"], last=b or r["last"])
        return out

    def summary(self) -> list[dict]:
        """Exact rows per series by scanning every candle: slow on a large database; see coverage_summary."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT COALESCE(i.symbol, c.segment || ':' || c.security_id) AS symbol, c.interval, "
                "COUNT(*) AS rows, MIN(c.ts) AS first, MAX(c.ts) AS last "
                "FROM candles c LEFT JOIN instruments i ON i.security_id = c.security_id AND i.segment = c.segment "
                "GROUP BY c.segment, c.security_id, c.interval ORDER BY symbol, c.interval"
            ).fetchall()
        return [dict(r) for r in rows]
