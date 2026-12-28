"""Names, places, amounts and quantities in a story. `CompanyIndex` finds listed companies by the names the press uses."""
from __future__ import annotations

import re
from collections import Counter

from ...announcements import name_key, phrase_regex

_MONEY = re.compile(r"(?:(?P<cur>₹|rs\.?|inr|\$|us\$|usd|€)\s?)(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?P<u>lakh crore|lakh cr|crore|cr|lakh|billion|bn|million|mn|trillion|tn)?\b|"
                    r"(?P<n2>\d[\d,]*(?:\.\d+)?)[\s-]?(?P<u2>lakh crore|lakh cr|crore|cr)\b", re.I)
_IN_CR = {"lakh crore": 1e5, "lakh cr": 1e5, "crore": 1, "cr": 1, "lakh": 0.01, "": 1e-7}
_USD_CR = {"trillion": 9e6, "tn": 9e6, "billion": 9000, "bn": 9000, "million": 9, "mn": 9, "": 9e-6}     # at about ₹90 a dollar
_INR_WORD = {"billion": 100, "bn": 100, "million": 0.1, "mn": 0.1, "trillion": 1e5, "tn": 1e5}
_QTY = re.compile(r"\b(\d[\d,]*(?:\.\d+)?)\s?(?:new |additional |more |electric |battery |indigenous |light |lakh )*"
                  r"(buses|e-buses|coaches|wagons|trains|locomotives|aircraft|jets|helicopters|drones|missiles|ships|vessels|tanks|vehicles|cars|trucks|"
                  r"mw|gw|gwh|mwh|kwp|km|kms|kilometres|tonnes|mt|mtpa|homes|houses|units|meters|pumps|stations|chargers|acres|jobs|stores|hospitals|beds)\b", re.I)
_MINISTRY = re.compile(r"\b(?:Union )?(?:Ministry of|Department of|Department for)(?: [A-Z][\w&]+| and| of| for){1,6}|\b(?:RBI|SEBI|NHAI|DRDO|CCI|NCLT|IRDAI|TRAI|DGCA|DGFT|NITI Aayog|"
                       r"Reserve Bank of India|Union Cabinet|Defence Acquisition Council|Federal Reserve|OPEC\+?|World Bank|IMF)\b")
_COUNTRY = re.compile(r"\b(India|US|USA|China|Japan|South Korea|UK|Germany|France|Russia|Ukraine|Iran|Israel|Saudi Arabia|UAE|Qatar|Brazil|Canada|Australia|"
                      r"Indonesia|Vietnam|Bangladesh|Pakistan|Sri Lanka|Nepal|Singapore|Taiwan|European Union)\b")
_PLACE = re.compile(r"\b(Delhi|Mumbai|Bengaluru|Chennai|Kolkata|Hyderabad|Pune|Ahmedabad|Gujarat|Maharashtra|Karnataka|Tamil Nadu|Kerala|Telangana|"
                    r"Andhra Pradesh|Uttar Pradesh|Madhya Pradesh|Rajasthan|Punjab|Haryana|Bihar|Odisha|Assam|Jharkhand|Chhattisgarh|Goa|West Bengal|"
                    r"Uttarakhand|Himachal Pradesh|Jammu|Kashmir|Noida|Gurugram|Lucknow|Jaipur|Visakhapatnam|Surat|Indore|Nagpur|Tripura)\b")
_DATE = re.compile(r"\b(?:\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
                   r"(?:,? 20\d\d)?|by (?:March |FY)?20\d\d|FY\d\d|Q[1-4] ?FY\d\d|20[2-4]\d)\b")
# These contain a listed company's name but aren't it
_NOT_COMPANY = re.compile(r"\breserve bank of india\b|\bncc (cadets?|camp|unit|day|wing)\b|\bbank of japan\b|\bbank of england\b|\bworld bank\b|\badani group\b|\btata group\b|\breliance group\b|\bmahindra group\b|"
                          r"\btata sons\b|\bsbi general\b( insurance)?|\btata trusts?\b|\bexport[- ]import bank\b|\bsteel authority\b(?! of india)|\bhdfc (mf|mutual fund|amc)\b|\bsbi (mf|mutual fund|funds?|research|caps)\b|"
                          r"\b(icici|axis|kotak|nippon|motilal)\b[\w ]{0,12}\b(securities|mutual fund|mf|direct|equities|institutional equities)\b", re.I)
_SHARE_WORD = re.compile(r"\W{0,3}(?:ltd|limited|shares?|stock|share price)\b", re.I)

# Words too plain to start a two-word short name
_PLAIN = set("general national indian india state global united new first east west south north central great royal modern premier standard universal international american asian european digital "
             "smart green super life power energy food data bank the all best star gold silver oil gas steel sun blue red black white".split())


def money(text: str) -> list[dict]:
    """[{"text", "crore"}], largest first (dollars at about ₹90)."""
    out = []
    for m in _MONEY.finditer(text):
        n, u = float((m["n"] or m["n2"]).replace(",", "")), (m["u"] or m["u2"] or "").lower()
        cur = (m["cur"] or "").lower()
        if cur in ("$", "us$", "usd", "€"):
            cr = n * _USD_CR.get(u, _USD_CR[""])
        else:
            cr = n * _IN_CR.get(u, _INR_WORD.get(u, 1e-7))
        if cr >= 0.5:
            out.append({"text": m[0].strip(), "crore": round(cr, 1)})
    return sorted(out, key=lambda x: -x["crore"])


def quantities(text: str) -> list[str]:
    return list(dict.fromkeys(f"{m[1]} {m[2].lower()}" for m in _QTY.finditer(text)))[:5]


class CompanyIndex:
    """name -> symbol for every listed company (watchlist.csv) plus the aliases of company_relationships.json. The longest
    name wins, so 'Hindustan Zinc' is never also 'Hindustan ...'."""

    def __init__(self, listing_rows: dict[str, dict], companies: dict[str, dict], common: set[str], shared=()):
        self.names: dict[tuple, tuple] = {}                # name words -> (symbol, role, needs a share word?)
        self.longest = 1
        every = [[w for w in self._words(re.sub(r"\([^)]*\)", " ", r.get("company") or "")) if w not in ("limited", "ltd")] for r in listing_rows.values()]
        every = [w[1:] if len(w) > 1 and w[0] == "the" else w for w in every]
        pairs, freq = Counter(tuple(w[:2]) for w in every), Counter(w[0] for w in every if w)
        for sym, r in listing_rows.items():
            words = self._words(re.sub(r"\([^)]*\)", " ", r.get("company") or ""))
            words = [w for w in words if w not in ("limited", "ltd")]
            if len(words) > 1 and words[0] == "the":
                words = words[1:]                          # the press writes "Federal Bank", not "The Federal Bank"
            short = words[:-1] if len(words) > 2 and words[-1] in ("company", "corporation", "industries", "technologies", "india") else None
            # "Swan Defence" for Swan Defence and Heavy Industries: two words, when no other company starts with them
            lead = tuple(words[:2])
            pair = list(lead) if len(words) > 2 and pairs[lead] == 1 and freq[lead[0]] <= 2 and len(lead[0]) > 2 and lead[0] not in _PLAIN else None
            for cut in (words, short, pair):
                if cut and cut[-1] not in ("of", "and", "the") and not (len(cut) == 1 and len(cut[0]) < 4):
                    # one ordinary word ("Trident", "Page") counts only as "Trident shares" / "Trident Ltd"
                    self._add(cut, sym, "company", len(cut) == 1 and (cut[0] in common or len(cut[0]) < 6))
        # one name for several listed companies ("Tata Motors"): told apart by the other words, else all of them
        self.shared = {tuple(self._words(x["name"])): [(s, re.compile("|".join(phrase_regex(p) for p in ps), re.I))
                                                       for s, ps in x["companies"].items() if s in listing_rows] for x in shared}
        self.patterns: list[tuple] = []
        # a company's own names first: news about a listed subsidiary is about it, not its parent
        for role, key in (("company", "aliases"), ("company", "brands"), ("subsidiary", "subsidiaries"), ("joint_venture", "joint_ventures")):
            for sym, c in companies.items():
                for a in (c.get(key) or ()) if sym in listing_rows else ():
                    if "*" in a or not re.fullmatch(r"[\w &.'-]+", a):
                        self.patterns.append((re.compile(phrase_regex(a), re.I), sym, role))
                    else:
                        self._add(self._words(a), sym, role, False, own=role == "company")

    @staticmethod
    def _words(text: str) -> list[str]:
        return name_key(text).split()

    def _add(self, words, sym, role, share, own=False) -> None:
        k = tuple(words)
        if k and (own or k not in self.names):
            self.names[k] = (sym, role, share)
            self.longest = max(self.longest, len(k))

    def find(self, text: str) -> list[dict]:
        """[{"symbol", "role", "at", "end", "name"}] in reading order, each company once."""
        text = re.sub(r"[’`]", "'", text)
        blanked = _NOT_COMPANY.sub(lambda m: "#" * len(m[0]), text)
        toks = [(m[0], m.start(), m.end()) for m in re.finditer(r"[A-Za-z0-9]+(?:&[A-Za-z]+)?|&", blanked)]
        keys = []
        for t, a, b in toks:                               # 'M&M' and 'L&T' as one written word, '&' = 'and'
            keys.append(("and" if t == "&" else t.lower(), t, a, b))
        flat = []
        for k, t, a, b in keys:
            if "&" in k:
                x, y = k.split("&", 1)
                flat += [(x, t, a, b), ("and", t, a, b), (y, t, a, b)]
            else:
                flat.append((k, t, a, b))
        out, seen, i = [], set(), 0
        while i < len(flat):
            for n in range(min(self.longest, len(flat) - i), 0, -1):
                hit = self.names.get(tuple(x[0] for x in flat[i:i + n]))
                if hit is None or not (flat[i][1][0].isupper() or flat[i][1][0].isdigit()) and hit[1] == "company" and n == 1:
                    continue                               # one word must be written as a name
                sym, role, share = hit
                end = flat[i + n - 1][3]
                if n > 1 and not flat[i][1][0].isupper() and not flat[i][1][0].isdigit():
                    continue
                shout = n == 1 and len(flat[i][1]) >= 4 and flat[i][1].isupper() and not text.isupper()      # "NBCC bags ..."
                if share and not shout and not _SHARE_WORD.match(text[end:]):
                    continue
                both = self.shared.get(tuple(x[0] for x in flat[i:i + n]))
                syms = [s for s, rx in both or () if rx.search(text)] or [s for s, _ in both or ()] or [sym]
                for s in syms:
                    if s not in seen:
                        seen.add(s)
                        out.append({"symbol": s, "role": role, "at": flat[i][2], "end": end, "name": text[flat[i][2]:end], "unclear": len(syms) > 1})
                i += n - 1
                break
            i += 1
        for rx, sym, role in self.patterns:
            m = rx.search(blanked)
            if m and sym not in seen:
                seen.add(sym)
                out.append({"symbol": sym, "role": role, "at": m.start(), "end": m.end(), "name": text[m.start():m.end()]})
        return sorted(out, key=lambda x: x["at"])


def extract(title: str, summary: str, index: CompanyIndex) -> dict:
    text = f"{title}. {summary}"
    in_title = index.find(title)
    have = {c["symbol"] for c in in_title}
    return {"companies": [{**c, "in_title": True} for c in in_title] +
                         [{**c, "in_title": False} for c in index.find(summary) if c["symbol"] not in have],
            "bodies": list(dict.fromkeys(m[0] for m in _MINISTRY.finditer(text)))[:5],
            "countries": list(dict.fromkeys(m[0] for m in _COUNTRY.finditer(text)))[:5],
            "places": list(dict.fromkeys(m[0] for m in _PLACE.finditer(text)))[:5],
            "values": money(text)[:4], "quantities": quantities(text), "dates": list(dict.fromkeys(m[0] for m in _DATE.finditer(text)))[:4]}
