"""Do two stories report the same event? Words of the headlines (rare words weigh more), the companies, the numbers and
the time between them. Different companies are never the same event, however alike the headlines are."""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

_STOP = set("a an the of to in on for and or by with from at as is are be was were its it this that after over amid into up down new says said will has have had how why what "
            "more than about india indian news shares share stock stocks rs crore lakh cr million billion today per cent percent".split())


def _stem(w: str) -> str:
    """prices, priced, price -> pric; falls -> fall; buses -> bus"""
    return re.sub(r"(ing|ed|(?<!s)s)$", "", w).rstrip("e") if len(w) > 4 else w


def words(title: str) -> set[str]:
    out = set()
    text = re.sub(r"\bu\.s\.?", "us", title.lower().replace("’", "'"))
    for w in re.findall(r"[a-z0-9][a-z0-9.,]*", text):
        w = w.strip(".,").replace(",", "")
        if w and w not in _STOP and (len(w) > 2 or w.isdigit() or w in ("us", "uk", "eu", "ai", "ev")):
            out.add(w if w[0].isdigit() else _stem(w))
    return out


class Grouper:
    def __init__(self, hours: float = 48):
        self.hours = hours
        self.df: Counter = Counter()
        self.n = 0
        self.by_word: dict[str, set] = defaultdict(set)    # word -> event ids
        self.members: dict[int, list] = {}                 # event id -> [(words, time)]
        self.facts: dict[int, dict] = {}

    def add(self, event_id: int, title: str, when, facts: dict) -> None:
        ws = words(title)
        self.df.update(ws)
        self.n += 1
        self.members.setdefault(event_id, []).append((ws, when))
        del self.members[event_id][12:]
        f = self.facts.setdefault(event_id, {"companies": set(), "numbers": set(), "themes": set(), "type": facts["type"]})
        for k in ("companies", "numbers", "themes"):
            f[k] |= set(facts[k])
        for w in ws:
            self.by_word[w].add(event_id)

    def drop(self, event_ids) -> None:
        gone = set(event_ids)
        for e in gone:
            self.members.pop(e, None)
            self.facts.pop(e, None)
        for w in [w for w, s in self.by_word.items() if s & gone]:
            self.by_word[w] -= gone
            if not self.by_word[w]:
                del self.by_word[w]

    def _w(self, w: str) -> float:
        return math.log(1 + (self.n + 1) / (1 + self.df[w]))

    def find(self, title: str, when, facts: dict) -> int | None:
        """The event this story belongs to, or None."""
        ws = words(title)
        if not ws:
            return None
        cands = Counter(e for w in ws for e in self.by_word.get(w, ()))
        mine = sum(self._w(w) for w in ws)
        best = (0.0, None)
        for e, shared in cands.items():
            if shared < (1 if facts["type"] == "price_move" else 2):
                continue
            f = self.facts[e]
            if facts["companies"] and f["companies"] and not set(facts["companies"]) & f["companies"]:
                continue
            same_co = bool(set(facts["companies"]) & f["companies"])
            same_no = bool(set(facts["numbers"]) & f["numbers"])
            for other, t in self.members[e]:
                if abs((when - t).total_seconds()) > self.hours * 3600:
                    continue
                both = sum(self._w(w) for w in ws & other)
                sim = 2 * both / ((mine + sum(self._w(w) for w in other)) or 1)
                need = 0.62
                hours = abs((when - t).total_seconds()) / 3600
                if facts["type"] == f["type"] and (same_co or (same_no and set(facts["themes"]) & f["themes"])):
                    need = 0.34 if same_co and same_no else 0.42
                    if same_co and facts["type"] in ("order_received", "tender_awarded", "acquisition", "results") and hours <= 30:
                        need = 0.22                        # one company, one kind of event, one day
                elif same_no and same_co:
                    need = 0.42
                if facts["type"] == f["type"] == "price_move" and set(facts["themes"]) & f["themes"] and hours <= 10:
                    need = 0.10                            # "oil falls ..." from five papers is one move
                if sim >= need and sim > best[0]:
                    best = (sim, e)
        return best[1]
