# Security review (25-Nov-2026, step 8)

Scope: the whole project as of step 8: a single-user app that runs on your own computer, reads market
data from Dhan, and shows it in your browser. It never places orders. This is a self-review of the code
and configuration, with the tests that back each control. It isn't an external audit.

## What needs protecting, and from whom

| Asset | Threat |
|---|---|
| Dhan client id and access token | leaking into logs, backups, the browser, git, or other users on the computer |
| Your trading account | any code path that could place, modify or cancel orders |
| The dashboard and its local API | other websites open in the same browser: cross-site requests, DNS rebinding, cross-site WebSocket, clickjacking, script injection |
| Saved data (candles, alerts, settings, backtests) | corruption, loss, path tricks |

## Controls and evidence

| # | Control | Where | Evidence |
|---|---|---|---|
| 1 | **No order placement.** The client only calls `/charts/historical`, `/charts/intraday`, `/data/companyinfo`, `/marketfeed/ltp`, `/v2/RenewToken` (token renewal) and the market-data WebSocket. No order, position, holding or funds endpoint exists in the code. | `screener/dhan_client.py`, `live_feed.py` | code search (`/v2/orders` etc.: no matches) |
| 2 | Credentials only in `.env` (git-ignored); loaded into `config`; never in settings, snapshots, `/health` or pages. | `config.py`, `screener/settings.py` | `test_dashboard.py::test_schema_has_no_secrets_or_paths`, `…test_pages_health_and_local_host_only` (token value absent from every payload) |
| 3 | Logs redact the token, client id, `token=` parameters, `access-token` / `Authorization` headers and JWT-shaped strings, in messages and tracebacks; the feed also redacts its URL. | `screener/logs.py`, `live_feed.py` | `test_hardening.py::test_redactor_masks_secrets_everywhere`, `…test_json_log_file_has_ids_and_no_secrets` |
| 4 | `manage.py check` reports whether credentials are set and the token's expiry without printing them; warns when `.env` is readable by others. `scripts/setup.sh` creates `.env` with mode 600. | `manage.py` | `test_hardening.py::test_check_never_prints_the_token` |
| 5 | Backups leave out `.env` unless `--include-env`; then it's copied with mode 600. | `manage.py` | `test_hardening.py::test_backup_is_consistent_and_leaves_out_env` |
| 6 | Server listens on `127.0.0.1` only. | `config.HOST` | — |
| 7 | **DNS rebinding:** requests must carry a local `Host` (TrustedHostMiddleware). | `app.py` | `test_dashboard.py::test_pages_health_and_local_host_only` (400 for `evil.example`) |
| 8 | **Cross-site requests:** every state-changing call (`POST /api/alerts/ack`, `POST /api/settings`) requires `Content-Type: application/json`, which a foreign page can't send without a CORS preflight; the server sends no CORS headers. | `app.py` | `test_alerts.py::test_alert_api`, `test_dashboard.py::test_settings_api_applies_live_and_saves` (415 for a form post) |
| 9 | **Cross-site WebSocket:** `/ws` refuses connections whose `Origin` isn't this server. Browser → server messages are ignored; 1 MB frame limit. | `app.py` | `test_dashboard.py::test_websocket_full_then_delta` |
| 10 | **Script injection:** server values go through `esc()` before `innerHTML`; a Content-Security-Policy allows scripts only from this server (no inline scripts or handlers, no CDNs, no `eval`), so an injected `<script>` or `onerror=` wouldn't run. | `static/js/*.js`, `app.py` | `test_hardening.py::test_request_ids_and_security_headers`, `…test_pages_have_no_inline_scripts` |
| 11 | **Clickjacking:** `frame-ancestors 'none'` and `X-Frame-Options: DENY`; also `nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy`. | `app.py` | as above |
| 12 | **Path traversal:** backtest reports are looked up by a generated id matching `^\d{8}-\d{6}-[0-9a-f]{6}$`; static files through Starlette's `StaticFiles`. | `app.py` | `test_backtest.py::test_backtest_api` |
| 13 | **SQL injection:** every query uses `?` parameters; the only formatted SQL builds placeholder lists or uses table names from constants. | `screener/store.py` | code review |
| 14 | **Settings input:** only whitelisted keys, type- and range-checked, validated together, applied all-or-nothing. | `screener/settings.py` | `test_dashboard.py::test_coerce_validation`, `…test_apply_is_all_or_nothing_and_copy_on_write` |
| 15 | Dhan rate limits respected (4 data requests / s, 1 quote request / s); no bulk API calls without a command you run. | `dhan_client.py` | — |
| 16 | **Token renewal** (`screener/token_manager.py`): the new token is added to log masking before anything can log it, saved to `.env` through a temporary file with mode 600 (other lines kept), and never returned by `/api/token`, `/health`, the snapshot or alerts. The renewal address (`TOKEN_RENEW_URL`) is not an editable setting, so no page can redirect the token elsewhere; **Renew now** is a JSON-only POST. | `screener/token_manager.py`, `app.py` | `test_token.py::test_renewal_switches_everything_and_saves_env`, `…test_token_api`, `…test_env_rewrite_keeps_other_lines_and_is_private`, `test_dashboard.py::test_schema_has_no_secrets_or_paths` |
| 17 | **World news** (`screener/news.py`): the only outbound requests besides Dhan go to the 14 public RSS feeds in `NEWS_FEEDS`, with a generic User-Agent and nothing about you or your account. Feed content is untrusted: responses over 3 MB and XML that declares entities are refused, only text is kept (HTML stripped), only `http(s)` links are shown, everything is escaped in the page, and links open with `rel="noopener noreferrer"`. Each fetch has a time limit; a failing feed is just marked ✗. | `screener/news.py`, `static/js/news.js` | `test_news.py::test_untrusted_xml_is_refused`, `…test_rss_items_cleaned_tagged_and_unsafe_links_dropped`, `…test_fetch_all_dedupes_records_feed_status_and_saves` |
| 18 | **Breakout watch** (`screener/watch.py`): no new outbound requests (it reads the 1-min candles the app already has: the live feed's own bars, or the Bar RVOL candles in watchlist mode) and no order path. `GET /api/watch` is read-only; `day` must match `YYYY-MM-DD` and `limit` is clamped to 1–5000. Signal text is built on the server from numbers and symbols and escaped with `esc()` in the page. | `screener/watch.py`, `app.py`, `static/js/watch.js` | `test_watch.py::test_live_engine_end_to_end_on_the_simulated_feed` (400 for a bad day) |
| 19 | **Announcements** (`screener/announcements.py`): one more outbound request, to NSE's public RSS of corporate filings (`ANNOUNCE_URL`, not an editable setting) every 15 min inside `ANNOUNCE_WINDOWS`, with a generic User-Agent and nothing about you; no cookies, no scraping, nothing that works around NSE's bot protection (a refusal is just reported). Feed content is untrusted: over 8 MB or declaring XML entities is refused, only text is kept, only `http(s)` links are shown, everything is escaped in the page, links open with `rel="noopener noreferrer"`. The rules file is read as JSON (no code runs); `re:` phrases are compiled regular expressions. `POST /api/announcements/refresh` and `/seen` are JSON-only; `day` must match `YYYY-MM-DD`, `ids` must be a list of numbers (at most 5,000). | `screener/announcements.py`, `app.py`, `static/js/announce.js` | `test_announcements.py::test_parse_feed_nse_dates_subjects_xbrl_and_unsafe_input`, `…test_api_engine_hook_and_page`, `…test_rule_file_problems_are_reported` |
| 20 | **Daily stock-list update** (`screener/stocklist.py`, `screener/universe.py`): once a day (08:00 IST) three public NSE file downloads and Dhan's public instrument list, with an honest User-Agent and nothing about you (the stock-list downloader no longer imitates a browser); no scraping, nothing that works around NSE's protection. Dhan Company Info goes through the app's own client (same token, same rate limiter), capped at `STOCKLIST_INFO_PER_RUN` requests. A download that isn't the expected CSV is rejected; a list that would drop more than `STOCKLIST_MAX_REMOVED_PCT` is refused. `watchlist.csv` is written via a temporary file and rename, after a backup. `POST /api/stocklist/update` is JSON-only and runs one update at a time. No orders, no token change. | `screener/stocklist.py`, `screener/universe.py`, `app.py` | `test_stocklist.py::test_update_refuses_a_list_that_lost_many_stocks`, `…test_api_status_update_now_and_settings`, `…test_update_writes_only_real_changes_and_keeps_old_dates` |

## Findings and recommendations

| Severity | Finding | Recommendation |
|---|---|---|
| Medium | `.env` on this computer is mode 0644 (readable by other users of the Mac). | `chmod 600 .env` (`manage.py check` warns until it's done). |
| Medium | The virtual environment uses macOS' system **Python 3.9**, which reached end of life in October 2025 (no more security fixes) and is built with LibreSSL 2.8.3. | Recreate `.venv` with Python 3.12 or 3.13 from python.org or Homebrew: `rm -rf .venv && PYTHON=python3.12 scripts/setup.sh`. The code runs on 3.9+. |
| Low | The dashboard has no login. That's acceptable while it listens only on `127.0.0.1`. | Don't change `HOST` to `0.0.0.0` or expose the port to a network. To use it from another device, use an SSH tunnel. |
| Low | The access token sits in plain text in `.env` (inherent to Dhan's API-token model). Tokens expire after a day, but auto-renewal keeps one valid indefinitely, so a copied token stays useful to whoever holds it for as long as they renew it. | Keep `.env` out of backups you share. If you think it leaked, generate a new token on Dhan Web (that ends the old chain) and put it in `.env`. The first renewal also makes `.env` mode 600. |
| Low | Dependencies use version ranges, not hashes. | Run `pip install pip-audit && pip-audit -r requirements.txt` now and then; update within the ranges. |
| Info | `style-src` allows inline styles (the pages use `style=` attributes). Styles can't run code, so this doesn't weaken the script protections. | — |
| Info | In live mode on macOS the app starts `caffeinate -i -w <its own pid>` (fixed arguments, no shell) so the Mac doesn't idle-sleep; it ends with the app. | Turn it off with `PREVENT_SLEEP` if you don't want that. |
| Info | The live WebSocket client has only been tested against a fake server, not the real Dhan feed. | Do the manual first-live-day checks in [OPERATIONS.md](OPERATIONS.md#7-recovery-playbook). |

## Configuration backup

`manage.py backup` (or `scripts/backup.sh`) copies the database and every configuration file except `.env`;
see [OPERATIONS.md §6](OPERATIONS.md#6-backups-and-restore).
