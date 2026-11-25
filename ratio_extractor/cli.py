"""Command line:  python -m ratio_extractor samples/ --out results.xlsx [--no-llm]"""
from __future__ import annotations

import argparse
import json
import os
import logging
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill

from .config import REVIEW_THRESHOLD
from .logging_setup import configure, event
from .pipeline import extract_articolo
from .schema import ArticleForm
from .taxonomy import refresh_taxonomy


def db_check() -> None:
    from .db import db_configured, load_from_db
    if not db_configured():
        print("DB_HOST is not set. Put DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME in .env")
        return
    _, report = load_from_db()
    for key, info in report.items():
        print(f"\n[{key}]  table: {info.get('table')}")
        if "error" in info:
            print(f"   ERROR: {info['error']}")
            continue
        for k in ("columns", "id_column", "name_columns", "category", "rows", "sample"):
            if k in info:
                print(f"   {k:13} {info[k]}")
    print("\nIf a name column is wrong, set it in data/db_tables.json.")

log = logging.getLogger("ratio_extractor.cli")

COLUMNS = [  # same order and labels as the back-office form
    ("codice", "Codice"), ("file_pdf", "File PDF"), ("titolo", "Titolo"), ("servizio", "Servizio"),
    ("numero_rivista", "Numero rivista"), ("capitolo", "Capitolo"), ("sezione", "Sezione"),
    ("numero_pagina_rivista", "Numero pagina rivista"),
    ("numero_pagine_articolo", "Numero pagine articolo"), ("settore", "Settore"), ("tematica", "Tematica"),
    ("data_pubblicazione", "Data pubblicazione"), ("autori", "Autori"),
    ("totale_euro_articolo", "Totale € articolo"), ("parole_chiave", "Parole chiave"),
    ("parole_chiave_gold", "Parole chiave Gold"), ("articoli_correlati", "Articoli correlati"),
    ("formulari", "Formulari"), ("famiglie", "Famiglie"), ("presenza_di_esempi", "Presenza di esempi"),
    ("video_allegati", "Video allegati"), ("sintesi", "Sintesi"), ("note", "Note"),
    ("testo_per_ricerca", "Testo per ricerca"), ("testo_intero_per_ricerca", "Testo intero per ricerca"),
]


def write_xlsx(results: list[ArticleForm], path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Estrazioni"
    head, yellow, grey = PatternFill("solid", fgColor="1F3864"), PatternFill("solid", fgColor="FFF2A8"), PatternFill("solid", fgColor="E7E6E6")
    for i, (_, label) in enumerate(COLUMNS, 1):
        c = ws.cell(1, i, label)
        c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF", size=10), head
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[c.column_letter].width = 60 if label.startswith(("Sintesi", "Testo")) else 18
    for r, form in enumerate(results, 2):
        for i, (key, _) in enumerate(COLUMNS, 1):
            v = getattr(form, key)
            if isinstance(v, list):
                v = " ; ".join(map(str, v))
            if key == "testo_intero_per_ricerca" and v:
                v = v[:32000]                                    # Excel cell limit
            c = ws.cell(r, i, v)
            c.font = Font(name="Arial", size=10)
            c.alignment = Alignment(vertical="top", wrap_text=key in ("titolo", "sintesi", "parole_chiave"))
            m = form.meta.get(key)
            if m:
                if m.source == "default":
                    c.fill = grey
                elif m.confidence < REVIEW_THRESHOLD:
                    c.fill = yellow
                c.comment = Comment(f"source: {m.source}, confidence {m.confidence:.2f}" + (f"\n{m.note}" if m.note else ""), "extractor")
    ws.freeze_panes = "D2"
    legend = wb.create_sheet("Legenda")
    for i, t in enumerate(["White = read from the PDF with high confidence.",
                           f"Yellow = confidence below {REVIEW_THRESHOLD}: check before saving (LLM output is always yellow).",
                           "Grey = default value (not in the PDF): the editor decides.",
                           "Hover a cell to see where the value came from."], 1):
        legend.cell(i, 1, t).font = Font(name="Arial", size=10)
    legend.column_dimensions["A"].width = 90
    wb.save(path)


def main(argv: list[str] | None = None) -> None:
    """python -m ratio_extractor [articolo] <pdf|folder>...        (extract articolo, the default)
       python -m ratio_extractor articolo-quotidiano <docx>...      (extract articolo quotidiano)
       python -m ratio_extractor --health | --list-models | --db-check"""
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("articolo-quotidiano", "quotidiano"):
        from .articolo_quotidiano import main as quotidiano_main
        configure()
        return quotidiano_main(argv[1:])
    if argv and argv[0] == "articolo":
        argv = argv[1:]

    ap = argparse.ArgumentParser(prog="ratio_extractor",
                                 description="extract articolo: Ratio article PDFs -> back-office form. "
                                             "Use 'articolo-quotidiano <docx>' for Word articles.")
    ap.add_argument("inputs", nargs="*", help="PDF files or folders")
    ap.add_argument("--out", default="results.xlsx", help=".xlsx or .json")
    ap.add_argument("--no-llm", action="store_true", help="rules only, no AI calls")
    ap.add_argument("--provider", choices=["groq", "openai", "gemini"], help="override LLM_PROVIDER")
    ap.add_argument("--model", help="override LLM_MODEL")
    ap.add_argument("--health", action="store_true", help="check database, LLM provider, lists and data files")
    ap.add_argument("--list-models", action="store_true", help="show the models your API key can use")
    ap.add_argument("--db-check", action="store_true", help="test the database and show what each table gives")
    ap.add_argument("-v", "--verbose", action="store_true", help="DEBUG logging")
    a = ap.parse_args(argv)
    if a.provider:
        os.environ["LLM_PROVIDER"] = a.provider
    configure(level="DEBUG" if a.verbose else None)

    if a.health:
        from .health import readiness
        report = readiness(force_llm=True)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(0 if report["status"] != "down" else 1)
    if a.db_check:
        db_check()
        return
    if a.list_models:
        from .llm import LLMClient
        c = LLMClient(model=a.model)
        print(f"# {c.provider}\n" + "\n".join(c.list_models()))
        return
    if not a.inputs:
        ap.error("give at least one PDF or folder")
    tax = refresh_taxonomy()                       # every run starts from the database
    print(f"Lists loaded from: {tax['_source']}")
    pdfs: list[Path] = []
    for i in map(Path, a.inputs):
        if i.is_dir():
            pdfs += sorted(i.glob("*.pdf"))
        elif i.is_file() and i.suffix.lower() == ".pdf":
            pdfs.append(i)
        else:
            print(f"SKIPPED '{i}': not a PDF file or folder (check the command for stray spaces or '-')")
    if not pdfs:
        ap.error("no PDF files found")
    llm = None
    if not a.no_llm:
        from .llm import LLMClient
        llm = LLMClient(model=a.model)
        print(f"LLM: {llm.provider} / {llm.model}")

    results, failed = [], []
    for p in pdfs:
        try:
            form = extract_articolo(p, llm=llm)
        except Exception as e:                       # one bad PDF must not lose the others
            event(log, "extract articolo failed", logging.ERROR, file=p.name, error=str(e)[:300])
            print(f"{p.name:22} FAILED: {e}")
            failed.append(p.name)
            continue
        results.append(form)
        print(f"{p.name:22} {form.servizio or '?':22} {form.numero_rivista or '?':24} "
              f"to review: {', '.join(form.needs_review(REVIEW_THRESHOLD)) or '-'}")
    out = Path(a.out)
    if out.suffix == ".json":
        out.write_text(json.dumps([{"form": f.to_form_json(), "ids": f.ids,
                                    "meta": {k: m.model_dump() for k, m in f.meta.items()}}
                                   for f in results], ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        write_xlsx(results, out)
    print(f"\n{len(results)} article(s) -> {out}" + (f"   ({len(failed)} failed: {', '.join(failed)})" if failed else ""))


if __name__ == "__main__":
    main()
