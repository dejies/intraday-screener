"""Editable settings (spec §7.6): a schema of what the settings page may change, validation, live
application to the running config, and persistence in data/settings.json.

Only values listed in FIELDS can be changed; credentials (.env) and file paths never appear here,
so they can't reach the browser. Each field says whether it applies live (from the next refresh) or
needs a restart. Saved overrides are applied over the config.py defaults when app.py starts.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("screener.settings")

STRATEGY_KEYS = ("strong_momentum", "early_breakout", "sector_leaders")
HORIZONS = ["day", "60m", "30m", "15m", "5m"]
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
GATES = {
    "strong_momentum": ["CUM_RVOL", "SECTOR_RS", "STOCK_VS_SECTOR", "MACD_POSITIVE", "ABOVE_VWAP", "RSI_ABOVE", "ADX_DI"],
    "early_breakout": ["CUM_RVOL", "LEVEL_BREAK", "VOLUME_EXPANSION", "RSI_OK", "MACD_IMPROVING", "ADX_RISING"],
    "sector_leaders": ["SECTOR_RS", "STOCK_VS_SECTOR", "SECTOR_TOP_PCT", "CUM_RVOL", "ABOVE_VWAP", "EMA9_GT_EMA20"],
}
GROUPS = ["Universe and session", "Strategies", "Setup score", "Hard filters and votes", "Indicators and timeframes",
          "Candidates", "Alerts", "Refresh intervals", "Access token", "Dashboard", "News", "Breakout watch",
          "Announcements", "Stock list", "Dhan request limits and history backfill", "Signal scanner",
          "Stop-loss and target levels", "Trade setups", "Stock Discovery and results"]


def F(key, label, type_, group, **kw) -> dict:
    return {"key": key, "label": label, "type": type_, "group": group, **kw}


def _news_feeds() -> list[dict]:
    try:
        import config
        return list(getattr(config, "NEWS_FEEDS", []))
    except Exception:
        return []


def _fields() -> list[dict]:
    f = [
        F("UNIVERSE", "Universe preset", "choice", GROUPS[0], options=["watchlist", "nse"], restart=True,
          help="watchlist = the --watchlist file; nse = every NSE equity share over the WebSocket feed"),
        F("INTRADAY_SERIES", "Series that get the full scan", "multi", GROUPS[0],
          options=["EQ", "BE", "BZ", "SM", "ST", "SZ"], min_items=1,
          help="BE/BZ are trade-for-trade and SM/ST/SZ are SME: normally not traded intraday"),
        F("DEEP_SCAN_MAX", "Stocks in the full indicator scan (all-NSE mode)", "int", GROUPS[0], min=10, max=3000,
          help="chosen by expected turnover today (20-day average, or today's value so far scaled up, whichever is larger)"),
    ]
    names = {"strong_momentum": "Strong Momentum", "early_breakout": "Early Breakout", "sector_leaders": "Sector Leaders"}
    for k in STRATEGY_KEYS:
        n = names[k]
        p = f"STRATEGIES.{k}."
        f.append(F(p + "enabled", f"{n}: enabled", "bool", GROUPS[1]))
        if k in ("strong_momentum", "early_breakout", "sector_leaders"):
            f.append(F(p + "cum_rvol_min", f"{n}: Day RVOL above (×)", "float", GROUPS[1], min=0, max=20))
        if k in ("strong_momentum", "sector_leaders"):
            f += [F(p + "sector_rs_min", f"{n}: sector RS above", "float", GROUPS[1], min=-5, max=5),
                  F(p + "vs_sector_min", f"{n}: stock vs sector above", "float", GROUPS[1], min=-5, max=5),
                  F(p + "rs_horizon", f"{n}: RS horizon", "choice", GROUPS[1], options=HORIZONS)]
        if k == "strong_momentum":
            f += [F(p + "rsi_min", f"{n}: RSI above", "float", GROUPS[1], min=0, max=100),
                  F(p + "adx_gate", f"{n}: require ADX and +DI > −DI", "bool", GROUPS[1]),
                  F(p + "adx_min", f"{n}: ADX above", "float", GROUPS[1], min=0, max=100)]
        if k == "early_breakout":
            f += [F(p + "levels", f"{n}: levels", "multi", GROUPS[1], options=["or_high", "pdh", "consolidation"], min_items=1),
                  F(p + "max_age_min", f"{n}: break must be at most (min) old", "int", GROUPS[1], min=5, max=375),
                  F(p + "candle_rvol_min", f"{n}: 5m RVOL above (×)", "float", GROUPS[1], min=0, max=20),
                  F(p + "rsi_min", f"{n}: RSI above (or rising)", "float", GROUPS[1], min=0, max=100)]
        if k == "sector_leaders":
            f += [F(p + "top_pct", f"{n}: top % of its sector", "float", GROUPS[1], min=1, max=50),
                  F(p + "min_peers", f"{n}: minimum sector peers", "int", GROUPS[1], min=2, max=100),
                  F(p + "ema9_gt_ema20", f"{n}: require EMA9 > EMA20", "bool", GROUPS[1])]
        f.append(F(p + "skip_if_missing", f"{n}: gates skipped when their data is missing", "multi", GROUPS[1],
                   options=GATES[k], help="others block the strategy when their data is missing"))
    f += [
        F("CONSOLIDATION_BARS", "Consolidation window (candles)", "int", GROUPS[1], min=4, max=60),
        F("CONSOLIDATION_MAX_ATR_MULT", "Consolidation: range at most × ATR", "float", GROUPS[1], min=0.5, max=20),
    ]
    for comp in ("cum_rvol", "vs_sector", "sector_rs", "macd", "vwap", "adx", "rsi", "ema"):
        f.append(F(f"SCORE_WEIGHTS.{comp}", f"Weight: {comp.replace('_', ' ')}", "int", GROUPS[2], min=0, max=100))
    for comp, label in (("cum_rvol", "Cumulative RVOL"), ("vs_sector", "Stock vs sector"), ("sector_rs", "Sector vs Nifty"),
                        ("vwap_slope", "VWAP slope %"), ("adx", "ADX"), ("di_spread", "+DI − −DI")):
        f += [F(f"SCORE_BOUNDS.{comp}.0", f"{label}: value scoring 0", "float", GROUPS[2], min=-100, max=1000),
              F(f"SCORE_BOUNDS.{comp}.1", f"{label}: value scoring full points", "float", GROUPS[2], min=-100, max=1000)]
    f += [
        F("SCORE_RS_HORIZON", "RS horizon used by the score", "choice", GROUPS[2], options=HORIZONS),
        F("SCORE_MIN_DENOMINATOR", "Fewer scorable points → 'insufficient data'", "int", GROUPS[2], min=0, max=100),

        F("MIN_AVG_TURNOVER_CR", "Min 20-day turnover (₹ crore, 0 = off)", "float", GROUPS[3], min=0, max=100000,
          help="average daily traded value over the last 20 sessions; 0 = no turnover filter"),
        F("MIN_ATR_PCT", "Min daily ATR %", "float", GROUPS[3], min=0, max=50),
        F("MIN_PRICE", "Min price (₹, 0 = off)", "float", GROUPS[3], min=0, max=1_000_000,
          help="on the previous close; stocks below it are filtered and get no alerts"),
        F("MAX_PRICE", "Max price (₹, 0 = off)", "float", GROUPS[3], min=0, max=1_000_000,
          help="on the previous close; stocks above it are filtered and get no alerts"),
        F("MIN_DIRECTIONAL_VOTES", "Votes needed for bullish / bearish", "int", GROUPS[3], min=1, max=7),
        F("RS_MIN_PCT", "RS vote threshold (± points)", "float", GROUPS[3], min=0, max=10),
        F("ADX_TREND_MIN", "ADX strength point", "float", GROUPS[3], min=0, max=100),
        F("RVOL_MIN", "Day RVOL strength point (×)", "float", GROUPS[3], min=0, max=20),
        F("EMA_STACK_VOTE", "5-min EMA stack is a vote", "bool", GROUPS[3]),
        F("DAILY_EMA_STACK_VOTE", "Daily EMA stack is a vote", "bool", GROUPS[3]),

        F("CANDLE_INTERVAL_MIN", "Indicator candle size (min)", "choice", GROUPS[4], options=[1, 5, 15], restart=True),
        F("MACD_CONTEXT_INTERVAL_MIN", "MACD context candle size (min)", "choice", GROUPS[4], options=[15, 30, 60]),
        F("MACD_FAST", "MACD fast", "int", GROUPS[4], min=2, max=100),
        F("MACD_SLOW", "MACD slow", "int", GROUPS[4], min=3, max=200),
        F("MACD_SIGNAL", "MACD signal", "int", GROUPS[4], min=2, max=100),
        F("RSI_PERIOD", "RSI period", "int", GROUPS[4], min=2, max=100),
        F("DMI_PERIOD", "DMI / ADX period", "int", GROUPS[4], min=2, max=100),
        F("OPENING_RANGE_MIN", "Opening range (min)", "choice", GROUPS[4], options=[5, 10, 15, 30, 60]),
        F("VWAP_CROSS_BUFFER_PCT", "VWAP reclaim / loss buffer %", "float", GROUPS[4], min=0, max=5),
        F("VWAP_CONFIRM_SECONDS", "VWAP reclaim / loss hold (s)", "int", GROUPS[4], min=0, max=1800),
        F("VWAP_SLOPE_MINUTES", "VWAP slope window (min)", "int", GROUPS[4], min=5, max=120),
        F("RVOL_LOOKBACK_SESSIONS", "RVOL baseline sessions", "int", GROUPS[4], min=5, max=22,
          help="at most 22: the screener loads 35 calendar days of 5-min candles"),
        F("RVOL_MIN_SESSIONS", "RVOL minimum valid sessions", "int", GROUPS[4], min=1, max=22),
        F("BREAKOUT_BUFFER_PCT", "Breakout buffer %", "float", GROUPS[4], min=0, max=5),

        F("CANDIDATE_CONFIRM_SECONDS", "A qualify / stop change must hold (s)", "int", GROUPS[5], min=0, max=600),
        F("CANDIDATE_NEW_MINUTES", "NEW badge (min)", "int", GROUPS[5], min=1, max=120),
        F("CANDIDATE_GRACE_MINUTES", "Grace period before removal (min)", "int", GROUPS[5], min=0, max=240),
        F("CANDIDATE_REMOVED_SHOW_MINUTES", "Show removed candidates (min)", "int", GROUPS[5], min=0, max=375),

        F("ALERT_WATCH_MIN_SCORE", "Watch scope: setup score at least", "int", GROUPS[6], min=0, max=100),
        F("MIN_CONFIRMATIONS", "Breakout confirmations needed (of 5)", "int", GROUPS[6], min=1, max=5),
        F("BREAKOUT_ALERTS_REQUIRE_FILTERS", "Breakout alerts only for filter-passing stocks", "bool", GROUPS[6]),
        F("RVOL_ALERT_THRESHOLD", "⚡ Bar RVOL alert above (×)", "float", GROUPS[6], min=1, max=50),
        F("RVOL_ALERT_COOLDOWN_MIN", "⚡ cooldown per stock (min)", "int", GROUPS[6], min=0, max=375),
        F("RVOL_ALERT_MIN_BAR_VALUE", "⚡ minimum ₹ traded in the candle", "float", GROUPS[6], min=0, max=1e10),
        F("PV_BARS", "Volume-confirmed breakout: 1-min candles looked at", "int", GROUPS[6], min=1, max=15,
          help="price up + volume up = stronger confirmation; price up + volume down = caution"),
        F("PV_PRICE_MIN_PCT", "Volume-confirmed breakout: price move that counts (%)", "float", GROUPS[6], min=0, max=10),
        F("PV_VOLUME_UP", "Volume-confirmed breakout: volume rising at (× the 20 candles before)", "float", GROUPS[6],
          min=1, max=50),
        F("PV_VOLUME_DOWN", "Volume-confirmed breakout: volume falling at (×)", "float", GROUPS[6], min=0, max=1),
        F("ALERT_RULES.breakout.volume_confirmed_high", "Breakout alerts are HIGH when volume confirms them", "bool", GROUPS[6]),
    ]
    for kind in ("strategy_qualified", "strategy_lost", "strategy_removed", "strategy_requalified", "score_cross",
                 "rvol_cross", "rs_positive", "sector_top", "sector_rs_positive", "macd_bullish", "vwap_cross",
                 "breakout", "rvol", "watch_coiling", "watch_pressing", "feed", "data_error", "auth", "token", "refresh",
                 "sleep"):
        f.append(F(f"ALERT_RULES.{kind}.enabled", f"Alert type on: {kind.replace('_', ' ')}", "bool", GROUPS[6]))
    for kind in ("strategy_lost", "strategy_removed", "strategy_requalified", "rvol_cross", "rs_positive", "sector_top",
                 "sector_rs_positive", "macd_bullish", "vwap_cross", "rvol", "watch_coiling", "watch_pressing", "data_error"):
        f.append(F(f"ALERT_RULES.{kind}.severity", f"Severity: {kind.replace('_', ' ')}", "choice", GROUPS[6], options=SEVERITIES))
    for k in STRATEGY_KEYS:
        f.append(F(f"ALERT_RULES.strategy_qualified.severity.{k}", f"Severity: {k.replace('_', ' ')} qualified",
                   "choice", GROUPS[6], options=SEVERITIES))
    for kind in ("score_cross", "rvol_cross", "rs_positive", "sector_top", "macd_bullish", "vwap_cross"):
        f.append(F(f"ALERT_RULES.{kind}.scope", f"Scope: {kind.replace('_', ' ')}", "choice", GROUPS[6],
                   options=["candidates", "watch", "scored"]))
    for kind in ("score_cross", "rvol_cross", "rs_positive", "sector_top", "sector_rs_positive", "macd_bullish",
                 "vwap_cross", "data_error"):
        f.append(F(f"ALERT_RULES.{kind}.cooldown_min", f"Cooldown: {kind.replace('_', ' ')} (min)", "int", GROUPS[6],
                   min=0, max=375))
    f += [
        F("ALERT_RULES.rvol_cross.threshold", "RVOL crossing threshold (×)", "float", GROUPS[6], min=0.5, max=20),
        F("ALERT_RULES.rvol_cross.rearm_below", "RVOL crossing re-arms below (×)", "float", GROUPS[6], min=0, max=20),
        F("ALERT_RULES.feed.after_seconds", "Feed problem lasts this long before CRITICAL (s)", "int", GROUPS[6],
          min=0, max=600),
        F("ALERT_RULES.refresh.after_seconds", "5-min refresh stuck this long before CRITICAL (s)", "int", GROUPS[6],
          min=30, max=1800),

        F("LTP_POLL_SECONDS", "Price poll, watchlist mode (s)", "int", GROUPS[7], min=1, max=300),
        F("CANDLE_POLL_SECONDS", "Candle refresh, watchlist mode (s)", "int", GROUPS[7], min=15, max=900),
        F("LIVE_REBUILD_SECONDS", "Table rebuild, live feed (s)", "float", GROUPS[7], min=0.5, max=60),
        F("PUSH_INTERVAL_SECONDS", "Dashboard push interval (s)", "float", GROUPS[7], min=0.5, max=30),
        F("STALE_FEED_SECONDS", "No price update for this long → DATA STALE (s)", "int", GROUPS[7], min=5, max=600),
        F("DEEP_SETTLE_SECONDS", "Refresh this long after each 5-min candle closes (s)", "int", GROUPS[7], min=0, max=60,
          help="time for Dhan to publish the finished candle"),
        F("API_REQUEST_DEADLINE_SECONDS", "Give up on a Dhan request after (s)", "int", GROUPS[7], min=5, max=120,
          restart=True, help="covers a hung DNS lookup, which Dhan's own timeouts don't"),
        F("PREVENT_SLEEP", "Keep the computer awake while the live app runs", "bool", GROUPS[7], restart=True,
          help="macOS caffeinate: no idle sleep; the display can still turn off; closing the lid on battery still sleeps it"),
        F("DATA_API_MAX_PER_SECOND", "Dhan data requests per second", "float", GROUPS[7], min=0.5, max=5, restart=True,
          help="Dhan allows 5 per second"),
        F("HISTORY_WORKERS", "Dhan requests in flight at once", "int", GROUPS[7], min=1, max=8, restart=True,
          help="each request waits about a second for Dhan's answer; 4 in flight reach the per-second limit"),

        F("TOKEN_AUTO_RENEW", "Renew the Dhan access token automatically", "bool", GROUPS[8],
          help="live mode only; the app switches to the new token without a restart and saves it in .env"),
        F("TOKEN_RENEW_TIMES", "Renewal times (IST, every day)", "times", GROUPS[8], max_items=6,
          help="comma-separated HH:MM, e.g. 08:00, 15:40. Pick times the app is usually running, a few hours apart"),
        F("TOKEN_RENEW_ON_EXIT", "Also renew when the app stops", "bool", GROUPS[8],
          help="so the next start finds a token with about 24 hours left"),
        F("TOKEN_RENEW_ON_START_HOURS_LEFT", "At startup, renew if less than this is left (hours)", "float", GROUPS[8],
          min=0, max=24),
        F("TOKEN_RENEW_SAFETY_MINUTES", "Renew at any time when less than this is left (min)", "int", GROUPS[8],
          min=5, max=600, help="catches a missed schedule"),
        F("TOKEN_RENEW_MIN_AGE_MINUTES", "Skip a scheduled or exit renewal if the token is younger than (min)", "int",
          GROUPS[8], min=0, max=720),
        F("TOKEN_RENEW_RETRY_MINUTES", "After a failed renewal, retry every (min)", "int", GROUPS[8], min=1, max=120),

        F("OPEN_AS_APP_WINDOW", "Open the dashboard in its own window at start (no address bar)", "bool", GROUPS[9],
          restart=True, help="Edge or Chrome app mode, with its own taskbar icon; off = an ordinary browser tab. "
                             "The desktop icon (scripts\\install_shortcuts.bat) opens it this way too"),
        F("TABLE_CHG_PCT_MIN", "Tables: change % today from (blank = no limit)", "float", GROUPS[9], min=-100, max=100,
          nullable=True, help="also in the dashboard's filter bar; affects only what the tables list"),
        F("TABLE_CHG_PCT_MAX", "Tables: change % today to (blank = no limit)", "float", GROUPS[9], min=-100, max=100,
          nullable=True),

        F("NEWS_ENABLED", "News Intelligence ON", "bool", GROUPS[10],
          help="collects, analyses and alerts; also the switch in the News window. Unread alerts stay when it is off"),
        F("NEWS_POLL_MINUTES", "Check the news every (min, 0 = only at the times below)", "float", GROUPS[10], min=0, max=720),
        F("NEWS_FETCH_TIMES", "News update times (IST), when the interval is 0", "times", GROUPS[10], max_items=24),
        F("NEWS_SOURCES", "News sources", "multi", GROUPS[10], options=[f["name"] for f in _news_feeds()],
          help="add your own feeds in news_sources.json"),
        F("NEWS_KEEP_DAYS", "Keep news for (days)", "int", GROUPS[10], min=1, max=30),
        F("NEWS_ALERT_MIN_PRIORITY", "Alert from priority", "choice", GROUPS[10], options=["critical", "high", "medium", "low"]),
        F("NEWS_ALERT_MIN_RELEVANCE", "Alert when the top stock's relevance is at least", "int", GROUPS[10], min=0, max=100,
          help="relevance = how much the news concerns the stock, not the chance that it rises"),
        F("NEWS_ALERT_MAX_AGE_HOURS", "No alert for news older than (h)", "float", GROUPS[10], min=0.5, max=72),
        F("NEWS_CRITICAL_VALUE_CR", "Critical: confirmed contracts and policies from (₹ crore)", "float", GROUPS[10], min=1, max=1e7),
        F("NEWS_HIGH_VALUE_CR", "High: from (₹ crore)", "float", GROUPS[10], min=1, max=1e7),
        F("NEWS_SHOW_MIN_RELEVANCE", "List stocks from relevance", "int", GROUPS[10], min=0, max=100),
        F("NEWS_MAX_STOCKS", "Stocks per event at most", "int", GROUPS[10], min=1, max=30),
        F("NEWS_READ_POLICY", "Alerts count as read", "choice", GROUPS[10], options=["open", "manual"],
          help="open = when you open the News window; manual = only with Mark read"),
        F("NEWS_ICON_PLACE", "News icon", "choice", GROUPS[10], options=["header", "left", "right"],
          help="in the header, or floating at the left / right edge of the screen"),
        F("NEWS_CONFIRM_SECONDS", "Check the market's reaction every (s)", "float", GROUPS[10], min=5, max=600),
        F("NEWS_CONFIRM_MIN_MOVE_PCT", "A reaction: price move of at least (%)", "float", GROUPS[10], min=0.1, max=10),
        F("NEWS_CONFIRM_MIN_RVOL", "Unusual volume from (× usual)", "float", GROUPS[10], min=1, max=20),
        *[F(f"NEWS_RELEVANCE_WEIGHTS.{k}", f"Relevance weight: {n}", "int", GROUPS[10], min=0, max=100) for k, n in (
            ("business", "direct business relevance"), ("company", "company-specific relationship"), ("event", "event significance"),
            ("financial", "financial impact potential"), ("source", "source credibility"), ("freshness", "freshness"))],

        F("WATCH_ENABLED", "Look for stocks coiling under / pressing a level", "bool", GROUPS[11],
          help="a heads-up before a possible breakout, measured: the Breakout watch tab shows how often one followed"),
        F("WATCH_MAX_DIST_PCT", "Coiling: price at most this far below the level (%)", "float", GROUPS[11], min=0.1, max=5),
        F("WATCH_TOUCH_PCT", "A test of the level: a candle's high within (%)", "float", GROUPS[11], min=0, max=1),
        F("WATCH_MIN_TESTS", "Coiling: tests of the level needed", "int", GROUPS[11], min=1, max=10),
        F("WATCH_SQUEEZE_BARS", "Coiling: recent 1-min candles looked at", "int", GROUPS[11], min=2, max=30),
        F("WATCH_SQUEEZE_RATIO", "Coiling: their size at most (× the 20 candles before)", "float", GROUPS[11],
          min=0.05, max=1),
        F("WATCH_PRESS_DIST_PCT", "Pressing: price at most this far below the level (%)", "float", GROUPS[11],
          min=0, max=2),
        F("WATCH_PRESS_BARS", "Pressing: recent 1-min candles looked at", "int", GROUPS[11], min=1, max=15),
        F("WATCH_PRESS_VOLUME", "Pressing: their volume at least (× the 20 candles before)", "float", GROUPS[11],
          min=0.5, max=20),
        F("WATCH_MIN_AVG_BAR_VALUE", "Minimum ₹ traded per 1-min candle (average)", "float", GROUPS[11], min=0, max=1e10,
          help="skips illiquid stocks, whose quiet candles look like a squeeze"),
        F("WATCH_COOLDOWN_MIN", "One signal of a kind per stock per (min)", "int", GROUPS[11], min=0, max=375),
        F("WATCH_OUTCOME_MINUTES", "A hit: the level breaks within (min)", "int", GROUPS[11], min=2, max=60,
          help="by the breakout buffer, the breakout alert's own rule; also reported within 5 min"),

        F("ANNOUNCE_ENABLED", "Check NSE corporate announcements (the floating Announcements window)", "bool", GROUPS[12],
          restart=True, help="NSE's public RSS of filings, labelled bullish / bearish by the rules in announcement_rules.json"),
        F("ANNOUNCE_INTERVAL_MIN", "Check every (min)", "int", GROUPS[12], min=5, max=60),
        F("ANNOUNCE_WINDOWS", "Check only between (IST, every day)", "windows", GROUPS[12], max_items=6,
          help="comma-separated from-to times; no checks outside them (the window's Check now always works)"),
        F("ANNOUNCE_ALERT_ON", "Alert for", "multi", GROUPS[12], options=["bullish", "bearish", "watch"],
          help="watch = important but direction unknown: results, fund raising, mergers, exchange questions"),
        F("ANNOUNCE_MIN_WEIGHT", "Alert when the rules' score is at least", "int", GROUPS[12], min=1, max=5,
          help="1 weak (dividend, director resigns) · 2 moderate (order win, rating change) · 3 strong (buyback, default); "
               "weaker ones still show in the window"),
        F("ANNOUNCE_PRICE_BAND", "Alert only for stocks inside the price band (Min / Max price)", "bool", GROUPS[12]),
        F("ANNOUNCE_KEEP_DAYS", "Keep announcements for (days)", "int", GROUPS[12], min=1, max=90),
        F("STOCKLIST_UPDATE_ENABLED", "Update the stock list (watchlist.csv) every day", "bool", GROUPS[13],
          help="downloads NSE's stock lists and Dhan's instrument list, rebuilds watchlist.csv and switches the "
               "running screener to it: new listings in, delisted stocks out, series changes picked up"),
        F("STOCKLIST_UPDATE_TIMES", "Update times (IST, every day)", "times", GROUPS[13], max_items=4,
          help="a time missed while the app was off or the computer asleep runs as soon as the app is up"),
        F("STOCKLIST_INFO_PER_RUN", "Dhan Company Info (sector) requests per update", "int", GROUPS[13], min=0, max=1000,
          help="new stocks first, then the oldest saved answers; about 4 a second; 0 = saved answers only"),
        F("STOCKLIST_INFO_MAX_AGE_DAYS", "Refresh a saved sector answer after (days)", "int", GROUPS[13], min=1, max=365),
        F("STOCKLIST_MAX_REMOVED_PCT", "Refuse an update that removes more than (% of the list)", "float", GROUPS[13],
          min=0.1, max=50, help="a list that suddenly loses many stocks is a bad download: the old list is kept"),
        F("STOCKLIST_KEEP_BACKUPS", "Previous watchlist.csv copies to keep", "int", GROUPS[13], min=1, max=90,
          help="in data/sources/backups"),

        F("REQUEST_BUDGET_FRACTION", "Use at most this share of each Dhan limit", "float", GROUPS[14], min=0.5, max=1,
          help="Dhan allows 5 a second, 1,000 a minute, 10,000 an hour and 1,00,000 a day per account; the app, "
               "history.py and universe.py count together in data/dhan_usage.sqlite and wait for room instead of "
               "being refused. 0.9 = up to 4/s, 900/min, 9,000/hour"),
        F("REQUEST_BACKGROUND_FRACTION", "Background work (backfill) only while each window is under", "float",
          GROUPS[14], min=0.1, max=1, help="the share of each limit; the screener keeps the rest. 0.7 = 3/s, 700/min, 7,000/hour"),
        F("REQUEST_BACKGROUND_DAY_MAX", "Background requests per day at most", "int", GROUPS[14], min=0, max=100000,
          help="a trading day of the screener needs about 50,000-60,000 at 600 stocks in the full scan"),
        F("REQUEST_PAUSE_MAX_SECONDS", "After refusals, pause every request for up to (s)", "int", GROUPS[14], min=5, max=600,
          help="the shared pause doubles from 2 s with each refusal, and starts small again after two quiet minutes"),
        F("BACKFILL_ENABLED", "Download the day's candles every night (history backfill)", "bool", GROUPS[14],
          help="as `python history.py backfill`, for every stock the screener follows plus NIFTY 50 and the "
               "sector indices; skipped after weekends and holidays with nothing new"),
        F("BACKFILL_START", "Start at (IST)", "time", GROUPS[14],
          help="a start missed while the app was off runs as soon as it is up, until the stop time"),
        F("BACKFILL_STOP", "Stop at (IST)", "time", GROUPS[14],
          help="a run still going stops here and continues the next night; leave an hour before 09:00, "
               "when the screener loads the day's history"),
        F("BACKFILL_WORKERS", "Series downloaded at once", "int", GROUPS[14], min=1, max=4),
        F("BACKFILL_INTRADAY_DAYS", "5-min history kept (days)", "int", GROUPS[14], min=30, max=1825,
          help="a longer history is downloaded once (a first run of 365 days is ~20,000 requests: a night)"),
        F("BACKFILL_DAILY_DAYS", "Daily history kept (days)", "int", GROUPS[14], min=365, max=3650),
        F("DAILY_PREFETCH_ENABLED", "Get the day's daily history ready before 09:00", "bool", GROUPS[14],
          help="fetches the daily candles the 09:00 load needs that the night run didn't (e.g. the PC was "
               "off overnight), so at 09:00 the history loads from the database in seconds"),
        F("DAILY_PREFETCH_START", "From (IST)", "time", GROUPS[14],
          help="on trading days, until 09:00; ~3,200 stocks take ~15-20 min when nothing is stored yet"),
    ]
    f += _signal_scanner_fields(GROUPS[15])
    f += _risk_fields(GROUPS[16])
    f += _setup_fields(GROUPS[17])
    f += _discovery_fields(GROUPS[18])
    for x in f:
        x.setdefault("restart", False)
    return f


def _signal_scanner_fields(g: str) -> list[dict]:
    """Settings → Signal scanner (screener/signal_scanner/): all apply while the app runs; a change of the universe,
    the timeframes or the history fetch restarts only the scanner."""
    from .signal_scanner.config import ALL_PATTERNS, RS_CHOICES, TIMEFRAMES, WEIGHT_KEYS, DEFAULT_TOLERANCES
    from .signal_scanner.universe import INDEX_FILES
    f = [
        F("SIGNAL_SCANNER_ENABLED", "Intraday signal scanner ON", "bool", g,
          help="also the 📡 Signals control in the dashboard header; it starts with the app when left ON"),
        F("SIGNAL_SCANNER_UNIVERSE", "Stocks of these NSE indices", "multi", g, options=list(INDEX_FILES), min_items=1,
          help="NSE Indices' official constituent files, refreshed daily; duplicates removed (the scanner restarts)"),
        F("SIGNAL_SCANNER_MAX_PRICE", "Only stocks below (₹, 0 = no limit)", "float", g, min=0, max=1_000_000),
        F("SIGNAL_SCANNER_TIMEFRAMES", "Candle sizes scanned (min)", "multi", g, options=list(TIMEFRAMES), min_items=1,
          help="60 = 09:15, 10:15 … 15:15; completed candles only (the scanner restarts)"),
        F("SIGNAL_SCANNER_PATTERNS", "Candlestick patterns", "multi", g, options=list(ALL_PATTERNS), min_items=1,
          help="Doji and Inside Bar are neutral: an inside bar counts once a close breaks the mother candle"),
        F("SIGNAL_SCANNER_PATTERN_LOOKBACK", "Pattern on one of the last (candles)", "int", g, min=1, max=5),
        F("SIGNAL_SCANNER_PATTERN_TREND", "Reversal patterns need the opposite move before them", "bool", g),
    ]
    tol_help = {"doji_body": "share of the range", "small_body": "share of the range", "star_body": "× the first body",
                "long_body": "× the average body", "long_body_range": "share of the range",
                "shadow_ratio": "× the body", "opposite_shadow": "share of the range",
                "marubozu_shadow": "share of the range", "soldier_body": "share of the range",
                "soldier_shadow": "share of the range", "tweezer_pct": "% of the price", "trend_bars": "candles",
                "avg_bars": "candles", "inside_confirm_bars": "candles"}
    for k in DEFAULT_TOLERANCES:
        is_int = k in ("trend_bars", "avg_bars", "inside_confirm_bars")
        f.append(F(f"SIGNAL_SCANNER_PATTERN_TOLERANCES.{k}", f"Pattern tolerance: {k.replace('_', ' ')} ({tol_help[k]})",
                   "int" if is_int else "float", g, min=1 if is_int else 0, max=50 if is_int else 10))
    f += [
        F("SIGNAL_SCANNER_RVOL_MIN", "RVOL at least (×)", "float", g, min=0, max=50),
        F("SIGNAL_SCANNER_RVOL_MODE", "RVOL measured on", "choice", g, options=["candle", "day"],
          help="candle = the pattern candle vs the same candle of the last 20 sessions; day = today so far vs the same time of day"),
        F("SIGNAL_SCANNER_MACD_MODE", "MACD condition", "choice", g, options=["signal", "fresh_cross", "signal_and_zero"],
          help="signal = MACD above (below) its signal line; fresh_cross = crossed recently; signal_and_zero = also above (below) 0"),
        F("SIGNAL_SCANNER_MACD_CROSS_BARS", "A fresh MACD cross: within (candles)", "int", g, min=1, max=20),
        F("SIGNAL_SCANNER_RSI_LEVEL", "RSI level (bullish above, bearish below)", "float", g, min=1, max=99),
        F("SIGNAL_SCANNER_RSI_OVERBOUGHT", "RSI overbought above (partial points)", "float", g, min=1, max=100),
        F("SIGNAL_SCANNER_RSI_OVERSOLD", "RSI oversold below (partial points)", "float", g, min=0, max=99),
        F("SIGNAL_SCANNER_ADX_MIN", "ADX at least (trend)", "float", g, min=0, max=100),
        F("SIGNAL_SCANNER_ADX_STRONG", "ADX strong trend from (full points)", "float", g, min=0, max=100),
        F("SIGNAL_SCANNER_VWAP_REQUIRED", "Price above (below) VWAP is required", "bool", g),
        F("SIGNAL_SCANNER_VWAP_BUFFER_PCT", "… by at least (%)", "float", g, min=0, max=5),
        F("SIGNAL_SCANNER_EMA_MODE", "EMA 9 > 20 > 50 alignment", "choice", g, options=["optional", "mandatory"],
          help="optional = adds points; mandatory = also required"),
        F("SIGNAL_SCANNER_EMA_REQUIRE_200", "Alignment also needs EMA 50 above (below) EMA 200", "bool", g),
        F("SIGNAL_SCANNER_RS_PERIOD", "Relative strength period", "choice", g, options=list(RS_CHOICES),
          help="all = 60m, day and 5 days must all agree"),
        F("SIGNAL_SCANNER_RS_NIFTY_MIN", "RS vs NIFTY 50 above (points)", "float", g, min=0, max=10),
        F("SIGNAL_SCANNER_RS_SECTOR_MIN", "RS vs sector above (points)", "float", g, min=0, max=10),
        F("SIGNAL_SCANNER_RS_SECTOR_REQUIRED", "RS vs sector is required", "bool", g,
          help="off: it only adds points, and a stock without a sector can qualify"),
    ]
    for k in WEIGHT_KEYS:
        f.append(F(f"SIGNAL_SCANNER_WEIGHTS.{k}", f"Score weight: {k.replace('_', ' ')}", "int", g, min=0, max=100))
    f += [
        F("SIGNAL_SCANNER_PARTIAL_CREDIT", "Points outside the preferred RSI / ADX range (share)", "float", g, min=0, max=1),
        F("SIGNAL_SCANNER_STRONG_SCORE", "Score band: Strong from", "int", g, min=0, max=100),
        F("SIGNAL_SCANNER_MODERATE_SCORE", "Score band: Moderate from", "int", g, min=0, max=100),
        F("SIGNAL_SCANNER_MIN_SCORE", "Hide signals and setups scoring below", "int", g, min=0, max=100),
        F("SIGNAL_SCANNER_REFRESH_SECONDS", "Re-check price, VWAP and RS every (s)", "float", g, min=1, max=300),
        F("SIGNAL_SCANNER_FETCH_HISTORY", "Fill missing candle history from Dhan (once per stock)", "bool", g,
          help="off = no Dhan requests at all; on = background share of the request budget, like the nightly backfill"),
    ]
    return f


def _risk_fields(g: str) -> list[dict]:
    """Settings → Stop-loss and target levels (screener/risk_management/): all apply while the app runs."""
    from .risk_management.config import RRR_CHOICES, STOP_METHODS, TARGET_METHODS
    f = [
        F("RISK_ENABLED", "Automatic stop-loss / target identification ON", "bool", g,
          help="also the switch above the stock tables; suggestions only, it never places an order"),
        F("RISK_STOP_METHOD", "Stop-loss method", "choice", g, options=["auto", *STOP_METHODS]),
        F("RISK_TARGET_METHOD", "Target method", "choice", g, options=["auto", *TARGET_METHODS]),
        F("RISK_RRR", "Risk-Reward method: target at 1 :", "choice", g, options=list(RRR_CHOICES)),
        F("RISK_MIN_RRR", "Minimum risk : reward 1 :", "float", g, min=0.5, max=10, help="below it a setup is INVALID"),
        F("RISK_TIMEFRAME", "Candle size measured (min)", "choice", g, options=[5, 15]),
        F("RISK_BUFFER_MODE", "Room beyond a level measured in", "choice", g, options=["atr", "percent"]),
        F("RISK_BUFFER_ATR", "… × ATR", "float", g, min=0, max=3),
        F("RISK_BUFFER_PCT", "… % of the price", "float", g, min=0, max=5),
        F("RISK_SWING_LEFT", "Swing: candles before it", "int", g, min=1, max=20),
        F("RISK_SWING_RIGHT", "Swing: candles after it (confirmation)", "int", g, min=1, max=20),
        F("RISK_SWING_MIN_ATR", "Swing: move on both sides at least (× ATR)", "float", g, min=0, max=10),
        F("RISK_VWAP_MAX_ATR", "VWAP stop: VWAP at most this far (× ATR)", "float", g, min=0.5, max=10),
        F("RISK_EMA_PERIODS", "EMA stop: periods", "multi", g, options=[9, 20, 50], min_items=1),
        F("RISK_ATR_PERIOD", "ATR period (candles)", "int", g, min=2, max=100),
        F("RISK_ATR_MULT", "ATR stop: × ATR", "float", g, min=0.5, max=4),
        F("RISK_BREAKOUT_BARS", "Breakout candle: closes beyond the last (candles)", "int", g, min=3, max=60),
        F("RISK_BREAKOUT_MAX_AGE", "Breakout candle or pattern at most (candles) old", "int", g, min=1, max=60),
        F("RISK_MIN_SL_ATR", "Stop at least this far (× ATR)", "float", g, min=0, max=5),
        F("RISK_MAX_SL_PCT", "Stop at most this far (% of the price)", "float", g, min=0.1, max=20),
        F("RISK_MIN_TARGET_ATR", "Target at least this far (× ATR)", "float", g, min=0, max=10),
        F("RISK_MAX_TARGET_ATR", "Target at most this far (× ATR)", "float", g, min=1, max=100),
        F("RISK_MAJOR_LEVEL", "Support / resistance is major from (0-1)", "float", g, min=0.1, max=1,
          help="a major level may not stand between the entry and the target"),
        F("RISK_MAX_STALE_CANDLES", "Candles may be late by (candles)", "int", g, min=0, max=12),
        F("RISK_LAST_ENTRY", "No new intraday trade after (IST)", "time", g, help="later, every setup is Invalid"),
        F("RISK_EXIT_TIME", "Square off intraday trades by (IST)", "time", g,
          help="targets must be reachable in the time left; brokers close intraday positions around 15:15-15:20"),
        F("RISK_NET_COSTS", "Also show the RRR after brokerage, taxes and slippage", "bool", g,
          help="the approximate costs of config.py BACKTEST; for information, the minimum applies to the plain RRR"),
        F("RISK_TRAIL_STOP", "Entered trades: let the stop follow the price", "bool", g,
          help="off = frozen; on = it may move closer, never further away"),
        F("RISK_REFRESH_SECONDS", "Re-check every (s)", "float", g, min=1, max=300),
    ]
    f += [F(f"RISK_STOP_WEIGHTS.{k}", f"Automatic, stop weight: {n}", "int", g, min=0, max=100) for k, n in STOP_METHODS.items()]
    f += [F(f"RISK_TARGET_WEIGHTS.{k}", f"Automatic, target weight: {n}", "int", g, min=0, max=100) for k, n in TARGET_METHODS.items()]
    return f


def _setup_fields(g: str) -> list[dict]:
    """Settings → Trade setups (screener/trade_setups/): all apply while the app runs."""
    from .trade_setups.config import STOP_METHODS, STRATEGIES, WEIGHTS
    f = [F("SETUPS_ENABLED", "Trade setups ON", "bool", g, help="recommendations only: no order is ever placed. The entry cut-off and square-off times are those of the stop-loss levels")]
    tf = [("enabled", "ON", "bool", {}), ("direction", "direction", "choice", {"options": ["both", "long", "short"]}),
          ("rvol_min", "5-min RVOL at least (×)", "float", {"min": 0, "max": 20}), ("adx_min", "ADX threshold", "float", {"min": 0, "max": 100}),
          ("adx_required", "ADX threshold is mandatory", "bool", {"help": "off: ADX only counts in the confidence"}),
          ("require_vwap", "price beyond VWAP is mandatory", "bool", {}), ("require_trend", "15-min trend is mandatory", "bool", {}),
          ("require_rs", "stronger (weaker) than Nifty and the sector is mandatory", "bool", {}),
          ("start", "signals from (IST)", "time", {}), ("until", "no new signal after (IST)", "time", {}),
          ("consol_bars", "consolidation (candles)", "int", {"min": 2, "max": 30}), ("consol_max_atr", "consolidation range at most (× ATR)", "float", {"min": 0.5, "max": 20}),
          ("pullback_bars", "pullback within the last (candles)", "int", {"min": 2, "max": 30}),
          ("buffer_atr", "entry trigger beyond the candle (× ATR)", "float", {"min": 0, "max": 2}),
          ("max_extension_atr", "not chased beyond the trigger by more than (× ATR)", "float", {"min": 0, "max": 5}),
          ("expiry_min", "setup expires after (min)", "int", {"min": 1, "max": 240}), ("retest", "also enter on a retest of the level", "bool", {}),
          ("entry_volume", "1-min volume at the entry at least (× the 20 before, 0 = off)", "float", {"min": 0, "max": 20}),
          ("stop_method", "stop-loss from", "choice", {"options": list(STOP_METHODS)}), ("stop_buffer_atr", "stop-loss buffer (× ATR)", "float", {"min": 0, "max": 3}),
          ("min_rr", "minimum reward to target 2 : risk", "float", {"min": 0.1, "max": 10}),
          ("t1", "target 1 (× risk)", "float", {"min": 0.1, "max": 20}), ("t2", "target 2 (× risk)", "float", {"min": 0.1, "max": 20}), ("t3", "target 3 (× risk)", "float", {"min": 0.1, "max": 20})]
    for k, n in STRATEGIES.items():
        for name, label, typ, kw in tf:
            if (k == "pullback" and name in ("consol_bars", "consol_max_atr", "retest")) or (k != "pullback" and name == "pullback_bars"):
                continue
            f.append(F(f"SETUPS_STRATEGIES.{k}.{name}", f"{n}: {label}", typ, g, **kw))
    f += [F("SETUPS_MIN_CONFIDENCE", "Follow only signals with a confidence of at least", "int", g, min=0, max=100),
          F("SETUPS_BOOK_1", "Share booked at target 1 (0-1)", "float", g, min=0.05, max=0.9), F("SETUPS_BOOK_2", "Share booked at target 2 (0-1)", "float", g, min=0.05, max=0.9),
          F("SETUPS_BREAKEVEN", "After target 1 the stop moves to the entry", "bool", g), F("SETUPS_TRAIL", "After target 1 the stop follows", "choice", g, options=["ema9", "swing", "off"]),
          F("SETUPS_ATR_STOP_MULT", "Stop method atr: × ATR", "float", g, min=0.5, max=5), F("SETUPS_MIN_STOP_ATR", "Stop at least this far (× ATR)", "float", g, min=0.1, max=5),
          F("SETUPS_MAX_STOP_PCT", "Stop at most this far (% of the price)", "float", g, min=0.1, max=20),
          F("SETUPS_MAX_PER_DAY", "Setups per stock, strategy and direction a day", "int", g, min=1, max=20),
          F("SETUPS_WATCH_MAX", "List at most this many setups still waiting for a signal", "int", g, min=0, max=500),
          F("SETUPS_KEEP_MINUTES", "Finished setups stay in the table (min)", "int", g, min=0, max=400), F("SETUPS_REFRESH_SECONDS", "Check prices every (s)", "float", g, min=0.5, max=30)]
    return f + [F(f"SETUPS_WEIGHTS.{k}", f"Confidence weight: {k.replace('_', ' ')}", "int", g, min=0, max=100) for k in WEIGHTS]


def _discovery_fields(g: str) -> list[dict]:
    """Settings → Stock Discovery and results (screener/discovery/, screener/financial_results/): all apply while the app runs."""
    from .discovery.config import CATALYST_WEIGHTS, SIGNALS, UNIVERSES
    f = [F("DISCOVERY_ENABLED", "Stock Discovery ON", "bool", g), F("DISCOVERY_UNIVERSE", "Stocks", "choice", g, options=list(UNIVERSES), help="watchlist = My watchlist only; your watchlist stocks are always included")]
    f += [F(f"DISCOVERY_SIGNALS.{k}", f"Signal on: {n}", "bool", g) for k, n in SIGNALS.items()]
    f += [F(f"DISCOVERY_WEIGHTS.{k}", f"Weight: {n}", "int", g, min=0, max=100) for k, n in SIGNALS.items()]
    f += [F(f"DISCOVERY_CATALYST_WEIGHTS.{k}", f"Catalyst score, weight: {k.replace('_', ' ')}", "int", g, min=0, max=100) for k in CATALYST_WEIGHTS]
    return f + [F("DISCOVERY_MIN_PRICE", "Price from (₹)", "float", g, min=0, max=1e6), F("DISCOVERY_MAX_PRICE", "Price to (₹, 0 = no limit)", "float", g, min=0, max=1e6),
                F("DISCOVERY_MIN_TURNOVER_CR", "Average traded value a day at least (₹ crore)", "float", g, min=0, max=1e5), F("DISCOVERY_NEAR_PCT", "Approaching a level: within (%)", "float", g, min=0.05, max=5),
                F("DISCOVERY_EARLY_RVOL", "Early: day RVOL from (×)", "float", g, min=1, max=20), F("DISCOVERY_EARLY_MAX_MOVE", "Early: moved at most (% today)", "float", g, min=0.5, max=20),
                F("DISCOVERY_MOMENTUM_RVOL", "Momentum confirmed: day RVOL from (×)", "float", g, min=1, max=20), F("DISCOVERY_FRESH_HOURS", "News is fresh for (hours)", "float", g, min=1, max=72),
                F("DISCOVERY_ALERT_SCORE", "Alert from this score (0 = none)", "int", g, min=0, max=100), F("DISCOVERY_REFRESH_SECONDS", "Re-score every (s)", "float", g, min=1, max=120),
                F("RESULTS_ENABLED", "Collect quarterly results from NSE's feed", "bool", g), F("RESULTS_POLL_MINUTES", "Check the results feed every (min)", "int", g, min=2, max=240),
                F("RESULTS_STRONG_GROWTH", "Growth that counts as strong (%)", "float", g, min=5, max=200)]


FIELDS = _fields()
BY_KEY = {f["key"]: f for f in FIELDS}
NOTES = {
    "session": "NSE cash market 09:15–15:30 IST; exchange holidays come from nse_holidays.csv.",
    "channels": "Alerts reach you in the dashboard (toasts, sound, desktop notifications). Email / Telegram aren't built. "
                "Per-browser toast, sound and mute choices are in the dashboard's Alert settings.",
    "credentials": "Dhan credentials live in .env only and are never shown here; the access-token renewal "
                   "(last group) rewrites DHAN_ACCESS_TOKEN in .env.",
}


# --------------------------------------------------------------------------- paths in the config
def _split(key: str):
    root, *rest = key.split(".")
    return root, [int(p) if p.isdigit() else p for p in rest]


def get_value(cfg, key: str):
    root, rest = _split(key)
    obj = getattr(cfg, root)
    for p in rest:
        obj = obj[p]
    return obj


def _with_value(obj, path: list, value):
    """Copy of obj with obj[path...] = value (tuples stay tuples)."""
    if not path:
        return value
    head, tail = path[0], path[1:]
    if isinstance(obj, tuple):
        items = list(obj)
        items[head] = _with_value(items[head], tail, value)
        return tuple(items)
    out = copy.copy(obj)
    out[head] = _with_value(obj[head], tail, value)
    return out


def set_value(cfg, key: str, value) -> None:
    """Copy-on-write: the engine thread always sees either the old or the new whole dict."""
    root, rest = _split(key)
    setattr(cfg, root, _with_value(getattr(cfg, root), rest, value) if rest else value)


# --------------------------------------------------------------------------- validation
def coerce(field: dict, raw):
    t = field["type"]
    if field.get("nullable") and (raw is None or (isinstance(raw, str) and raw.strip() == "")):
        return None
    if t == "bool":
        if isinstance(raw, bool):
            return raw
        if raw in ("true", "false", "1", "0", 1, 0):
            return raw in ("true", "1", 1)
        raise ValueError("must be true or false")
    if t in ("int", "float"):
        if isinstance(raw, bool):
            raise ValueError("must be a number")
        try:
            v = float(raw)
        except (TypeError, ValueError):
            raise ValueError("must be a number") from None
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("must be a finite number")
        if t == "int":
            if v != int(v):
                raise ValueError("must be a whole number")
            v = int(v)
        if "min" in field and v < field["min"]:
            raise ValueError(f"must be at least {field['min']:g}")
        if "max" in field and v > field["max"]:
            raise ValueError(f"must be at most {field['max']:g}")
        return v
    if t == "choice":
        for opt in field["options"]:
            if raw == opt or str(raw) == str(opt):
                return opt
        raise ValueError(f"must be one of {', '.join(map(str, field['options']))}")
    if t == "multi":
        if not isinstance(raw, (list, tuple)):
            raise ValueError("must be a list")
        bad = [x for x in raw if x not in field["options"]]
        if bad:
            raise ValueError(f"unknown option(s): {', '.join(map(str, bad))}")
        if len(raw) < field.get("min_items", 0):
            raise ValueError(f"choose at least {field['min_items']}")
        return [x for x in field["options"] if x in raw]          # canonical order, no duplicates
    if t == "time":
        m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", str(raw or "").strip())
        if not m or int(m[1]) > 23 or int(m[2]) > 59:
            raise ValueError(f"'{raw}' isn't a time like 21:00")
        return f"{int(m[1]):02d}:{m[2]}"
    if t == "times":
        if raw is None:
            raw = []
        items = raw if isinstance(raw, (list, tuple)) else str(raw).replace(";", ",").split(",")
        out = []
        for x in items:
            s = str(x).strip()
            if not s:
                continue
            m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", s)
            if not m or int(m[1]) > 23 or int(m[2]) > 59:
                raise ValueError(f"'{s}' isn't a time like 08:00")
            v = f"{int(m[1]):02d}:{m[2]}"
            if v not in out:
                out.append(v)
        if len(out) > field.get("max_items", 12):
            raise ValueError(f"at most {field['max_items']} times")
        return sorted(out)
    if t == "windows":
        if raw is None:
            raw = []
        items = raw if isinstance(raw, (list, tuple)) else str(raw).replace(";", ",").split(",")
        out = []
        for x in items:
            s = str(x).strip()
            if not s:
                continue
            m = re.fullmatch(r"(\d{1,2})[:.](\d{2})\s*(?:-|–|to)\s*(\d{1,2})[:.](\d{2})", s)
            if not m or int(m[1]) > 23 or int(m[2]) > 59 or int(m[3]) > 23 or int(m[4]) > 59:
                raise ValueError(f"'{s}' isn't a window like 05:00-09:15")
            a, b = f"{int(m[1]):02d}:{m[2]}", f"{int(m[3]):02d}:{m[4]}"
            if b <= a:
                raise ValueError(f"'{s}' must end after it starts")
            if f"{a}-{b}" not in out:
                out.append(f"{a}-{b}")
        if len(out) > field.get("max_items", 6):
            raise ValueError(f"at most {field['max_items']} windows")
        return sorted(out)
    raise ValueError(f"unknown type {t}")


def _as_config_type(key: str, value, current):
    """Keep the container type config.py uses (tuples for INTRADAY_SERIES, lists elsewhere)."""
    if isinstance(current, tuple) and isinstance(value, list):
        return tuple(value)
    return value


def cross_checks(cfg) -> dict[str, str]:
    errs = {}
    if cfg.MACD_FAST >= cfg.MACD_SLOW:
        errs["MACD_FAST"] = "must be smaller than MACD slow"
    if cfg.RVOL_MIN_SESSIONS > cfg.RVOL_LOOKBACK_SESSIONS:
        errs["RVOL_MIN_SESSIONS"] = "can't exceed the baseline sessions"
    for comp, (lo, hi) in cfg.SCORE_BOUNDS.items():
        if lo >= hi:
            errs[f"SCORE_BOUNDS.{comp}.1"] = "must be above the value scoring 0"
    if sum(cfg.SCORE_WEIGHTS.values()) <= 0:
        errs["SCORE_WEIGHTS.cum_rvol"] = "at least one weight must be above 0"
    lo, hi = getattr(cfg, "MIN_PRICE", 0) or 0, getattr(cfg, "MAX_PRICE", 0) or 0
    if lo and hi and lo >= hi:
        errs["MAX_PRICE"] = "must be above the min price"
    if getattr(cfg, "PV_VOLUME_DOWN", 0.8) >= getattr(cfg, "PV_VOLUME_UP", 1.5):
        errs["PV_VOLUME_DOWN"] = "must be below the 'volume rising' level"
    lo, hi = getattr(cfg, "TABLE_CHG_PCT_MIN", None), getattr(cfg, "TABLE_CHG_PCT_MAX", None)
    if lo is not None and hi is not None and lo > hi:
        errs["TABLE_CHG_PCT_MAX"] = "must be at least the 'from' value"
    if getattr(cfg, "BACKFILL_START", "21:00") == getattr(cfg, "BACKFILL_STOP", "08:00"):
        errs["BACKFILL_STOP"] = "must differ from the start time"
    if str(getattr(cfg, "DAILY_PREFETCH_START", "08:00")) >= "09:00":
        errs["DAILY_PREFETCH_START"] = "must be before 09:00, when the screener loads the day's history"
    if getattr(cfg, "REQUEST_BACKGROUND_FRACTION", 0.7) > getattr(cfg, "REQUEST_BUDGET_FRACTION", 0.9):
        errs["REQUEST_BACKGROUND_FRACTION"] = "can't be above the share for the whole app"
    if getattr(cfg, "SIGNAL_SCANNER_MODERATE_SCORE", 65) > getattr(cfg, "SIGNAL_SCANNER_STRONG_SCORE", 80):
        errs["SIGNAL_SCANNER_MODERATE_SCORE"] = "can't be above the Strong band"
    if getattr(cfg, "SIGNAL_SCANNER_ADX_MIN", 20) > getattr(cfg, "SIGNAL_SCANNER_ADX_STRONG", 25):
        errs["SIGNAL_SCANNER_ADX_STRONG"] = "must be at least the ADX minimum"
    if not (getattr(cfg, "SIGNAL_SCANNER_RSI_OVERSOLD", 30) < getattr(cfg, "SIGNAL_SCANNER_RSI_LEVEL", 50)
            < getattr(cfg, "SIGNAL_SCANNER_RSI_OVERBOUGHT", 70)):
        errs["SIGNAL_SCANNER_RSI_LEVEL"] = "must be between the oversold and the overbought levels"
    if sum((getattr(cfg, "SIGNAL_SCANNER_WEIGHTS", {}) or {}).values()) <= 0:
        errs["SIGNAL_SCANNER_WEIGHTS.pattern"] = "at least one weight must be above 0"
    for k, first in (("RISK_STOP_WEIGHTS", "swing"), ("RISK_TARGET_WEIGHTS", "support_resistance")):
        if hasattr(cfg, k) and sum((getattr(cfg, k) or {}).values()) <= 0:
            errs[f"{k}.{first}"] = "at least one weight must be above 0"
    if sum((getattr(cfg, "NEWS_RELEVANCE_WEIGHTS", None) or {"x": 1}).values()) <= 0:
        errs["NEWS_RELEVANCE_WEIGHTS.business"] = "at least one weight must be above 0"
    if getattr(cfg, "NEWS_HIGH_VALUE_CR", 250) > getattr(cfg, "NEWS_CRITICAL_VALUE_CR", 1000):
        errs["NEWS_HIGH_VALUE_CR"] = "can't be above the critical amount"
    if getattr(cfg, "RISK_MIN_TARGET_ATR", 1) >= getattr(cfg, "RISK_MAX_TARGET_ATR", 12):
        errs["RISK_MAX_TARGET_ATR"] = "must be above the minimum distance"
    if not "09:15" < getattr(cfg, "RISK_LAST_ENTRY", "14:45") < getattr(cfg, "RISK_EXIT_TIME", "15:15") <= "15:30":
        errs["RISK_EXIT_TIME"] = "the last entry must be after 09:15 and before the square-off, which is at 15:30 at the latest"
    for k, x in (getattr(cfg, "SETUPS_STRATEGIES", None) or {}).items():
        if not x["t1"] < x["t2"] < x["t3"]:
            errs[f"SETUPS_STRATEGIES.{k}.t2"] = "the targets must grow: target 1 < 2 < 3"
        elif x["min_rr"] > x["t2"]:
            errs[f"SETUPS_STRATEGIES.{k}.min_rr"] = "can't be above target 2, or nothing would ever qualify"
        if x["start"] >= x["until"]:
            errs[f"SETUPS_STRATEGIES.{k}.until"] = "must be after the start"
    if getattr(cfg, "SETUPS_BOOK_1", 0) + getattr(cfg, "SETUPS_BOOK_2", 0) > 1:
        errs["SETUPS_BOOK_2"] = "targets 1 and 2 together can book at most the whole position (1)"
    if sum((getattr(cfg, "SETUPS_WEIGHTS", None) or {"x": 1}).values()) <= 0:
        errs["SETUPS_WEIGHTS.rvol"] = "at least one weight must be above 0"
    for k in ("DISCOVERY_WEIGHTS", "DISCOVERY_CATALYST_WEIGHTS"):
        w = getattr(cfg, k, None)
        if w and sum(w.values()) <= 0:
            errs[f"{k}.{next(iter(w))}"] = "at least one weight must be above 0"
    if getattr(cfg, "DISCOVERY_MAX_PRICE", 0) and getattr(cfg, "DISCOVERY_MAX_PRICE", 0) <= getattr(cfg, "DISCOVERY_MIN_PRICE", 0):
        errs["DISCOVERY_MAX_PRICE"] = "must be above the lower price (or 0 for no limit)"
    r = cfg.ALERT_RULES.get("rvol_cross", {})
    if r.get("rearm_below", 0) >= r.get("threshold", 1):
        errs["ALERT_RULES.rvol_cross.rearm_below"] = "must be below the threshold"
    return errs


# --------------------------------------------------------------------------- the API
def capture_defaults(cfg) -> dict:
    return {f["key"]: copy.deepcopy(get_value(cfg, f["key"])) for f in FIELDS if _has(cfg, f["key"])}


def _has(cfg, key: str) -> bool:
    try:
        get_value(cfg, key)
        return True
    except (AttributeError, KeyError, IndexError, TypeError):
        return False


def _jsonable(v):
    return list(v) if isinstance(v, tuple) else v


def schema(cfg, defaults: dict) -> dict:
    fields = []
    for f in FIELDS:
        if not _has(cfg, f["key"]):
            continue
        cur, dflt = _jsonable(get_value(cfg, f["key"])), _jsonable(defaults.get(f["key"]))
        fields.append({**f, "value": cur, "default": dflt, "changed": cur != dflt})
    return {"groups": GROUPS, "fields": fields, "notes": NOTES}


def apply(cfg, changes: dict, defaults: dict, reset: list[str] | None = None) -> dict:
    """Validate every change first; apply all of them or none. Returns applied / restart / errors."""
    errors, plan = {}, {}
    for key, raw in (changes or {}).items():
        f = BY_KEY.get(key)
        if f is None or not _has(cfg, key):
            errors[key] = "not an editable setting"
            continue
        try:
            plan[key] = coerce(f, raw)
        except ValueError as exc:
            errors[key] = str(exc)
    for key in reset or []:
        if key not in BY_KEY or key not in defaults:
            errors[key] = "not an editable setting"
        else:
            plan[key] = copy.deepcopy(_jsonable(defaults[key]))
    if errors:
        return {"applied": [], "restart": [], "errors": errors}
    trial = type("Trial", (), {})()
    for k in ("MACD_FAST", "MACD_SLOW", "RVOL_MIN_SESSIONS", "RVOL_LOOKBACK_SESSIONS", "SCORE_BOUNDS",
              "SCORE_WEIGHTS", "ALERT_RULES", "MIN_PRICE", "MAX_PRICE", "TABLE_CHG_PCT_MIN", "TABLE_CHG_PCT_MAX",
              "PV_VOLUME_UP", "PV_VOLUME_DOWN", "BACKFILL_START", "BACKFILL_STOP", "REQUEST_BUDGET_FRACTION",
              "REQUEST_BACKGROUND_FRACTION", "DAILY_PREFETCH_START", "SIGNAL_SCANNER_MODERATE_SCORE",
              "SIGNAL_SCANNER_STRONG_SCORE", "SIGNAL_SCANNER_ADX_MIN", "SIGNAL_SCANNER_ADX_STRONG",
              "SIGNAL_SCANNER_RSI_OVERSOLD", "SIGNAL_SCANNER_RSI_LEVEL", "SIGNAL_SCANNER_RSI_OVERBOUGHT",
              "SIGNAL_SCANNER_WEIGHTS", "RISK_STOP_WEIGHTS", "RISK_TARGET_WEIGHTS", "RISK_MIN_TARGET_ATR",
              "RISK_MAX_TARGET_ATR", "RISK_LAST_ENTRY", "RISK_EXIT_TIME", "SETUPS_STRATEGIES", "SETUPS_BOOK_1", "SETUPS_BOOK_2", "SETUPS_WEIGHTS",
              "DISCOVERY_WEIGHTS", "DISCOVERY_CATALYST_WEIGHTS", "DISCOVERY_MIN_PRICE", "DISCOVERY_MAX_PRICE",
              "NEWS_RELEVANCE_WEIGHTS", "NEWS_CRITICAL_VALUE_CR", "NEWS_HIGH_VALUE_CR"):
        if hasattr(cfg, k):
            setattr(trial, k, copy.deepcopy(getattr(cfg, k)))
    for key, v in plan.items():
        root, _ = _split(key)
        if hasattr(trial, root):
            set_value(trial, key, v)
    errors = cross_checks(trial)
    if errors:
        return {"applied": [], "restart": [], "errors": errors}
    applied, restart = [], []
    for key, v in plan.items():
        current = get_value(cfg, key)
        if _jsonable(current) == _jsonable(v):
            continue
        set_value(cfg, key, _as_config_type(key, v, current))
        (restart if BY_KEY[key]["restart"] else applied).append(key)
    return {"applied": applied, "restart": restart, "errors": {}}


def overrides(cfg, defaults: dict) -> dict:
    """The values that differ from config.py (what gets saved)."""
    out = {}
    for key, dflt in defaults.items():
        cur = _jsonable(get_value(cfg, key))
        if cur != _jsonable(dflt):
            out[key] = cur
    return out


def save(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)                       # atomic: never a half-written file


def load(cfg, path: Path, defaults: dict) -> dict:
    """Apply saved overrides at startup; invalid or unknown entries are skipped with a warning."""
    path = Path(path)
    if not path.exists():
        return {"applied": [], "restart": [], "errors": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("Ignoring %s: %s", path, exc)
        return {"applied": [], "restart": [], "errors": {"file": str(exc)}}
    good, skipped = {}, {}
    for key, raw in (data or {}).items():
        f = BY_KEY.get(key)
        if f is None or not _has(cfg, key):
            skipped[key] = "unknown setting"
            continue
        try:
            good[key] = coerce(f, raw)
        except ValueError as exc:
            skipped[key] = str(exc)
    res = apply(cfg, good, defaults)
    if res["errors"]:                            # a bad combination: keep config.py defaults
        log.warning("Saved settings rejected (%s); using config.py defaults", res["errors"])
        return res
    for k, why in skipped.items():
        log.warning("Saved setting %s skipped: %s", k, why)
    res["errors"] = skipped
    return res
