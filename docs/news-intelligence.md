# News Intelligence

Reads the news every 5 minutes, works out what happened, which NSE-listed companies it may concern, and whether their shares
react. For learning: not advice, not a forecast, and never an order.

**What it is not:** the reading is done by rules on the headline and the publisher's short summary, not by a language model. It
runs on your computer and sends nothing about you anywhere. Rules misread stories: open the article before relying on one.

## The icon and the window

📰 in the header shows the number of unread alerts (99+ above that). Click it or press <kbd>E</kbd>; – or <kbd>E</kbd> puts the
window back to the icon. World and India news used to be a dashboard tab; it is now the *All headlines* tab here.

| Tab | Shows |
|---|---|
| Alerts | events important enough for an alert, unread first |
| Possible stocks | every stock the current news may concern, once: relevance, expected impact, market reaction, exposure |
| News details | one event: what, how certain, amounts, places, each stock with the reason, every article |
| High impact, India, Global, Company, Sector | events of that kind (tick *also low priority* for the rest) |
| All headlines | every story from every source, and how each source is doing |
| Settings | the switch, the interval, when alerts count as read, where the icon sits |

Alerts are kept in the database, so the badge survives a restart. They stay unread until you press
*Mark as read* (or *Mark all as read*); *Settings → Read when → the window opens* reads them on opening instead. *Clear old* removes read and expired ones, and after `NEWS_KEEP_DAYS` (3) they go with their articles. An alert expires at the close of the next
session after the news.

## Switching it on and off

*Settings* tab → **Enable News Intelligence**, or *Settings → News* (`NEWS_ENABLED`). OFF stops collecting, analysing and
alerting; unread alerts stay, and the market feed, the scanner and everything else go on. My watchlist gets no new headlines
while it is off. No restart either way.

## Sources

Set in `NEWS_FEEDS` (`config.py`), switched in *Settings → News*. Only public feeds are read; no page is scraped and no paywall
or bot protection is worked around.

| You asked for | How it is read |
|---|---|
| Trade Brains, Economic Times, Mint, Business Standard, CNBC-TV18, Business Upturn, NDTV Profit, DD India, Bloomberg, CNBC, BBC, Al Jazeera | their own RSS |
| Ministry of Heavy Industries | its RSS (heavyindustries.gov.in) |
| Moneycontrol, Upstox, Financial Express, PIB, Reuters | Google News search for the site, every 15 min: no usable feed of their own |
| NSE | the Announcements window's filings: they confirm a company event ("exchange filing") |
| BSE, Invest India | **not read:** no feed (BSE filings of listed companies also reach NSE; Invest India's results were case studies) |

**Add a source:** copy `news_sources.example.json` to `news_sources.json` and add `{"name", "url", "group"}`. No restart.

**Interval:** `NEWS_POLL_MINUTES` (5), in the window's *Settings* tab. 0 = only at `NEWS_FETCH_TIMES`.

Sites are asked only for what changed (ETag / Last-Modified), one request at a time per site. A failing source waits twice as
long after each failure (up to 2 hours, or what the site asks for) and never delays the others. Times are stored in UTC and shown
in IST; a story without a time says so.

## From story to alert

1. **Classify** into the nine categories and the business themes of `company_relationships.json`. Round-ups, live pages, tips and
   opinion pieces are not events.
2. **Extract** companies, places, ministries, amounts, quantities; the kind of event; and its certainty:
   confirmed, reported, proposed, expected, rumour, speculation, analyst view, historical or denied. "Plans to procure 6,130 buses" is
   *proposed*, never an order received.
3. **Group:** the same event from several papers is one event with every link kept. Different companies are never merged.
4. **Map to stocks** (below), **score** and **check the market**.
5. **Alert** when the priority is at least *medium*, the top stock's relevance at least 50 and the news at most 6 hours old. One alert
   per event; it becomes unread again only when the event is confirmed or grows more important.

**Priority.** Critical: confirmed contracts or policies from ₹1,000 crore, rate decisions, tariffs and trade deals that concern listed
companies. High: from ₹250 crore, tenders and policies for a theme, orders, acquisitions. Medium: results, partnerships, capacity.
Low (listed, never alerted): appointments, launches, fund raising, outlooks, analyst views.

## Which stocks

- **Named in the news:** found by the names the press uses. The customer in an order is told apart from the winner.
- **Inferred:** companies exposed to the event's theme, with their relationship. *Direct* = manufacturer or service provider;
  *indirect* = supplier, raw materials, technology, parent, subsidiary, joint venture, beneficiary, competitor, negatively affected. The
  window always says which, and that the news doesn't name them.
- When one company won an order, its rivals are listed as competitors with an *uncertain* impact.
- Foreign news maps only through global themes (oil, metals, tariffs, US drug rules ...).

**`company_relationships.json`** holds the themes and companies; edit it and the app reads it again. It was written from general
knowledge in December 2026, **not from company filings: check an entry before relying on it.** Companies without an entry are still
recognised by name. The list of companies stays `watchlist.csv`. Revenue shares, customers and government contracts are supported
fields but mostly empty: there is no reliable free source for all 3,200 companies.

**Relevance (0–100)** = business 30, company-specific 20, event 15, financial 15, source 10, freshness 10 (`NEWS_RELEVANCE_WEIGHTS`).
85+ very high, 70+ high, 50+ moderate. An inferred company can't reach the top: it isn't named. **It says how much the news concerns
the company, not the chance that its price rises.**

## Market confirmation

Every 30 seconds, from the screener's own rows: change, VWAP, MACD, RSI, ADX / DI, EMA 9 / 20 / 50, strength vs Nifty and sector,
breakout, RVOL. *Strong* / *Moderate* = moves 0.5% or more the expected way and most readings agree; *Against* = the opposite; *Weak*,
*Not reacting* and *Not scanned* stay pending. A move from before the news never counts. The details compare the group.

## Settings, database, API

Settings: `NEWS_*` in `config.py` or *Settings → News*. Tables (schema v12): `news` (articles), `news_sources`, `news_events`,
`news_event_articles`, `news_stock_mapping`, `news_alerts`, `company_profiles`, `company_relationships`. An existing database is
upgraded at the first start and keeps its news.

`GET /api/news-intel?rev=N`, `GET /api/news-intel/status`, `POST /api/news-intel/enable | disable | restart | read | clear | config`.

## Code

    screener/news.py                      the collector (also My watchlist's headlines)
    screener/news_intelligence/
        plugin.py, api.py, config.py      lifecycle (the signal scanner's controller), routes, settings
        service.py                        the three jobs: collector, analysis, market check
        processing/                       classifier, entities, event extraction, grouping
        stock_mapping/                    company relationships, mapping, relevance
        market_confirmation.py, alerts.py, repository.py
    static/js/newsintel.js, news.js       the icon and window; the headlines tab
