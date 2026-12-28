"""SQLite for events, mappings, alerts and the company database. Times are stored in UTC and handed over in IST."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from ..clock import IST  # noqa: F401  (documents the zone used below)
from ..news import utc_text

IST_OFFSET = timedelta(hours=5, minutes=30)


def ist(text: str | None) -> datetime | None:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ") + IST_OFFSET if text else None


J = lambda x: json.dumps(x, ensure_ascii=False)             # noqa: E731


class NewsRepository:
    def __init__(self, store):
        self.store = store

    def _tx(self):
        return self.store._lock

    # ---------------------------------------------------------------- events
    def save_event(self, ev: dict, now: datetime) -> int:
        c = self.store.conn
        vals = (ev["title"], ev["summary"], J(ev["categories"]), ev["type"], utc_text(ev["published"]), ev["status"], ev["evidence"], ev["impact"], ev["scope"],
                ev["region"], ev["priority"], ev["confidence"], J(ev["themes"]), J(ev["facts"]), utc_text(now), utc_text(ev["expires"]))
        with self._tx(), c:
            if ev.get("id") is None:
                ev["id"] = c.execute(
                    "INSERT INTO news_events (event_title, event_description, event_category, event_type, event_date, event_status, evidence, impact, scope, region, priority, "
                    "confidence, themes, entities, updated_at, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*vals, utc_text(now))).lastrowid
            else:
                c.execute("UPDATE news_events SET event_title=?, event_description=?, event_category=?, event_type=?, event_date=?, event_status=?, evidence=?, impact=?, scope=?, "
                          "region=?, priority=?, confidence=?, themes=?, entities=?, updated_at=?, expires_at=? WHERE id=?", (*vals, ev["id"]))
            c.executemany("INSERT OR REPLACE INTO news_event_articles (link, event_id) VALUES (?, ?)", [(a["link"], ev["id"]) for a in ev["articles"]])
            c.execute("DELETE FROM news_stock_mapping WHERE event_id = ?", (ev["id"],))
            self._stocks(c, ev)
        return ev["id"]

    @staticmethod
    def _stocks(c, ev: dict) -> None:
        c.executemany("INSERT OR REPLACE INTO news_stock_mapping (event_id, symbol, relationship_type, direct, named, relevance_score, components, explanation, sentiment, "
                      "market_status, market_detail) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      [(ev["id"], s["symbol"], s["relationship"], int(s["direct"]), int(s["named"]), s["score"], J({**s["parts"], "_strength": s["strength"], "_sign": s["sign"]}),
                        s["why"], s["impact"], (s.get("market") or {}).get("state"), J(s.get("market") or {})) for s in ev["stocks"]])

    def save_market(self, events: list[dict], top: dict[int, str]) -> None:
        c = self.store.conn
        with self._tx(), c:
            c.executemany("UPDATE news_stock_mapping SET market_status=?, market_detail=?, relevance_score=? WHERE event_id=? AND symbol=?",
                          [(s["market"]["state"], J(s["market"]), s["score"], e["id"], s["symbol"]) for e in events for s in e["stocks"]])
            c.executemany("UPDATE news_alerts SET market_confirmation_status=? WHERE event_id=?", [(v, k) for k, v in top.items()])

    def load_events(self, since: datetime, articles: dict[str, dict]) -> list[dict]:
        """Events published after `since` whose articles are still kept."""
        c = self.store.conn
        with self._tx():
            rows = c.execute("SELECT * FROM news_events WHERE event_date >= ? ORDER BY id", (utc_text(since),)).fetchall()
            links, stocks = {}, {}
            for r in c.execute("SELECT * FROM news_event_articles"):
                links.setdefault(r["event_id"], []).append(r["link"])
            for r in c.execute("SELECT * FROM news_stock_mapping ORDER BY relevance_score DESC"):
                stocks.setdefault(r["event_id"], []).append(r)
        out = []
        for r in rows:
            arts = [articles[x] for x in links.get(r["id"], []) if x in articles]
            if not arts:
                continue
            ev = {"id": r["id"], "title": r["event_title"], "summary": r["event_description"] or "", "categories": json.loads(r["event_category"]), "type": r["event_type"],
                  "published": ist(r["event_date"]), "status": r["event_status"], "evidence": r["evidence"], "impact": r["impact"], "scope": r["scope"], "region": r["region"],
                  "priority": r["priority"], "confidence": r["confidence"], "themes": json.loads(r["themes"]), "facts": json.loads(r["entities"]), "updated": ist(r["updated_at"]),
                  "expires": ist(r["expires_at"]), "articles": arts, "stocks": []}
            for s in stocks.get(r["id"], []):
                parts = json.loads(s["components"])
                ev["stocks"].append({"symbol": s["symbol"], "relationship": s["relationship_type"], "direct": bool(s["direct"]), "named": bool(s["named"]), "score": s["relevance_score"],
                                     "strength": parts.pop("_strength", .5), "sign": parts.pop("_sign", 0), "parts": parts, "why": s["explanation"], "impact": s["sentiment"],
                                     "market": json.loads(s["market_detail"] or "{}")})
            out.append(ev)
        return out

    def drop_alerts_except(self, event_ids: list[int]) -> None:
        keep = set(event_ids)
        with self._tx(), self.store.conn as c:
            gone = [(r[0],) for r in c.execute("SELECT event_id FROM news_alerts").fetchall() if r[0] not in keep]
            c.executemany("DELETE FROM news_alerts WHERE event_id = ?", gone)

    def prune(self, before: datetime) -> None:
        """Events (and their alerts, read or not) go when their articles do: after NEWS_KEEP_DAYS."""
        c = self.store.conn
        with self._tx(), c:
            old = "SELECT id FROM news_events WHERE event_date < ?"
            t = (utc_text(before),)
            for table in ("news_event_articles", "news_stock_mapping", "news_alerts"):
                c.execute(f"DELETE FROM {table} WHERE event_id IN ({old})", t)
            c.execute(f"DELETE FROM news_events WHERE id IN ({old})", t)

    # ---------------------------------------------------------------- alerts
    def save_alert(self, ev: dict, text: str, now: datetime) -> None:
        """One alert per event. An event that became more certain or bigger is unread again."""
        with self._tx(), self.store.conn as c:
            c.execute("INSERT INTO news_alerts (event_id, symbol, priority, alert_message, market_confirmation_status, created_at, updated_at) VALUES (?,?,?,?,?,?,?) "
                      "ON CONFLICT(event_id) DO UPDATE SET symbol=excluded.symbol, priority=excluded.priority, alert_message=excluded.alert_message, updated_at=excluded.updated_at, "
                      "is_read=0, read_at=NULL, cleared_at=NULL",
                      (ev["id"], ev["stocks"][0]["symbol"] if ev["stocks"] else None, ev["priority"], text, "pending", utc_text(now), utc_text(now)))

    def alerts(self) -> dict[int, dict]:
        with self._tx():
            rows = self.store.conn.execute("SELECT * FROM news_alerts WHERE cleared_at IS NULL").fetchall()
        return {r["event_id"]: {"id": r["id"], "priority": r["priority"], "read": bool(r["is_read"]), "created": ist(r["created_at"]), "updated": ist(r["updated_at"])} for r in rows}

    def unread(self) -> int:
        with self._tx():
            return self.store.conn.execute("SELECT COUNT(*) FROM news_alerts WHERE is_read = 0 AND cleared_at IS NULL").fetchone()[0]

    def mark_read(self, event_ids: list[int] | None, now: datetime) -> int:
        with self._tx(), self.store.conn as c:
            if event_ids is None:
                return c.execute("UPDATE news_alerts SET is_read=1, read_at=? WHERE is_read=0", (utc_text(now),)).rowcount
            return c.executemany("UPDATE news_alerts SET is_read=1, read_at=? WHERE is_read=0 AND event_id=?", [(utc_text(now), i) for i in event_ids]).rowcount

    def clear_old(self, now: datetime) -> int:
        """Read alerts, and expired ones, leave the Alerts tab (the events stay in the other tabs until they are pruned)."""
        with self._tx(), self.store.conn as c:
            return c.execute("UPDATE news_alerts SET cleared_at=? WHERE cleared_at IS NULL AND (is_read=1 OR event_id IN (SELECT id FROM news_events WHERE expires_at < ?))",
                             (utc_text(now), utc_text(now))).rowcount

    # ---------------------------------------------------------------- companies
    def save_companies(self, profiles: dict[str, dict], exposures) -> None:
        with self._tx(), self.store.conn as c:
            c.execute("DELETE FROM company_profiles")
            c.execute("DELETE FROM company_relationships")
            c.executemany("INSERT INTO company_profiles (symbol, profile, updated_at) VALUES (?, ?, ?)",
                          [(s, J(p), utc_text(datetime.now())) for s, p in profiles.items()])
            c.executemany("INSERT OR REPLACE INTO company_relationships (symbol, theme, relationship_type, direct, strength, effect, note) VALUES (?,?,?,?,?,?,?)",
                          [(x.symbol, x.theme, x.relationship, int(x.direct), x.strength, x.effect, x.note) for x in exposures])
