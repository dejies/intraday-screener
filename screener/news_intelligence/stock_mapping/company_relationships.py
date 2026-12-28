"""The company relationship database: company_relationships.json (edit it freely) + the stock list (watchlist.csv).

The file is read again when it changes, checked, and copied to SQLite (company_profiles, company_relationships). A
mistake keeps the last good version and is reported. The stock list stays the only list of companies.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from ...announcements import _compile
from ..processing.classifier import CATEGORIES
from ..processing.entities import CompanyIndex

log = logging.getLogger(__name__)

RELATIONSHIPS = {
    "direct_manufacturer": "Direct manufacturer", "direct_service_provider": "Direct service provider", "supplier": "Supplier",
    "raw_material_supplier": "Raw material supplier", "technology_provider": "Technology provider", "parent": "Parent company",
    "subsidiary": "Subsidiary", "joint_venture": "Joint venture", "industry_beneficiary": "Industry beneficiary",
    "competitor": "Industry competitor", "negatively_affected": "Potentially negatively affected",
    # found in the text, not in the file
    "named": "Named in the news", "customer": "Named in the news (the other side)"}
DIRECT = {"direct_manufacturer", "direct_service_provider", "named"}


@dataclass(frozen=True)
class Exposure:
    symbol: str
    theme: str
    relationship: str
    strength: float
    note: str
    effect: int = 1

    @property
    def direct(self) -> bool:
        return self.relationship in DIRECT


@dataclass(frozen=True)
class Theme:
    id: str
    name: str
    category: str
    price: bool
    glob: bool
    phrases: re.Pattern
    unless: re.Pattern | None
    companies: tuple


class CompanyRelationships:
    def __init__(self, path: Path | None, listing_rows: dict[str, dict], repo=None):
        self.path, self.rows, self.repo = Path(path) if path else None, listing_rows, repo
        self.themes: list[Theme] = []
        self.by_id: dict[str, Theme] = {}
        self.companies: dict[str, dict] = {}
        self.errors: list[str] = []
        self.index = CompanyIndex(listing_rows, {}, set())
        self._stamp = None
        self.version = 0
        self.reload()

    def set_listing(self, rows: dict[str, dict]) -> None:
        self.rows, self._stamp = rows, None

    def reload(self) -> bool:
        """Read the file if it changed. True when a new version is in use."""
        try:
            stamp = self.path.stat().st_mtime_ns if self.path else None
        except OSError as exc:
            self.errors = [f"{self.path.name} can't be read: {exc}"]
            return False
        if stamp is None or stamp == self._stamp:
            return False
        self._stamp = stamp
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            themes, errors = self._parse(data)
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            self.errors = [f"{self.path.name}: {exc}"]
            return False
        self.errors = errors
        if not themes:
            return False
        self.themes, self.by_id = themes, {t.id: t for t in themes}
        self.companies = {str(s).upper(): c for s, c in (data.get("companies") or {}).items() if isinstance(c, dict)}
        self.index = CompanyIndex(self.rows, self.companies, set(data.get("common_names") or ()), data.get("shared_names") or ())
        self.version += 1
        if self.repo is not None:
            self.repo.save_companies({s: c for s, c in self.companies.items() if s in self.rows},
                                     [x for t in themes for x in t.companies])
        return True

    def _parse(self, data: dict) -> tuple[list[Theme], list[str]]:
        out, errors, seen = [], [], set()
        for t in data.get("themes") or []:
            tid = str(t.get("id") or "?")
            try:
                if tid in seen:
                    raise ValueError("the id is used twice")
                if t.get("category") not in CATEGORIES:
                    raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
                cos = []
                for c in t.get("companies") or []:
                    sym, rel, strength = str(c.get("symbol") or "").upper(), c.get("relationship"), float(c.get("strength", .5))
                    if rel not in RELATIONSHIPS or rel in ("named", "customer"):
                        raise ValueError(f"{sym}: unknown relationship {rel!r}")
                    if not 0 < strength <= 1:
                        raise ValueError(f"{sym}: strength must be above 0 and at most 1")
                    if self.rows and sym not in self.rows:
                        errors.append(f"{tid}: {sym} isn't in the stock list (skipped)")
                        continue
                    cos.append(Exposure(sym, tid, rel, strength, str(c.get("note") or ""), -1 if c.get("effect") == -1 else 1))
                out.append(Theme(tid, str(t.get("name") or tid), t["category"], t.get("kind") == "price", bool(t.get("global")),
                                 _compile(t["phrases"], "phrases"), _compile(t.get("unless"), "unless"), tuple(cos)))
                seen.add(tid)
            except (ValueError, KeyError, TypeError) as exc:
                errors.append(f"theme {tid}: {exc} (skipped)")
        return out, errors

    def company(self, sym: str) -> str:
        return (self.rows.get(sym) or {}).get("company") or sym

    def related(self, sym: str) -> list[str]:
        """Listed companies that share a direct business theme with it."""
        return sorted({x.symbol for t in self.themes for x in t.companies if x.direct and x.symbol != sym
                       and any(y.symbol == sym and y.direct for y in t.companies)})
