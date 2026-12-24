"""Which business themes, categories and region a story is about.

Themes and their phrases come from company_relationships.json; the general categories (policy, corporate, global ...)
from the patterns here. A phrase in the headline counts fully; one only in the summary counts when it isn't alone.
"""
from __future__ import annotations

import re

GOV, INFRA, EV, DEF, BANK, ENERGY, MANUF, CORP, GLOBAL = (
    "Government and Policy", "Infrastructure", "Electric Vehicles", "Defence", "Banking and Finance", "Energy", "Manufacturing",
    "Corporate Developments", "Global and Geopolitical")
CATEGORIES = (GOV, INFRA, EV, DEF, BANK, ENERGY, MANUF, CORP, GLOBAL)

_CAT = [(c, re.compile(p, re.I)) for c, p in (
    (GOV, r"\bcabinet\b|\bunion budget\b|\bbudget 20\d\d|\bministry\b|\bminister\b|\bcentre\b|\bgovt\b|\bgovernment\b|\bsubsid|\bpli\b|\bgst\b|"
          r"\bimport (dut|curb|ban)|\bexport (dut|curb|ban)|\bsebi\b|\bnotif(ies|ied)\b|\bparliament\b|\bbill\b|\bprocurement\b|\bpolicy\b"),
    (BANK, r"\brbi\b|\brepo\b|\bnbfcs?\b|\bcredit growth\b|\binterest rates?\b|\bbanks?\b|\blend(ers?|ing)\b|\binsur(ance|er)"),
    (MANUF, r"\b(new|greenfield|brownfield) (plant|factory|facility|unit)\b|\bcapacity expansion\b|\bmanufactur|\bfactory\b|\bcommission(s|ed|ing)\b.{0,30}\b(plant|unit|facility)"),
    (CORP, r"\border book\b|\b(bags?|wins?|secures?|receives?)\b.{0,40}\b(order|contract)|\bmerger\b|\bacqui(res?|red|sition)\b|\bjoint venture\b|\bstake\b|"
           r"\bq[1-4]\b.{0,30}\b(result|profit|revenue|net)|\bnet profit\b|\bpromoters?\b|\b(ceo|cfo|md)\b|\bipo\b|\blaunches\b|\bpartner(s|ship)\b"),
    (GLOBAL, r"\bfed(eral reserve)?\b|\bwar\b|\bceasefire\b|\bsanction|\btruce\b|\btariffs?\b|\btrade (deal|agreement|war|truce|pact)\b|\bopec\b|"
             r"\bchina\b|\bchinese\b|\brussia|\bukrain|\biran\b|\bisrael|\bsupply chain"))]

INDIA = re.compile(r"\bindia'?s?\b|\bindian\b|\bmodi\b|\brbi\b|\bsebi\b|\bnse\b|\bbse\b|\bnifty\b|\bsensex\b|\brupee|₹|\brs\.? ?\d|\bcrore|\blakh|\bunion (cabinet|minister|budget)|"
                   r"\b(delhi|mumbai|bengaluru|bangalore|chennai|kolkata|hyderabad|pune|ahmedabad|gujarat|maharashtra|karnataka|tamil nadu|kerala|"
                   r"telangana|andhra pradesh|uttar pradesh|madhya pradesh|rajasthan|punjab|haryana|bihar|odisha|assam|jharkhand|chhattisgarh|goa|"
                   r"uttarakhand|himachal|jammu|kashmir|west bengal|noida|gurugram|lucknow|jaipur|visakhapatnam|surat|indore|nagpur)\b|"
                   r"\b(nhai|drdo|nclt|irdai|trai|cbdt|cbic|dgca|dgft|niti aayog|lok sabha|rajya sabha|pib)\b", re.I)
FOREIGN = re.compile(r"\b(us|u\.s\.|usa|america|american|china|chinese|japan|korea|uk|britain|british|europe|european|eu|germany|german|france|french|"
                     r"russia|russian|ukraine|iran|israel|saudi|uae|dubai|qatar|brazil|mexico|canada|canadian|australia|indonesia|vietnam|thailand|"
                     r"pakistan|bangladesh|sri lanka|singapore|taiwan|turkey|chile|chilean|africa|nigeria|kenya|poland|italy|spain|wall street|trump|"
                     r"nasdaq|bank of japan|ecb)\b", re.I)
# Round-ups, live pages, tips and explainers: not an event.
NOISE = re.compile(r"\blive updates?\b|\bstock market (live|today|highlights|closing)\b|\bmarket (live|wrap|highlights)\b|\bstocks? (to|in) (watch|buy|focus|news)\b|\bshares to buy\b|"
                   r"\btop (stock )?(picks|gainers|losers)\b|\bbuy or sell\b|\bhow to\b|\bwhat (is|are)\b|\bexplained\b|\bhere'?s (why|how|what)\b|\bfactors\b.{0,20}\b(market|sensex|nifty|fall|rally)|"
                   r"\bdaily horoscope\b|\bmultibagger\b|\bpenny stock|\btrade setup\b|\bshare price (target|live|today)\b|\bquiz\b|\bin pics\b|\bpodcast\b|\bopinion\b|\beditorial\b|"
                   r"\bforecast\b.{0,40}\b(price|rate|week|gold|silver)|\bprice forecast\b|\brates? live\b|\blive,|\bkey levels\b|\bvaluations?\b|\bre-?rating\b|\bin \d+ (days|weeks|months|sessions|years)\b.{0,10}$|"
                   r"^(why|how|should|can|will|is|are|do|does|what|which|who|when)\b|\?\s*(\||$)|\byear[- ]end review\b|\bin 20\d\d:|\bstock (with|under|in which)\b|\bstocks? .{0,40}\border book\b|\bplaybook\b|"
                   r"\bpicks?\b.{0,15}\b(20\d\d|stock|share)|\btank up to\b|\bopens? (higher|lower|flat)\b|\b(sensex|nifty)\b.{0,40}\b(ends?|close[sd]?|opens?|points?|pts)\b|\binterview\b|"
                   r"\b(weekend|festive|christmas|new year) (offer|sale|gift|trip)|\btop ?10|\bsell-?off\b|\bgoogle trends\b|\btrading (above|below)\b|\b(gold|silver) rates?\b.{0,30}\b(today|in|check)\b|\b(agm|egm|board meeting) schedule\b|\bstock price\b|"
                   r"\bgift nifty\b|\bnifty (auto|bank|it|metal|pharma|realty|fmcg)\b.{0,30}\b(falls?|rises?|up|down|gains?)\b|\b(upper|lower) circuits?\b|\bsubscribe\b|\ballotment\b|\bprice band\b|"
                   r"\bstock crash\b|\bglobal markets? today\b|\b(asian|global|us|european) (stocks|shares|markets)\b|\bstocks? (ideas?|on fire|lead)\b|\bfavourites\b|\bmovie|\bbox office\b|\bcricket|\bipl\b|\bmock trading\b|\bipo gmp\b|\bgmp today\b|\bweekly wrap\b|\bstocks that\b|\bthese \d+ (stocks|shares)\b|^\d+ (stocks|shares|companies|things)\b", re.I)

# Crime, accidents and the like mention products without being about the business
_UNRELATED = re.compile(r"\bsmuggl|\barrest|\baccident|\bkilled\b|\bdies\b|\bdeath|\binjured|\bcyber|\bsurger|\bmurder|\bbust(s|ed)?\b|\bseiz(es|ed|ure)\b|\bfire (at|in)\b", re.I)


def classify(title: str, summary: str, themes: list, group: str = "") -> dict:
    """{"themes": {id: strength 0.35-1}, "categories": [...], "india": bool, "foreign": bool, "noise": bool}"""
    text = f"{title}. {summary}"
    india = bool(INDIA.search(text)) or (group.startswith("India") and not FOREIGN.search(title))
    found = {}
    for t in themes:
        if t.unless is not None and t.unless.search(text):
            continue
        if t.phrases.search(title):
            found[t.id] = 1.0
        elif summary:
            hits = {m.group(0).lower() for m in t.phrases.finditer(summary)}
            if len(hits) >= 2:
                found[t.id] = 0.5
            elif hits:
                found[t.id] = 0.35
    if _UNRELATED.search(title):
        found = {}
    if not india:                                         # a Brazilian bus order says nothing about Indian bus makers
        found = {k: v for k, v in found.items() if any(t.id == k and t.glob for t in themes)}
    strong = {k: v for k, v in found.items() if v >= 0.5}
    cats = [next(t.category for t in themes if t.id == k) for k in (strong or found)]
    cats += [c for c, rx in _CAT if rx.search(title)]
    if not cats:
        cats = [c for c, rx in _CAT if rx.search(summary)][:1]
    return {"themes": found, "categories": list(dict.fromkeys(cats)), "india": india, "foreign": bool(FOREIGN.search(title)),
            "noise": bool(NOISE.search(title))}
