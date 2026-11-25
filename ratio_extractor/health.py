"""Health checks.

    GET /health          liveness: the process answers (no external calls, for the load balancer)
    GET /health/ready    readiness: database, LLM provider, dropdown lists, data files, with timings
    python -m ratio_extractor --health

Status per check: ok | degraded | down.  Overall:
    ok        everything works
    degraded  extraction still works but with limits (e.g. DB down -> last saved lists; LLM down -> rules only)
    down      extraction cannot run (data files missing, or no lists at all)
/health/ready answers HTTP 200 for ok/degraded and 503 for down.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .config import DATA_DIR, VERSION, llm_settings

_LLM_CACHE: dict = {"at": 0.0, "result": None}
LLM_CHECK_TTL = 60          # seconds: don't spend provider quota on every probe


def _timed(fn):
    t0 = time.monotonic()
    try:
        out = fn()
    except Exception as e:                                         # a check never raises
        out = {"status": "down", "error": f"{type(e).__name__}: {str(e)[:200]}"}
    out["duration_ms"] = int((time.monotonic() - t0) * 1000)
    return out


def check_database() -> dict:
    from .db import connect, db_configured
    if not db_configured():
        return {"status": "degraded", "detail": "DB_HOST not set: using saved lists"}
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        cur.execute("SELECT COUNT(*) FROM tblsottoservizi")
        n = cur.fetchone()[0]
    finally:
        conn.close()
    return {"status": "ok", "detail": f"connected, {n} services"}


def check_llm(force: bool = False) -> dict:
    now = time.time()
    if not force and _LLM_CACHE["result"] and now - _LLM_CACHE["at"] < LLM_CHECK_TTL:
        return {**_LLM_CACHE["result"], "cached": True}
    s = llm_settings()
    if not s.api_key:
        res = {"status": "degraded", "provider": s.provider, "detail": "no API key: rules only"}
    else:
        from .llm import LLMClient
        client = LLMClient()
        models = client.list_models()
        wanted = [m for m in (s.model, s.fallback_model) if m]
        missing = [m for m in wanted if m not in models and f"models/{m}" not in models]
        res = {"status": "ok" if not missing else ("degraded" if len(missing) < len(wanted) else "down"),
               "provider": s.provider, "model": s.model, "fallback_model": s.fallback_model,
               "detail": f"model not available: {missing}" if missing else "models available"}
    _LLM_CACHE.update(at=now, result=res)
    return res


def check_lists() -> dict:
    from .taxonomy import load_taxonomy
    tax = load_taxonomy()
    counts = {k: len(v) for k, v in tax.items() if isinstance(v, list)}
    cache = Path(DATA_DIR, "taxonomy_cache.json")
    age_h = round((time.time() - cache.stat().st_mtime) / 3600, 1) if cache.exists() else None
    empty = [k for k in ("service", "families", "gold_keywords", "keywords") if not counts.get(k)]
    status = "ok" if tax.get("_source") == "database" and not empty else "degraded"
    if not any(counts.values()):
        status = "down"
    return {"status": status, "source": tax.get("_source"), "cache_age_hours": age_h,
            "empty_lists": empty, "counts": counts}


def check_files() -> dict:
    need = ["taxonomy.json", "service_map.json", "examples.json", "db_tables.json"]
    missing = [f for f in need if not Path(DATA_DIR, f).exists()]
    bad = []
    for f in need:
        if f not in missing:
            try:
                json.loads(Path(DATA_DIR, f).read_text(encoding="utf-8"))
            except ValueError:
                bad.append(f)
    return {"status": "down" if missing or bad else "ok", "missing": missing, "invalid_json": bad}


def readiness(force_llm: bool = False) -> dict:
    checks = {"files": _timed(check_files), "database": _timed(check_database),
              "lists": _timed(check_lists), "llm": _timed(lambda: check_llm(force_llm))}
    states = [c["status"] for c in checks.values()]
    critical_down = checks["files"]["status"] == "down" or checks["lists"]["status"] == "down"
    overall = "down" if critical_down else ("ok" if all(s == "ok" for s in states) else "degraded")
    return {"status": overall, "version": VERSION, "checks": checks}
