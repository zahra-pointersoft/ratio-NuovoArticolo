"""Allowed dropdown values + fuzzy matching, so we never send a value the form doesn't have."""
from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz, process

from .config import DATA_DIR


log = logging.getLogger(__name__)
_CURRENT: dict | None = None


def _static(data_dir) -> dict:
    raw = json.loads(Path(data_dir, "taxonomy.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def refresh_taxonomy(data_dir: str | Path = DATA_DIR) -> dict:
    """Called at the start of every run: database first, then the last cache, then taxonomy.json."""
    global _CURRENT
    from .db import db_configured, load_from_db

    tax = _static(data_dir)                       # lists that have no table (e.g. tematica) stay here
    tax["_ids"], tax["_source"] = {}, "taxonomy.json"
    cache = Path(data_dir, "taxonomy_cache.json")
    if db_configured():
        try:
            db_tax, _ = load_from_db()
            for k, v in db_tax.items():
                if k == "_ids":
                    tax["_ids"].update(v)
                elif v:
                    tax[k] = v
            tax["_source"] = "database"
            cache.write_text(json.dumps(tax, ensure_ascii=False, indent=1), encoding="utf-8")
            log.info("Lists loaded from the database: %s",
                     {k: len(v) for k, v in tax.items() if isinstance(v, list)})
        except Exception as e:
            log.error("Database not reachable (%s); using the last saved lists", e)
            if cache.exists():
                tax = json.loads(cache.read_text(encoding="utf-8"))
                tax["_source"] = "cache"
    elif cache.exists():
        tax = json.loads(cache.read_text(encoding="utf-8"))
        tax["_source"] = "cache"
    _CURRENT = tax
    return tax


def load_taxonomy(data_dir: str | Path = DATA_DIR) -> dict:
    """Lists for the current run (loads them if refresh_taxonomy() was not called yet)."""
    return _CURRENT if _CURRENT is not None else refresh_taxonomy(data_dir)


def options_with_aliases(tax: dict, key: str) -> list[str]:
    return list(tax.get(key, [])) + list((tax.get("_aliases") or {}).get(key, {}))


def canonical(tax: dict, key: str, name: str | None) -> str | None:
    """Alias (e.g. 'RatioLAVORO') -> the display name with the same id ('Ratio Lavoro')."""
    if not name:
        return name
    ids = tax.get("_ids", {}).get(key) or {}
    i = ids.get(name)
    if i is None or name in tax.get(key, []):
        return name
    return next((n for n in tax.get(key, []) if ids.get(n) == i), name)


def id_of(tax: dict, key: str, name: str | None):
    """Database id of a value, or None if unknown / new."""
    return (tax.get("_ids", {}).get(key) or {}).get(name) if name else None


@lru_cache
def load_service_map(data_dir: str | Path = DATA_DIR) -> dict[str, dict]:
    raw = json.loads(Path(data_dir, "service_map.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _key(s: str) -> str:
    return re.sub(r"\s+", "", s).upper()


def map_service(magazine_raw: str | None) -> dict | None:
    """'RATIOLavoro' / 'RATIO AZIENDA' -> service_map entry."""
    if not magazine_raw:
        return None
    return load_service_map().get(_key(magazine_raw))


def norm_key(s: str) -> str:
    """Comparison key: 'Revisori & Sindaci n. 11/2026' == 'Revisori e Sindaci 11/2026', 'RatioLAVORO' == 'Ratio Lavoro'."""
    s = str(s).casefold().replace("&", " e ").replace("’", "'")
    s = re.sub(r"\bn\.?\s*(?=\d)", "", s)                 # "n. 11/2026" -> "11/2026"
    return re.sub(r"[\W_]+", "", s)                       # drop spaces and punctuation


def match_one(value: str | None, options: list[str], cutoff: float = 85) -> tuple[str | None, float]:
    """Return (value as written in the list, score 0-1). With no options there is nothing to check against.

    Strict on purpose: exact -> same normalised key -> whole-string similarity >= cutoff.
    (No partial matching: 'Ratio' must never match 'RATIO-AI - Intelligenza artificiale'.)"""
    if not value:
        return None, 0.0
    if not options:
        return value, 0.0
    for o in options:
        if o.casefold() == value.casefold():
            return o, 1.0
    key = norm_key(value)
    keys = {norm_key(o): o for o in options}
    if key in keys:
        return keys[key], 0.99
    digits = re.findall(r"\d+", key)                       # numbers (issue, year) must be identical
    pool = [k for k in keys if re.findall(r"\d+", k) == digits]
    best = process.extractOne(key, pool, scorer=fuzz.ratio) if pool else None
    if best and best[1] >= cutoff:
        return keys[best[0]], best[1] / 100
    return None, (best[1] / 100 if best else 0.0)


def match_many(values: list[str], options: list[str], cutoff: float = 85) -> tuple[list[str], list[str]]:
    """Map each value to an allowed option. Returns (kept, rejected)."""
    kept, rejected = [], []
    for v in values:
        m, _ = match_one(v, options, cutoff)
        if m and m not in kept:
            kept.append(m)
        elif not m:
            rejected.append(v)
    return kept, rejected
