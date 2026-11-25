"""PDF -> filled form. Code first, LLM only for what the PDF doesn't state."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from .llm import SYSTEM_PROMPT, LLMClient, build_user_prompt, load_examples
from .logging_setup import event
from .pdf_parser import ParsedArticle, parse_pdf
from .schema import ArticleForm
from .taxonomy import canonical, id_of, load_taxonomy, map_service, match_many, match_one, options_with_aliases

log = logging.getLogger(__name__)


# Services whose unsigned articles are credited to the editorial staff (as the editors do in tblautori).
DEFAULT_AUTHOR = {"Ratio Azienda": "Ratio Azienda Redazione"}


def extract_articolo(pdf_path: str | Path, llm: LLMClient | None = None, overrides: dict | None = None) -> ArticleForm:
    """Service "extract articolo": PDF -> back-office form. Pass llm=None for rules only (no AI calls)."""
    import time
    t0 = time.monotonic()
    if llm is not None:
        llm.last_usage = {}
    form = _extract(pdf_path, llm, overrides)
    usage = getattr(llm, "last_usage", {}) or {}
    sources: dict[str, int] = {}
    for k, m in form.meta.items():
        if not k.startswith("_"):
            sources[m.source] = sources.get(m.source, 0) + 1
    event(log, "articolo extracted", file=Path(pdf_path).name, code=form.codice, template=form.meta.get(
          "_template").note if "_template" in form.meta else None, service=form.servizio,
          to_review=len(form.needs_review()), review_fields=",".join(form.needs_review()),
          sources=sources, llm_model=usage.get("model"), llm_ms=usage.get("duration_ms"),
          llm_tokens=(usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0) or None,
          duration_ms=int((time.monotonic() - t0) * 1000))
    form.meta.pop("_template", None)
    return form


extract = extract_articolo            # old name


def _extract(pdf_path: str | Path, llm, overrides: dict | None = None) -> ArticleForm:
    art = parse_pdf(pdf_path)
    tax = load_taxonomy()
    form = ArticleForm()
    form.meta["_template"] = _info(art.template)
    if art.template == "R":
        return _rassegna(form, art, tax, pdf_path, overrides, llm)

    # ---------- identity: footer + file ----------
    form.set("file_pdf", Path(pdf_path).name, "pdf", 1.0)
    form.set("codice", art.code, "pdf", 0.98 if art.magazine_raw else 0.6,
             "" if art.magazine_raw else "from file name")
    svc = map_service(art.magazine_raw)
    if svc:
        conf = 0.97 if svc.get("confirmed") else 0.6
        note = "" if svc.get("confirmed") else f"footer '{art.magazine_raw}' -> service not yet confirmed (data/service_map.json)"
        service, s_score = match_one(svc.get("db_service") or svc["service"], options_with_aliases(tax, "service"), cutoff=92)
        service = canonical(tax, "service", service)
        if service and id_of(tax, "service", service) is not None:
            conf, note = max(conf, 0.95), "found in tblsottoservizi"      # DB confirms the footer mapping
        elif tax.get("service") and not service:
            conf, note = 0.5, (note + "; " if note else "") + f"'{svc['service']}' not found in tblsottoservizi"
        form.set("servizio", service or svc["service"], "pdf", conf, note)
        if art.issue:
            num = f'{svc["magazine_prefix"]} {art.issue}'
            _set_issue(form, tax, service, num, art.issue, conf, note)
    else:
        form.set("servizio", None, "missing", 0.0, f"unknown magazine '{art.magazine_raw}'")
    form.set("numero_pagina_rivista", art.first_page_number, "pdf", 0.95 if art.first_page_number else 0.0)
    form.set("numero_pagine_articolo", art.page_count, "pdf", 0.9)
    form.set("data_pubblicazione", art.date_iso, "pdf" if art.date_iso else "missing",
             0.9 if art.date_iso else 0.0,
             "'Aggiornato al' date in the footer" if art.date_iso else "no date printed (Ratio in Tasca): editor sets it")

    # ---------- content printed in the PDF ----------
    if art.title:
        if art.template == "C":
            form.set("titolo", art.title, "pdf", 0.95, "kept in capitals, as the editors do for Ratio in Tasca")
        else:
            form.set("titolo", art.title, "pdf", 0.9, "as printed")
    if art.capitolo:
        form.set("capitolo", art.capitolo, "pdf", 0.9, "page-1 header")
    if art.sezione:
        form.set("sezione", art.sezione, "pdf", 0.9, "chapter tab at the top")
    _set_theme_sector(form, art, svc, tax)
    if art.keywords:
        form.set("parole_chiave", art.keywords, "pdf", 0.9, "PAROLE CHIAVE box")
    if art.synthesis:
        form.set("sintesi", art.synthesis, "pdf", 0.9,
                 "subtitle" if art.template == "A" else "intro paragraph")
    if art.authors:
        a, sc = match_one(art.authors[0], tax.get("authors", []), cutoff=90)
        form.set("autori", [a or art.authors[0]], "pdf", 0.85 if a else 0.7,
                 "" if a else "author not in the known list: may need to be created")
    elif form.servizio in DEFAULT_AUTHOR:
        name = DEFAULT_AUTHOR[form.servizio]
        known, _ = match_one(name, tax.get("authors", []), cutoff=95)
        form.set("autori", [known or name], "default", 0.6,
                 f"no author printed: editors use '{name}' for {form.servizio}")

    # ---------- LLM: classification fields + anything the rules could not find ----------
    _run_llm(form, art, llm, tax)

    _finish(form, art, tax, overrides)
    for w in art.warnings:
        event(log, "pdf warning", logging.WARNING, file=Path(pdf_path).name, warning=w)
    return form


RASSEGNA_SINTESI = "Sintesi dei principali aggiornamenti rispetto all'ultima versione stampata del volume"


def _rassegna(form: ArticleForm, art: ParsedArticle, tax: dict, pdf_path, overrides, llm=None) -> ArticleForm:
    """'Rassegna aggiornamenti' pages: every field follows a fixed rule, no LLM needed."""
    import re
    svc, _ = match_one(art.rassegna_service, tax.get("service", []), cutoff=90)
    svc = svc or art.rassegna_service
    year = (re.search(r"(20\d\d)", Path(pdf_path).stem) or re.search(r"(20\d\d)", art.date_iso or "") or [None, None])[1]
    short = re.sub(r"^Ratio in Tasca\s+", "", svc, flags=re.I)
    form.set("file_pdf", Path(pdf_path).name, "pdf", 1.0)
    form.set("codice", art.code, "pdf", 0.95, "file name")
    form.set("titolo", art.title, "derived", 0.85, "fixed title for update digests")
    form.set("servizio", svc, "pdf", 0.95, "page heading 'Rassegna aggiornamenti: …'")
    form.set("settore", svc, "derived", 0.9, "same as service")
    if year:
        form.set("numero_rivista", f"{svc} 1/{year}", "derived", 0.85, "yearly edition")
    form.set("capitolo", f"Rassegna aggiornamenti {short}", "derived", 0.9)
    form.set("sezione", "Rassegna aggiornamenti", "derived", 0.95)
    form.set("tematica", "Aggiornamento", "derived", 0.95)
    form.set("numero_pagina_rivista", 0, "derived", 0.95, "not a magazine page")
    form.set("numero_pagine_articolo", 0, "derived", 0.95)
    form.set("data_pubblicazione", art.date_iso, "pdf", 0.4,
             "'Aggiornata al' date; in the sample the editor used a different date: check")
    form.set("sintesi", RASSEGNA_SINTESI, "derived", 0.95, "fixed text")
    for f in ("parole_chiave", "parole_chiave_gold", "famiglie", "presenza_di_esempi"):
        form.set(f, [], "derived", 0.9, "left empty by the editors for update digests")
    _run_llm(form, art, llm, tax, always=[])        # only if a rule-based field came out empty
    _finish(form, art, tax, overrides)
    return form


def _set_issue(form: ArticleForm, tax: dict, service: str | None, num: str, issue: str, conf: float, note: str) -> None:
    """Numero rivista: exact DB lookup (service id + numero + anno), else match the newest 100 by name."""
    from .db import db_configured, find_issue
    if "/" in issue:
        numero, anno = issue.split("/")
    else:                                                    # monthly issue: "novembre 2026"
        mesi = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
                "settembre", "ottobre", "novembre", "dicembre"]
        month, anno = issue.split()
        numero = str(mesi.index(month) + 1) if month in mesi else month
    sid = id_of(tax, "service", service)
    if sid is not None and db_configured():
        try:
            hit = find_issue(sid, numero, anno)
        except Exception as e:
            log.warning("issue lookup failed: %s", e)
            hit = None
        if hit:
            form.set("numero_rivista", num, "pdf", max(conf, 0.95), f"found in tblpubblicazioni: {hit[1]!r}")
            form.ids["_numero_rivista_db"] = hit[0]
            return
        note = (note + "; " if note else "") + f"no issue {issue} for this service in tblpubblicazioni"
    m, _ = match_one(num, tax.get("magazine_numbers", []), cutoff=95)
    if m:
        form.set("numero_rivista", num, "pdf", conf, f"tblpubblicazioni: {m!r}")
        form.ids["_numero_rivista_db"] = id_of(tax, "magazine_numbers", m)
    else:
        form.set("numero_rivista", num, "pdf", min(conf, 0.7), note or "issue not found in tblpubblicazioni")


def strip_signs(text: str | None) -> str:
    """Search fields: letters, digits and single spaces only (no punctuation or symbols)."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", text)).strip()


# form field -> taxonomy key (for value checking and database ids)
ID_FIELDS = {"servizio": "service", "settore": "sector", "autori": "authors", "parole_chiave": "keywords",
             "parole_chiave_gold": "gold_keywords", "famiglie": "families",
             "presenza_di_esempi": "presence_of_examples", "numero_rivista": "magazine_numbers"}


def _finish(form: ArticleForm, art: ParsedArticle, tax: dict, overrides: dict | None) -> None:
    """Common last steps: DB keyword matching, search texts, ids, manual overrides."""
    _match_keywords(form, tax)
    parts = [form.sintesi or ""] + list(form.parole_chiave) + list(form.parole_chiave_gold)
    form.set("testo_per_ricerca", strip_signs(" ".join(p for p in parts if p)), "derived", 0.9,
             "Sintesi + Parole chiave + Parole chiave Gold, without punctuation")
    form.set("testo_intero_per_ricerca", strip_signs(art.full_text), "derived", 0.85,
             "full PDF text without punctuation")
    for k, v in (overrides or {}).items():
        form.set(k, v, "default", 1.0, "set by user")
    _attach_ids(form, tax)


def _match_keywords(form: ArticleForm, tax: dict) -> None:
    """Use the spelling of tblkeyword when the keyword already exists; flag new ones."""
    known = tax.get("keywords", [])
    if not known or not form.parole_chiave:
        return
    out, new = [], []
    for k in form.parole_chiave:
        m, _ = match_one(k, known, cutoff=95)
        out.append(m or k)
        if not m:
            new.append(k)
    m = form.meta.get("parole_chiave")
    note = (m.note + "; " if m and m.note else "") + (f"new keywords (not in tblkeyword): {new}" if new else "")
    form.set("parole_chiave", list(dict.fromkeys(out)), m.source if m else "pdf",
             min(m.confidence if m else 0.9, 0.7 if new else 1.0), note)


def _attach_ids(form: ArticleForm, tax: dict) -> None:
    issue_id = form.ids.pop("_numero_rivista_db", None)
    for field_, key in ID_FIELDS.items():
        if field_ == "numero_rivista":
            form.ids[field_] = issue_id
            continue
        v = getattr(form, field_)
        if isinstance(v, list):
            form.ids[field_] = [id_of(tax, key, x) for x in v]
        elif v:
            form.ids[field_] = id_of(tax, key, v)


def _info(template: str):
    from .schema import FieldInfo
    return FieldInfo(source="derived", confidence=1.0, note=template)


def _missing(note: str):
    from .schema import FieldInfo
    return FieldInfo(source="missing", confidence=0.0, note=note)


def _set_theme_sector(form: ArticleForm, art: ParsedArticle, svc: dict | None, tax: dict) -> None:
    if art.theme_raw:
        raw = art.theme_raw                                        # as printed; list spelling if found
        m, sc = match_one(raw, tax.get("theme", []), cutoff=90)
        form.set("tematica", m or raw, "pdf", 0.95 if m else 0.75,
                 "" if m else "not in the theme list loaded for this service: check")
    sector = (svc or {}).get("sector") or art.sector_raw
    if sector:
        m, _ = match_one(sector, tax.get("sector", []), cutoff=95)
        src_note = "same as service (Ratio Azienda rule)" if (svc or {}).get("sector") else "page-1 header label"
        form.set("settore", m or sector, "pdf", 0.9 if m or (svc or {}).get("sector") else 0.75, src_note)


# ======================================================================================
# LLM step
# ======================================================================================
ALWAYS_LLM = ["parole_chiave_gold", "famiglie", "presenza_di_esempi"]   # never printed in the PDF

# Fields the rules normally read from the PDF. If one comes out empty, the LLM tries to
# find it in the text. Editor-only fields (Totale €, checkboxes, Ubiquità, Formulari,
# Video, Articoli correlati, Note) are never sent: they are not in the PDF.
FALLBACK_FIELDS = ["codice", "titolo", "servizio", "numero_rivista", "numero_pagina_rivista",
                   "data_pubblicazione", "settore", "tematica", "autori", "parole_chiave", "sintesi"]
BOOK_FIELDS = ["capitolo", "sezione"]                                     # Ratio in Tasca only

# Facts the LLM could invent: kept only if they can be found in the PDF text.
GROUNDED = {"codice", "titolo", "numero_rivista", "numero_pagina_rivista", "data_pubblicazione", "autori"}


def _empty(v) -> bool:
    return v is None or v == "" or v == [] or v == 0 and not isinstance(v, bool)


def _run_llm(form: ArticleForm, art: ParsedArticle, llm, tax: dict, always: list[str] | None = None) -> None:
    always = ALWAYS_LLM if always is None else always
    candidates = FALLBACK_FIELDS + (BOOK_FIELDS if art.template == "C" else [])
    # empty AND not deliberately set by a rule (e.g. Rassegna keeps keywords empty on purpose)
    missing = [f for f in candidates if _empty(getattr(form, f))
               and (f not in form.meta or form.meta[f].source == "missing")]
    wanted = list(always) + missing
    if not wanted:
        return
    if llm is None:
        for w in wanted:
            form.meta[w] = _missing("not found by the rules; LLM disabled" if w in missing else "LLM disabled")
        return
    _fill_with_llm(form, art, llm, wanted, tax)


def _norm(s: str) -> str:
    import re
    return re.sub(r"\s+", " ", str(s)).casefold()


def _grounded(field_: str, value, art: ParsedArticle) -> bool:
    """True if the value can be found in the PDF (header, footer or body)."""
    import re
    hay = _norm(art.full_text + "\n" + art.margin_text + "\n" + Path(art.path).stem)
    if field_ == "autori":
        return all(t.casefold() in hay for t in re.findall(r"[\wÀ-ÿ']{3,}", value))
    if field_ == "data_pubblicazione":
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(value))
        if not m:
            return False
        y, mo, d = m.groups()
        variants = {f"{int(d)}.{int(mo)}.{y}", f"{d}.{mo}.{y}", f"{int(d)}/{int(mo)}/{y}", f"{d}/{mo}/{y}"}
        return any(v in hay for v in variants)
    if field_ == "numero_pagina_rivista":
        return re.search(rf"(?<!\d){int(value)}(?!\d)", art.margin_text) is not None
    if field_ == "numero_rivista":
        m = re.search(r"(\d{1,2})/(\d{4})", str(value))
        return bool(m) and re.search(rf"{int(m[1])}\s*/\s*{m[2]}|{m[2]}", art.margin_text) is not None
    if field_ == "titolo":
        words = re.findall(r"[\wÀ-ÿ]{4,}", str(value).casefold())
        return bool(words) and sum(w in hay for w in words) / len(words) >= 0.8
    return _norm(value) in hay                                    # codice


# form field -> list in the taxonomy (the database table it comes from)
TABLE_OF = {"parole_chiave": "keywords", "parole_chiave_gold": "gold_keywords", "famiglie": "families",
            "presenza_di_esempi": "presence_of_examples", "servizio": "service", "settore": "sector",
            "autori": "authors", "numero_rivista": "magazine_numbers", "tematica": "theme"}
TABLE_NAME = {"keywords": "tblkeyword", "gold_keywords": "tblgoldkeyword", "families": "tblcatalogazione",
              "presence_of_examples": "tblcatalogazione", "service": "tblsottoservizi", "sector": "tblsettori",
              "authors": "tblautori", "magazine_numbers": "tblpubblicazioni", "theme": "theme list"}


def keyword_candidates(text: str, keywords: list[str], limit: int = 40) -> list[str]:
    """tblkeyword entries that literally appear in the article, most frequent / most specific first."""
    norm = lambda t: re.sub(r"[\W_]+", " ", t.casefold()).strip()
    hay = f" {norm(text)} "
    scored = []
    for k in keywords:
        kn = norm(k)
        if len(kn) < 4:
            continue
        n = hay.count(f" {kn} ")
        if n:
            scored.append((n * (1 + kn.count(" ")), k))            # multi-word keywords weigh more
    return [k for _, k in sorted(scored, key=lambda x: -x[0])[:limit]]


def _check_in_table(values: list[str], key: str, tax: dict, cutoff: float = 92) -> tuple[list[str], list[str]]:
    """Keep only values that exist in the table (in the table's spelling). No table loaded -> keep as they are."""
    options = options_with_aliases(tax, key)
    if not options:
        return [str(v).strip() for v in values if str(v).strip()], []
    kept, rejected = [], []
    for v in values:
        m, _ = match_one(str(v).strip(), options, cutoff=cutoff)
        m = canonical(tax, key, m)
        if m and m not in kept:
            kept.append(m)
        elif not m:
            rejected.append(str(v))
    return kept, rejected


def _fill_with_llm(form: ArticleForm, art: ParsedArticle, llm, wanted: list[str], tax: dict) -> None:
    kw_cands = keyword_candidates(art.full_text, tax.get("keywords", [])) if "parole_chiave" in wanted else []
    options = {"parole_chiave_gold": tax.get("gold_keywords", []), "famiglie": tax.get("families", []),
               "presenza_di_esempi": tax.get("presence_of_examples", []),
               "tematica": tax.get("theme", []), "settore": tax.get("sector", []),
               "servizio": tax.get("service", []), "autori": tax.get("authors", []),
               "parole_chiave": kw_cands}
    article = {"service": form.servizio, "title": form.titolo, "theme": form.tematica, "sector": form.settore,
               "sommario": art.sommario, "legal_refs": art.legal_refs[:6], "synthesis": form.sintesi,
               "example_hints": art.example_hints, "margins": art.margin_text, "text": art.full_text,
               "file_name": Path(art.path).name}
    if "parole_chiave" in wanted and tax.get("keywords") and not kw_cands:
        wanted = [w for w in wanted if w != "parole_chiave"]
        form.meta["parole_chiave"] = _missing("no tblkeyword entry appears in the text")
    try:
        out = llm.complete_json(SYSTEM_PROMPT, build_user_prompt(article, wanted, options, load_examples()))
    except Exception as e:                                         # never lose the rule-based result
        log.error("LLM failed for %s: %s", form.codice, e)
        for w in wanted:
            form.meta[w] = _missing(f"LLM error: {e}")
        return
    conf = out.get("confidence") or {}

    def c(k, default=0.6, cap=0.75):
        try:
            return min(float(conf.get(k, default)), cap)          # LLM output always gets a human look
        except (TypeError, ValueError):
            return default

    def as_list(v):
        return [] if v is None else [v] if isinstance(v, str) else list(v)

    def rejected_note(key, rejected):
        return f"discarded, not in {TABLE_NAME[key]}: {rejected}" if rejected else ""

    for f in wanted:
        val = out.get(f)
        key = TABLE_OF.get(f)
        # ---- list fields: every value must exist in its table ----
        if f in ("parole_chiave", "parole_chiave_gold", "famiglie", "presenza_di_esempi"):
            kept, rejected = _check_in_table(as_list(val), key, tax, cutoff=95 if f == "parole_chiave" else 92)
            if f == "parole_chiave":
                kept = kept[:8]
            form.set(f, kept, "llm", c(f), rejected_note(key, rejected))
            continue
        if val in (None, "", []):
            form.meta[f] = _missing("not found by the rules or by the LLM")
            continue
        if f == "sintesi":
            form.set(f, str(val).strip(), "llm", min(c(f), 0.5), "written by the LLM")
        elif f == "autori":                       # printed in the PDF AND present in tblautori
            in_pdf = [n for n in as_list(val) if n and _grounded("autori", n, art)]
            kept, rejected = _check_in_table(in_pdf, key, tax, cutoff=90)
            if kept:
                form.set(f, kept, "llm", c(f, cap=0.6), rejected_note(key, rejected))
            else:
                form.meta[f] = _missing(f"LLM suggested {val!r}: not in the PDF or not in tblautori, discarded")
        elif f in ("tematica", "settore", "servizio", "numero_rivista"):
            if f == "numero_rivista" and not _grounded(f, val, art):
                form.meta[f] = _missing(f"LLM suggested {val!r} but it is not in the PDF: discarded")
                continue
            kept, rejected = _check_in_table([val], key, tax, cutoff=92)
            if not kept:
                form.meta[f] = _missing(f"LLM suggested {val!r}: {rejected_note(key, rejected)}")
            elif f == "numero_rivista":
                form.set(f, str(val), "llm", c(f, cap=0.6), f"tblpubblicazioni: {kept[0]!r}")
                form.ids["_numero_rivista_db"] = id_of(tax, key, kept[0])
            else:
                form.set(f, kept[0], "llm", c(f, cap=0.6))
        elif f in GROUNDED:                       # codice, titolo, pagina, data: no table, must be in the PDF
            if f == "numero_pagina_rivista":
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    form.meta[f] = _missing(f"LLM returned {val!r}, not a number")
                    continue
            if _grounded(f, val, art):
                form.set(f, val, "llm", c(f, cap=0.6), "found by the LLM in the text")
            else:
                form.meta[f] = _missing(f"LLM suggested {val!r} but it is not in the PDF: discarded")
        else:                                                      # capitolo, sezione
            form.set(f, str(val).strip(), "llm", c(f, cap=0.5))
