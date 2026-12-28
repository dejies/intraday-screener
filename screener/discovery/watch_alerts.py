"""Alerts for the stocks on My watchlist, each stock with its own conditions. One alert when a condition becomes true, not again while it
stays true. The first look after a start only notes how things are."""
from __future__ import annotations

from .signals import DOWN, UP

RULES = {                                # key -> (what it is, default: False = off, True = on, a number = its threshold)
    "catalyst": ("New company news or filing", True), "results": ("Quarterly results published", True), "revenue_growth": ("Revenue growth vs last year above (%)", 20.0),
    "pat_growth": ("Profit growth vs last year above (%)", 20.0), "rvol": ("Day RVOL above (×)", 2.5), "pdh": ("5-min close above the previous day high", True),
    "resistance": ("5-min close above another resistance", False), "rs_positive": ("Turns stronger than Nifty today", False), "adx": ("ADX above", False),
    "price_above": ("Price above (₹)", False), "price_below": ("Price below (₹)", False)}
DEFAULTS = {k: v for k, (_, v) in RULES.items()}
NUMERIC = {"revenue_growth", "pat_growth", "rvol", "adx", "price_above", "price_below"}


def clean(raw: dict) -> dict:
    """Validated settings of one stock: only known rules; a number where a threshold is needed, or False."""
    out = {}
    for k, v in (raw or {}).items():
        if k not in RULES:
            raise ValueError(f"unknown alert {k}")
        if k in NUMERIC:
            if v in (None, False, ""):
                out[k] = False
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not -1e4 < v < 1e7 or v != v:
                raise ValueError(f"{RULES[k][0]}: give a number, or leave it empty")
            out[k] = float(v)
        else:
            out[k] = bool(v)
    return out


class WatchAlerts:
    def __init__(self):
        self.state: dict[tuple, object] = {}

    def _rose(self, key: tuple, now_true: bool | None) -> bool:
        if now_true is None:
            return False
        before, self.state[key] = self.state.get(key), now_true
        return before is False and now_true

    def check(self, sym: str, rules: dict, row: dict, view: dict, catalysts: list[dict], result: dict | None) -> list[tuple[str, str, str]]:
        """[(rule, direction, text)] for the conditions that just became true."""
        r, out = {**DEFAULTS, **(rules or {})}, []
        ltp, rv = row.get("ltp"), row.get("rvol")
        above = lambda x, lim: None if x is None or not lim else x > lim                       # noqa: E731
        for k, cond, text in (("rvol", above(rv, r["rvol"]), f"volume is {rv or 0:.1f}× usual"), ("adx", above(row.get("adx"), r["adx"]), f"ADX rose to {row.get('adx') or 0:.0f}"),
                              ("price_above", above(ltp, r["price_above"]), f"price {ltp or 0:.2f} is above your {r['price_above'] or 0:.2f}"),
                              ("price_below", None if not ltp or not r["price_below"] else ltp < r["price_below"], f"price {ltp or 0:.2f} is below your {r['price_below'] or 0:.2f}"),
                              ("rs_positive", None if row.get("rs") is None else row["rs"] > 0, f"now stronger than Nifty today ({row.get('rs') or 0:+.2f} points)")):
            if r[k] and self._rose((sym, k, r[k]), cond):
                out.append((k, "down" if k == "price_below" else "up", text))
        up = {x["name"]: x for x in view.get("levels") or [] if x["state"] == UP}
        for k, names in (("pdh", {"Previous day high"}), ("resistance", {n for n in up if n != "Previous day high"} | {"-"})):
            hit = [up[n] for n in names if n in up]
            if r[k] and self._rose((sym, k), bool(hit)):
                out.append((k, "up", f"a 5-min candle closed above {hit[0]['name'].lower()} {hit[0]['price']:.2f}"))
        down = [x for x in view.get("levels") or [] if x["state"] == DOWN and x["name"] == "Previous day low"]
        if r["pdh"] and self._rose((sym, "pdl"), bool(down)):
            out.append(("pdh", "down", f"a 5-min candle closed below the previous day low {down[0]['price']:.2f}"))
        for kind, key in (("results", "results"), ("other", "catalyst")):
            links = {c["link"]: c for c in catalysts if (c["kind"] == "results") == (kind == "results")}
            seen = self.state.get((sym, "links", kind))
            self.state[(sym, "links", kind)] = set(links) | (seen or set())
            if seen is not None and r[key]:
                for l in set(links) - seen:                 # noqa: E741
                    c = links[l]
                    out.append((key, "down" if c["sign"] < 0 else "up", f"{c['category']}: {c['headline'][:160]}"))
        if result:
            link, seen = str(result["result"]["end"]), self.state.get((sym, "result"))      # a new period, not a corrected filing of the same one
            self.state[(sym, "result")] = link
            if seen is not None and seen != link:
                for k, m, name in (("revenue_growth", "revenue_yoy", "revenue"), ("pat_growth", "pat_yoy", "net profit")):
                    p = result["compare"][m]["pct"]
                    if r[k] and p is not None and p > r[k]:
                        out.append((k, "up", f"{name} grew {p:.0f}% vs a year ago"))
            elif seen is None:
                self.state[(sym, "result")] = link
        else:
            self.state.setdefault((sym, "result"), "")
        return out
