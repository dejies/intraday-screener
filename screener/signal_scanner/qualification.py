"""SignalQualificationService: the bullish and the bearish rule sets.

Confirmed bullish signal: every mandatory condition passes:
    1 a bullish candlestick pattern on the latest completed candle(s)   2 RVOL >= SIGNAL_SCANNER_RVOL_MIN (2.5)
    3 MACD line > signal line (or the MACD mode chosen)                  4 RSI > 50
    5 ADX >= 20   6 +DI > -DI                                           7 LTP > VWAP (if required)
    8 RS vs NIFTY 50 > 0                                                9 RS vs sector > 0 (if required)
    EMA 9 > 20 > 50 is a confirmation that adds points (or mandatory, SIGNAL_SCANNER_EMA_MODE).
Bearish: the mirror image (a bearish pattern, MACD below its signal, RSI < 50, -DI > +DI, LTP < VWAP, RS < 0).

Developing setup: a pattern of that direction *and* RVOL pass, but at least one other mandatory condition fails
or has no data yet: the window lists what is missing. A condition whose data is missing is `None` ("no data"):
it never passes, and a setup with one is never shown as confirmed. Doji and an unbroken Inside Bar are neutral:
they never qualify. Indicators come from completed candles; price, VWAP and RS are live.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import IntradayScannerConfig
from .engine import CandleEval, RelativeVolumeEngine
from .patterns import BEARISH, BULLISH, primary
from .relative_strength import quadrant, rs_values

CONFIRMED, DEVELOPING = "confirmed", "developing"


@dataclass
class Condition:
    key: str
    label: str
    passed: bool | None          # None = no data (never a pass)
    value: str
    need: str
    mandatory: bool
    weight: str | None = None    # the score weight it earns (None: shown, not scored on its own)
    credit: float = 1.0          # share of the weight when it passes (partial outside the preferred range)

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "passed": self.passed, "value": self.value,
                "need": self.need, "mandatory": self.mandatory}


@dataclass
class Qualification:
    direction: str
    status: str | None                      # confirmed / developing / None (neither)
    pattern: object | None
    conditions: list[Condition] = field(default_factory=list)

    @property
    def missing(self) -> list[Condition]:
        return [c for c in self.conditions if c.mandatory and c.passed is not True]


def _f(x, nd=2, sign=False):
    if x is None:
        return "no data"
    return f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}"


def _cmp(value, ok: bool | None) -> bool | None:
    return None if value is None else bool(ok)


class SignalQualificationService:
    def __init__(self, scfg: IntradayScannerConfig):
        self.scfg = scfg
        self.rvol = RelativeVolumeEngine(scfg.rvol_mode, scfg.rvol_min)

    # ---------------------------------------------------------------- the conditions
    def conditions(self, direction: str, ev: CandleEval, live: dict, rs: dict | None) -> list[Condition]:
        s, ind = self.scfg, ev.ind
        bull = direction == BULLISH
        out = []
        pat = primary(ev.patterns, direction)
        out.append(Condition("pattern", "Pattern", pat is not None, pat.name if pat else "none",
                             f"a {direction} pattern", True, "pattern"))

        rv = self.rvol.value(ind)
        out.append(Condition("rvol", f"RVOL ({'candle' if s.rvol_mode != 'day' else 'day'})",
                             _cmp(rv, rv is not None and rv >= s.rvol_min), _f(rv), f"≥ {s.rvol_min:g}", True, "rvol"))

        line, sig, hist, cross = ind.get("macd"), ind.get("macd_signal"), ind.get("macd_hist"), ind.get("macd_cross")
        if hist is None or line is None:
            ok = None
        else:
            side = hist > 0 if bull else hist < 0
            if s.macd_mode == "fresh_cross":
                ok = side and cross == direction
            elif s.macd_mode == "signal_and_zero":
                ok = side and (line > 0 if bull else line < 0)
            else:
                ok = side
        need = {"fresh_cross": f"fresh {'bullish' if bull else 'bearish'} cross (last {s.macd_cross_bars})",
                "signal_and_zero": f"MACD {'>' if bull else '<'} signal and {'>' if bull else '<'} 0"}.get(
            s.macd_mode, f"MACD {'>' if bull else '<'} signal")
        out.append(Condition("macd", "MACD", ok, macd_text(ind), need, True, "macd"))

        r = ind.get("rsi")
        rok = _cmp(r, r is not None and (r > s.rsi_level if bull else r < s.rsi_level))
        pref = r is not None and ((s.rsi_level < r <= s.rsi_overbought) if bull else (s.rsi_oversold <= r < s.rsi_level))
        out.append(Condition("rsi", "RSI", rok, _f(r, 1) + (rsi_zone(r, s) or ""), f"{'>' if bull else '<'} {s.rsi_level:g}",
                             True, "rsi", 1.0 if pref else s.partial_credit))

        adx, pdi, mdi = ind.get("adx"), ind.get("plus_di"), ind.get("minus_di")
        aok = _cmp(adx, adx is not None and adx >= s.adx_min)
        out.append(Condition("adx", "ADX", aok, _f(adx, 1) + (f" ({trend_strength(adx, s)})" if adx is not None else ""),
                             f"≥ {s.adx_min:g}", True, "adx",
                             1.0 if adx is not None and adx >= s.adx_strong else s.partial_credit))
        dok = None if pdi is None or mdi is None else (pdi > mdi if bull else mdi > pdi)
        out.append(Condition("di", "+DI / −DI", dok, f"{_f(pdi, 1)} / {_f(mdi, 1)}",
                             "+DI > −DI" if bull else "−DI > +DI", True))

        ltp, vwap = live.get("ltp"), live.get("vwap")
        buf = s.vwap_buffer_pct / 100
        vok = None if not ltp or not vwap else (ltp > vwap * (1 + buf) if bull else ltp < vwap * (1 - buf))
        diff = (ltp / vwap - 1) * 100 if ltp and vwap else None
        out.append(Condition("vwap", "VWAP", vok, f"{_f(diff, 2, True)} %" if diff is not None else "no data",
                             f"LTP {'>' if bull else '<'} VWAP" + (f" by {s.vwap_buffer_pct:g} %" if buf else ""),
                             s.vwap_required, "vwap"))

        al = ema_alignment(ind, s.ema_require_200)
        eok = None if al is None else al == direction
        out.append(Condition("ema", "EMA 9/20/50", eok, al or "no data",
                             f"EMA 9 {'>' if bull else '<'} 20 {'>' if bull else '<'} 50" + (" (and 200)" if s.ema_require_200 else ""),
                             s.ema_mode == "mandatory", "ema"))

        for key, label, field_, minimum, mandatory in (
                ("rs_nifty", "RS vs NIFTY 50", "vs_nifty", s.rs_nifty_min, True),
                ("rs_sector", "RS vs sector", "vs_sector", s.rs_sector_min, s.rs_sector_required)):
            vals = rs_values(rs, s.rs_period, field_)
            fails = [v for v in vals if v is not None and not (v > minimum if bull else v < -minimum)]
            ok = False if fails else (None if any(v is None for v in vals) else True)
            shown = ", ".join(_f(v, 2, True) for v in vals)
            out.append(Condition(key, label, ok, shown, f"{'>' if bull else '<'} {'' if bull or not minimum else '−'}{minimum:g} "
                                 f"({'60m, day and 5d' if s.rs_period == 'all' else s.rs_period})", mandatory, key))
        return out

    # ---------------------------------------------------------------- the verdict
    def qualify(self, direction: str, ev: CandleEval, live: dict, rs: dict | None) -> Qualification:
        conds = self.conditions(direction, ev, live, rs)
        by = {c.key: c for c in conds}
        pat = primary(ev.patterns, direction)
        if all(c.passed is True for c in conds if c.mandatory):
            status = CONFIRMED
        elif by["pattern"].passed and by["rvol"].passed:
            status = DEVELOPING
        else:
            status = None
        return Qualification(direction, status, pat, conds)


# ---------------------------------------------------------------- display helpers
def macd_text(ind: dict) -> str:
    line, sig, cross = ind.get("macd"), ind.get("macd_signal"), ind.get("macd_cross")
    if line is None or sig is None:
        return "no data"
    if cross == "bullish":
        state = "fresh bullish cross"
    elif cross == "bearish":
        state = "fresh bearish cross"
    elif line > sig:
        state = "bullish momentum"
    elif line < sig:
        state = "bearish momentum"
    else:
        state = "flat"
    return f"{state} ({line:.2f} vs {sig:.2f})"


def macd_status(ind: dict) -> str | None:
    line, sig, cross = ind.get("macd"), ind.get("macd_signal"), ind.get("macd_cross")
    if line is None or sig is None:
        return None
    if cross in ("bullish", "bearish"):
        return f"Fresh {cross} cross"
    return "Bullish" if line > sig else "Bearish" if line < sig else "Flat"


def rsi_zone(r, s) -> str | None:
    if r is None:
        return None
    if r > s.rsi_overbought:
        return " (overbought)"
    if r < s.rsi_oversold:
        return " (oversold)"
    return None


def trend_strength(adx, s) -> str | None:
    if adx is None:
        return None
    if adx >= s.adx_strong:
        return "strong trend"
    if adx >= s.adx_min:
        return "trend"
    return "no trend"


def ema_alignment(ind: dict, require_200: bool = False) -> str | None:
    """bullish (EMA 9 > 20 > 50), bearish (9 < 20 < 50), mixed; None when one is missing. With require_200 the
    chain also needs EMA 50 above (below) EMA 200."""
    e = [ind.get("ema9"), ind.get("ema20"), ind.get("ema50")]
    if require_200:
        e.append(ind.get("ema200"))
    if any(v is None for v in e):
        return None
    if all(a > b for a, b in zip(e, e[1:])):
        return BULLISH
    if all(a < b for a, b in zip(e, e[1:])):
        return BEARISH
    return "mixed"


def ema200_side(ind: dict, price) -> str | None:
    e = ind.get("ema200")
    if e is None or not price:
        return None
    return "above 200" if price > e else "below 200"
