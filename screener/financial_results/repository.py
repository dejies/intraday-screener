"""SQL for the quarterly results. Times are stored in UTC and handed over in IST."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

IST = timedelta(hours=5, minutes=30)
FMT = "%Y-%m-%dT%H:%M:%SZ"


def utc(t: datetime | None) -> str | None:
    return (t - IST).strftime(FMT) if t else None


def ist(x: str | None) -> datetime | None:
    return datetime.strptime(x, FMT) + IST if x else None


def _plain(p: dict | None) -> dict | None:
    return p and {k: v.isoformat() if isinstance(v, date) else v for k, v in p.items()}


def _back(p: dict | None) -> dict | None:
    return p and {**p, "start": date.fromisoformat(p["start"]), "end": date.fromisoformat(p["end"])}


class ResultsRepository:
    def __init__(self, store):
        self.store = store

    def load(self) -> list[dict]:
        with self.store._lock:
            rows = self.store.conn.execute("SELECT * FROM financial_results ORDER BY published_utc").fetchall()
        out = []
        for r in rows:
            d = json.loads(r["data"])
            out.append({"link": r["link"], "symbol": r["symbol"], "company": r["company"], "nature": r["nature"], "end": date.fromisoformat(r["period_end"]), "months": r["months"],
                        "audited": None if r["audited"] is None else bool(r["audited"]), "published": ist(r["published_utc"]), "time_known": bool(r["time_known"]), "fetched": ist(r["fetched_utc"]),
                        "revision": bool(r["revision"]), "note": r["note"] or "", "rounding": r["rounding"], "format": r["format"], "bank": d.get("bank", False), "board_date": date.fromisoformat(d["board_date"]) if d.get("board_date") else None,
                        "quarter": _back(d["quarter"]), "ytd": _back(d.get("ytd"))})
        return out

    def save(self, f: dict) -> None:
        data = json.dumps({"quarter": _plain(f["quarter"]), "ytd": _plain(f["ytd"]), "bank": f["bank"], "board_date": f["board_date"].isoformat() if f.get("board_date") else None})
        with self.store._lock, self.store.conn as c:
            c.execute("INSERT OR IGNORE INTO financial_results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f["link"], f["symbol"], f["company"], f["nature"], f["end"].isoformat(), f["months"], None if f["audited"] is None else int(f["audited"]), utc(f["published"]),
                       int(f["time_known"]), utc(f["fetched"]), int(f["revision"]), f["note"], f["rounding"], f["format"], data))
            c.execute("UPDATE financial_queue SET status = 'done', error = NULL WHERE link = ?", (f["link"],))

    def queue(self, items: list[dict], now: datetime) -> int:
        """Add filings that are neither read nor waiting yet; returns how many were new."""
        with self.store._lock, self.store.conn as c:
            n = c.total_changes
            c.executemany("INSERT OR IGNORE INTO financial_queue (link, published_utc, revision, note, added_utc) SELECT ?, ?, ?, ?, ? "
                          "WHERE NOT EXISTS (SELECT 1 FROM financial_results WHERE link = ?)",
                          [(i["link"], utc(i.get("published")), int(i.get("revision", False)), i.get("note", ""), utc(now), i["link"]) for i in items])
            return c.total_changes - n

    def waiting(self, limit: int = 1) -> list[dict]:
        with self.store._lock:
            rows = self.store.conn.execute("SELECT * FROM financial_queue WHERE status = 'waiting' ORDER BY tries, published_utc DESC LIMIT ?", (limit,)).fetchall()
        return [{"link": r["link"], "published": ist(r["published_utc"]), "revision": bool(r["revision"]), "note": r["note"], "tries": r["tries"]} for r in rows]

    def failed(self, link: str, error: str, final: bool) -> None:
        with self.store._lock, self.store.conn as c:
            c.execute("UPDATE financial_queue SET tries = tries + 1, error = ?, status = ? WHERE link = ?", (error[:300], "failed" if final else "waiting", link))

    def counts(self) -> dict[str, int]:
        with self.store._lock:
            return {r[0]: r[1] for r in self.store.conn.execute("SELECT CASE WHEN error LIKE '%not in the stock list%' THEN 'unlisted' ELSE status END, COUNT(*) FROM financial_queue GROUP BY 1")}
