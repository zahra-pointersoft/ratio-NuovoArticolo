"""Compare extractions with the editors' answers (ratio_articles_dataset.xlsx).

python -m ratio_extractor.evaluate dataset.xlsx samples/ [--no-llm]
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from .logging_setup import configure
from .pipeline import extract

# dataset column -> form field
MAP = {"CODE*": "codice", "TITLE*": "titolo", "SERVICE*": "servizio", "MAGAZINE NUMBER": "numero_rivista",
       "MAGAZINE PAGE NUMBER*": "numero_pagina_rivista", "NUMBER OF ARTICLE PAGES*": "numero_pagine_articolo",
       "SECTOR*": "settore", "THEME*": "tematica", "PUBLICATION DATE*": "data_pubblicazione",
       "AUTHORS": "autori", "KEYWORDS": "parole_chiave", "GOLD KEYWORDS": "parole_chiave_gold",
       "FAMILIES": "famiglie", "PRESENCE OF EXAMPLES": "presenza_di_esempi", "SYNTHESIS": "sintesi",
       "CAPITOLO": "capitolo", "SEZIONE": "sezione"}
LISTS = {"autori", "parole_chiave", "parole_chiave_gold", "famiglie", "presenza_di_esempi"}


def norm(v) -> str:
    v = str(v or "").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", v).strip().casefold()


def to_iso(v) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(v or "").strip())
    return f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}" if m else str(v or "")


def score(field: str, truth, pred) -> float:
    if field in LISTS:
        t = {norm(x) for x in str(truth or "").split(";") if norm(x)}
        p = {norm(x) for x in (pred or [])}
        if not t and not p:
            return 1.0
        return len(t & p) / len(t | p) if t | p else 0.0       # Jaccard overlap
    if field in ("sintesi", "titolo"):                       # long text: similarity 0-1 instead of all-or-nothing
        import difflib
        a, b = norm(truth), norm(pred)
        return 1.0 if a == b else (round(difflib.SequenceMatcher(None, a, b).ratio(), 2) if a and b else 0.0)
    if field == "data_pubblicazione":
        return float(to_iso(truth) == (pred or ""))
    if field in ("numero_rivista", "servizio", "settore", "tematica"):
        from .taxonomy import norm_key                       # "Ratio Azienda n. 11/2026" == "Ratio Azienda 11/2026"
        return float(norm_key(truth or "") == norm_key(pred or ""))
    return float(norm(truth) == norm(pred))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset")
    ap.add_argument("pdf_dir")
    ap.add_argument("--no-llm", action="store_true")
    a = ap.parse_args(argv)
    configure()
    from .taxonomy import refresh_taxonomy
    print("Lists loaded from:", refresh_taxonomy()["_source"])
    ws = load_workbook(a.dataset)["Articles"]
    hdr = [c.value for c in ws[1]]
    rows = [dict(zip(hdr, r)) for r in ws.iter_rows(min_row=2, values_only=True) if r[0]]
    llm = None
    if not a.no_llm:
        from .llm import LLMClient
        llm = LLMClient()
        print(f"LLM: {llm.provider} / {llm.model}")
    totals: dict[str, list[float]] = {f: [] for f in MAP.values()}
    for row in rows:
        pdf = Path(a.pdf_dir, row["PDF FILE*"] or f'{row["CODE*"]}.pdf')
        if not pdf.exists():
            print(f"missing PDF: {pdf}")
            continue
        form = extract(pdf, llm=llm)
        print(f"\n== {row['CODE*']}")
        for col, f in MAP.items():
            if col not in row:
                continue
            if f in ("capitolo", "sezione") and not row.get(col) and not getattr(form, f):
                continue
            s = score(f, row.get(col), getattr(form, f))
            totals[f].append(s)
            if s < 1:
                print(f"  {f:24} {s:4.2f}  truth={str(row.get(col))[:70]!r}  got={str(getattr(form, f))[:70]!r}")
    print("\nField accuracy (1.00 = identical to the editors):")
    for f, v in totals.items():
        if v:
            print(f"  {f:24} {sum(v) / len(v):.2f}")


if __name__ == "__main__":
    main()
