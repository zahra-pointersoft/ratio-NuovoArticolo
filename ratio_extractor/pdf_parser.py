"""Rule-based extraction from Ratio article PDFs (no AI).

Ratio PDFs follow two page-1 templates and two footer formats:

  Footer A  "RATIO AZIENDA [n. 1/2021 • 17242] - Centro Studi Castelli ... - Aggiornato al 23.12.2020   25"
  Footer B  "RATIO N. 1/2021 - 17172-1   35"  +  "Aggiornato al 15.12.2020"

  Template A (Ratio Azienda style): theme top-left in big bold, "PAROLE CHIAVE" box top-right,
             huge title, subtitle in bold = synthesis.
  Template B (Ratio / Lavoro / Agenti style): bold header line "SECTION   sector", title,
             legal references in small italics, intro paragraph = synthesis.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

FOOTER_Y = 760          # points from the top (A4 = 842): below this is the footer
HEADER_Y = 65           # above this is the running header

RE_FOOTER_A = re.compile(r"(RATIO[\w \-]*?)\s*\[\s*n\.\s*(\d{1,2})\s*/\s*(\d{4})\s*•\s*([\w\-]+)\s*\]", re.I)
RE_FOOTER_B = re.compile(r"(RATIO[^\n\[\]]*?)\s+N\.\s*(\d{1,2})\s*/\s*(\d{4})\s*-\s*([\w\-]+)")   # "RATIO Come difendersi dal Fisco N. 11/2026 - 27966"
RE_FOOTER_M = re.compile(r"(RATIO\w*)\s+mensile digitale\s+([a-zà-ù]+)\s+(\d{4})\s*-\s*([\w\-]+)", re.I)  # Coop
RE_FOOTER_C = re.compile(r"Ratio in Tasca\s*-\s*([A-Za-z0-9]+)\s+(\d{4})\s*-\s*([\w\-]+)")   # book: "Ratio in Tasca - NCCI 2026 - 16625"
RE_DATE = re.compile(r"Aggiornat[oa] al\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", re.I)
RE_RASSEGNA = re.compile(r"^Rassegna aggiornamenti:\s*(.+)$", re.I)
RE_LEGAL = re.compile(r"\b(Art\.|D\.\s?Lgs\.|D\.P\.R\.|L\.\s?\d|D\.M\.|Circ\.|Ris\.|Provv|ISA Italia|OIC)", re.I)
RE_FOOTER_LINE = re.compile(r"(Centro Studi Castelli|Riproduzione vietata|Aggiornato al|RATIO[\w \-]*(\[|N\.\s*\d))", re.I)


@dataclass
class Line:
    text: str
    size: float
    bold: bool
    italic: bool
    font: str
    x0: float
    y0: float
    x1: float
    y1: float
    page: int


@dataclass
class ParsedArticle:
    path: str
    page_count: int
    template: str = "generic"
    magazine_raw: str | None = None          # e.g. "RATIO AZIENDA", "RATIOLavoro"
    issue: str | None = None                  # e.g. "1/2021"
    code: str | None = None
    date_iso: str | None = None
    first_page_number: int | None = None
    title: str | None = None
    theme_raw: str | None = None
    sector_raw: str | None = None
    running_header: str | None = None
    keywords: list[str] = field(default_factory=list)
    synthesis: str | None = None
    legal_refs: list[str] = field(default_factory=list)
    authors: list[str] = field(default_factory=list)
    sommario: list[str] = field(default_factory=list)
    rassegna_service: str | None = None       # "Rassegna aggiornamenti: <service>" pages
    capitolo: str | None = None               # book only: "Parte II - Disposizioni di carattere societario"
    sezione: str | None = None                # book only: "Cap. 1 - Adeguati assetti organizzativi"
    full_text: str = ""
    margin_text: str = ""                     # page-1 header + every footer (for the LLM fallback)
    example_hints: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- helpers
def _lines(page: pymupdf.Page, pno: int) -> list[Line]:
    out = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            spans = [s for s in l["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = norm_quotes("".join(s["text"] for s in l["spans"])).strip()
            main = max(spans, key=lambda s: len(s["text"].strip()))     # size of the visible text, not of spaces
            x0, y0, x1, y1 = l["bbox"]
            out.append(Line(text, round(main["size"], 1), bool(main["flags"] & 16) or "Bold" in main["font"],
                            bool(main["flags"] & 2) or "Italic" in main["font"] or "It" in main["font"].split("-")[-1],
                            main["font"], x0, y0, x1, y1, pno))
    return out


def _join(lines: list[Line]) -> str:
    """Join wrapped lines; keep paragraph breaks; undo hyphenation."""
    if not lines:
        return ""
    right = max(l.x1 for l in lines)
    txt = ""
    for i, l in enumerate(lines):
        t = l.text
        if i == 0:
            txt = t
            continue
        prev = lines[i - 1]
        if txt.endswith("\xad"):              # soft hyphen = word split by the layout
            txt = txt[:-1] + t
        elif txt.endswith("-") and txt[-2:-1].isalpha() and t[:1].islower():
            txt = txt[:-1] + t                  # "attri-" + "buzione" (older PDFs split words with a real hyphen)
        elif txt.endswith(("-", "/")):          # "186-" + "bis", "energetico/" + "SPE": keep the sign, no space
            txt = txt + t
        elif prev.x1 < right - 45 and prev.text.rstrip().endswith((".", ":", ";")):
            txt += "\n" + t                   # short line ending a sentence = new paragraph
        else:
            txt += " " + t
    return re.sub(r"[ \t]+", " ", txt.replace("\xad", "")).strip()


GLYPHS = {"¿": "fi", "ৼ": "ff", "৽": "ffi", "\ufb01": "fi", "\ufb02": "fl", "\ufb00": "ff", "\ufb03": "ffi"}
RE_FL = re.compile(r"(?<=[a-zà-ù])À(?=[a-zà-ù])")       # 'riÀesso' -> 'riflesso', but 'CONTINUITÀ' stays
def _key(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "").upper()


def norm_quotes(s: str) -> str:
    """Repair broken ligatures and control characters. Quotes stay as printed (the editors keep ’ “ ”)."""
    for bad, good in GLYPHS.items():          # broken ligatures in the Ratio in Tasca PDFs
        s = s.replace(bad, good)
    s = RE_FL.sub("fl", s)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)


def _clean_full_text(pages: list[str]) -> str:
    keep = []
    for p in pages:
        for ln in p.splitlines():
            if RE_FOOTER_LINE.search(ln) or re.fullmatch(r"\s*\d{1,3}\s*", ln) or ln.strip() == "ð":
                continue
            keep.append(norm_quotes(ln))
    text = "\n".join(keep)
    text = re.sub(r"[-\xad]\n(?=[a-zà-ù])", "", text).replace("\xad", "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", text)       # control chars (tabs from forms etc.)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------- main
def parse_pdf(path: str | Path) -> ParsedArticle:
    path = Path(path)
    doc = pymupdf.open(path)
    art = ParsedArticle(path=str(path), page_count=doc.page_count)
    pages_text = [p.get_text("text") for p in doc]
    all_text = "\n".join(pages_text)

    _parse_footer(doc, all_text, art)
    if art.code and path.stem.casefold() == art.code.casefold():
        art.code = path.stem
    if not art.code:
        art.code = re.sub(r"(_web|_print)$", "", path.stem, flags=re.I)
        art.warnings.append("Code taken from the file name (no footer found).")

    p1 = _lines(doc[0], 0)
    body = [l for l in p1 if HEADER_Y / 3 < l.y0 < FOOTER_Y]
    _parse_title(p1, art)
    rass = next((RE_RASSEGNA.match(l.text) for l in p1 if RE_RASSEGNA.match(l.text)), None)
    if rass:
        art.template = "R"                      # update digest of a Ratio in Tasca volume
        art.rassegna_service = rass.group(1).strip()
        art.code = path.stem
        art.warnings = [w for w in art.warnings if "Footer" not in w and "file name" not in w]
        art.title = "RASSEGNA AGGIORNAMENTI"
    elif (art.magazine_raw or "").startswith("RATIO IN TASCA") or any(
            l.font.startswith("Impact") and l.text.upper().startswith("CAPITOLO") for l in p1):
        art.template = "C"
        stem = path.stem
        if art.code and stem.startswith(art.code):
            art.code = stem                     # the form uses the file name, e.g. 16625-ncci-2026
        _parse_template_c(p1, art)
    elif _rubric(p1):
        art.template = "rubric"
        _parse_rubric(p1, art)
    elif any(l.text.upper().startswith("PAROLE CHIAVE") for l in p1) or (
            _key(art.magazine_raw) == "RATIOAZIENDA" and any(l.y0 < 45 and l.bold and l.size >= 13 for l in p1)):
        # Ratio Azienda: keyword box, or (variant) theme top-left in big bold
        art.template = "A"
        _parse_template_a(p1, art)
    elif any(l.bold and 40 < l.y0 < 65 and l.size < 11 for l in p1):
        art.template = "B"
        _parse_template_b(p1, art)
    else:
        art.template = "generic"
        art.warnings.append("Unknown page-1 layout: theme/sector/synthesis left to the LLM.")
    _parse_authors(body, art)

    art.full_text = _clean_full_text(pages_text)
    art.margin_text = _margins(doc)
    art.legal_refs = art.legal_refs or _legal_refs(art.full_text)
    low = art.full_text.lower()
    art.example_hints = {
        "esempio": len(re.findall(r"\besempi[oi]\b", low)),
        "dare_avere": len(re.findall(r"\b(dare|avere)\b", low)),
        "fac_simile_modello": len(re.findall(r"fac[- ]?simile|modello di|schema di contratto|modulo", low)),
        "fattura": len(re.findall(r"\bfattur", low)),
        "tabelle_schemi": len(re.findall(r"schema di sintesi|tabella|prospetto", low)),
    }
    doc.close()
    return art


def _parse_footer(doc, all_text: str, art: ParsedArticle) -> None:
    c = RE_FOOTER_C.search(all_text)
    m = RE_FOOTER_A.search(all_text) or RE_FOOTER_B.search(all_text)
    mm = RE_FOOTER_M.search(all_text)
    if mm and not (c or m):
        art.magazine_raw = mm.group(1)
        art.issue = f"{mm.group(2).lower()} {mm.group(3)}"      # monthly: "novembre 2026"
        art.code = mm.group(4)
    elif c:
        art.magazine_raw = f"RATIO IN TASCA {c.group(1).upper()}"
        art.issue = f"1/{c.group(2)}"           # yearly edition
        art.code = c.group(3)
    elif m:
        art.magazine_raw = re.sub(r"^\d+\s+", "", re.sub(r"\s+", " ", m.group(1))).strip()
        art.issue = f"{int(m.group(2))}/{m.group(3)}"
        art.code = m.group(4)
    else:
        art.warnings.append("Footer with magazine number/code not found.")
    d = RE_DATE.search(all_text)
    if d:
        art.date_iso = f"{d.group(3)}-{int(d.group(2)):02d}-{int(d.group(1)):02d}"
    # printed page number of page 1 = a lone number in the footer zone
    words = doc[0].get_text("words")
    nums = [w for w in words if w[1] > FOOTER_Y and re.fullmatch(r"\d{1,3}", w[4])]
    if nums:
        art.first_page_number = int(max(nums, key=lambda w: w[1])[4])
    elif doc.page_count > 1:   # fall back: page 2 number - 1
        nums2 = [w for w in doc[1].get_text("words") if w[1] > FOOTER_Y and re.fullmatch(r"\d{1,3}", w[4])]
        if nums2:
            art.first_page_number = int(nums2[0][4]) - 1
    if art.first_page_number is None:
        art.warnings.append("Magazine page number not found.")


def _parse_title(p1: list[Line], art: ParsedArticle) -> None:
    cand = [l for l in p1 if l.y0 < 400 and l.y0 > 20 and not l.text.isdigit() and len(l.text) > 2]
    if not cand:
        return
    top = max(l.size for l in cand)
    tl = sorted([l for l in cand if l.size >= top - 0.6], key=lambda l: (l.y0, l.x0))
    art.title = " ".join(l.text for l in tl)                     # as printed
    art._title_lines = tl  # type: ignore[attr-defined]


def _parse_template_a(p1: list[Line], art: ParsedArticle) -> None:
    tl = getattr(art, "_title_lines", [])
    t_size = tl[0].size if tl else 99
    t_bottom = max((l.y1 for l in tl), default=0)
    t_last_y0 = max((l.y0 for l in tl), default=0)
    head = [l for l in p1 if l.y0 < 45 and l.bold and l.size >= 12]
    if head:
        art.theme_raw = head[0].text
    kw_label = next((l for l in p1 if l.text.upper().startswith("PAROLE CHIAVE")), None)
    if kw_label:
        kws = [l for l in p1 if l.size < 8 and l.x0 > kw_label.x0 - 60 and kw_label.y1 - 2 < l.y0 < t_bottom + 10]
        art.keywords = [l.text.strip() for l in sorted(kws, key=lambda l: l.y0)]
    sub = sorted([l for l in p1 if 12 <= l.size < t_size - 1 and t_last_y0 + 5 < l.y0 < t_bottom + 120],
                 key=lambda l: l.y0)
    if sub:                                   # bold subtitle under the title
        art.synthesis = _join(sub)
        return
    # variant without subtitle: intro paragraph right under the title, stops at the first big gap
    body = sorted([l for l in p1 if l.y0 > t_bottom and 9 <= l.size <= 11 and not l.bold], key=lambda l: l.y0)
    if body:
        x0 = body[0].x0
        para, last = [], None
        for l in body:
            if abs(l.x0 - x0) > 6 or (last and l.y0 - last.y1 > 8):
                break
            para.append(l)
            last = l
        if para and para[0].y0 - t_bottom < 80:
            art.synthesis = _join(para)


def _parse_template_b(p1: list[Line], art: ParsedArticle) -> None:
    hdr = sorted([l for l in p1 if l.bold and 40 < l.y0 < 65 and l.size < 11], key=lambda l: l.x0)
    if hdr:
        art.theme_raw = hdr[0].text
    if len(hdr) > 1:
        art.sector_raw = hdr[1].text
    rh = [l for l in p1 if l.y0 < 30 and not l.bold]
    if rh:
        art.running_header = rh[0].text
    tl = getattr(art, "_title_lines", [])
    if not tl:
        return
    tx, t_bottom = tl[0].x0, max(l.y1 for l in tl)
    after = sorted([l for l in p1 if l.y0 > t_bottom - 1 and abs(l.x0 - tx) < 12 and l.y0 < FOOTER_Y],
                   key=lambda l: l.y0)
    refs = [l for l in after if l.size <= 8.5 and l.italic]
    art.legal_refs = [l.text for l in refs]
    start_y = max((l.y1 for l in refs), default=t_bottom)
    para, last = [], None
    for l in after:
        if l.y0 < start_y - 1 or l.size <= 8.5:
            continue
        if "SCHEMA DI SINTESI" in l.text.upper() or (last and l.y0 - last.y1 > 12):
            break
        para.append(l)
        last = l
    if para:
        art.synthesis = _join(para)
    art.sommario = [l.text.lstrip("•\t ").strip() for l in p1 if l.text.startswith("•") and l.x0 < tx - 20]


def _parse_template_c(p1: list[Line], art: ParsedArticle) -> None:
    """Ratio in Tasca book chapter."""
    tl = getattr(art, "_title_lines", [])
    hdr = sorted([l for l in p1 if l.bold and 40 < l.y0 < 65 and l.size < 11], key=lambda l: l.x0)
    if hdr:
        art.theme_raw = hdr[0].text.strip()                # "PARTE II"
    if len(hdr) > 1:
        art.sector_raw = hdr[1].text.strip()               # "Disposizioni di carattere societario"
    if art.theme_raw and art.sector_raw:
        art.capitolo = f"{art.theme_raw} - {art.sector_raw}"
    imp = [l for l in p1 if l.font.startswith("Impact") and l.y0 < 160]
    cap = next((l for l in imp if re.match(r"CAPITOLO\s+\d+", l.text, re.I)), None)
    name = next((l for l in imp if l is not cap), None)
    if cap and name:
        n = re.search(r"\d+", cap.text).group()
        art.sezione = f"Cap. {n} - {name.text.strip().rstrip('Û►»→ ').strip()}"
    # intro in italics, two columns: left column then right column
    t_bottom = max((l.y1 for l in tl), default=0)
    intro = [l for l in p1 if l.italic and l.size >= 9.5 and t_bottom < l.y0 < 420]
    if intro:
        mid = (min(l.x0 for l in intro) + max(l.x0 for l in intro)) / 2
        cols = [sorted([l for l in intro if l.x0 <= mid], key=lambda l: l.y0),
                sorted([l for l in intro if l.x0 > mid], key=lambda l: l.y0)]
        art.synthesis = "\n".join(_join(c) for c in cols if c)
    art.legal_refs = [l.text for l in p1 if l.size <= 8.5 and l.y0 < 200 and RE_LEGAL.search(l.text)]


def _rubric(p1: list[Line]) -> Line | None:
    """A column ('rubrica') opens with its name in a large decorative, non-bold font at the top."""
    c = [l for l in p1 if l.y0 < 130 and l.size >= 20 and not l.bold and len(l.text.strip()) > 3]
    return max(c, key=lambda l: l.size) if c else None


def _parse_rubric(p1: list[Line], art: ParsedArticle) -> None:
    rub = _rubric(p1)
    name = rub.text.strip()
    if re.fullmatch(r"(\w ){2,}\w", name):                 # "O p i n i o n e" -> "Opinione"
        name = name.replace(" ", "")
    art.theme_raw = name
    art.sector_raw = "Rubriche"
    body_size = max(set(round(l.size) for l in p1 if l.y0 < FOOTER_Y), key=lambda z: sum(
        1 for l in p1 if round(l.size) == z))
    titles = sorted([l for l in p1 if l is not rub and l.bold and l.size >= body_size and l.y0 < 250
                     and not l.text.isupper()], key=lambda l: (-l.size, l.y0))
    if titles:
        top = titles[0].size
        tl = sorted([l for l in titles if abs(l.size - top) < 0.6], key=lambda l: l.y0)
        if top <= body_size + 0.5:                          # title at body size: only the first bold line(s)
            tl = [tl[0]] + [l for l in tl[1:] if l.y0 - tl[0].y1 < 4]
        art.title = " ".join(l.text.strip() for l in tl)
        t_bottom, tx = max(l.y1 for l in tl), tl[0].x0
        para, last = [], None
        for l in sorted([l for l in p1 if l.y0 > t_bottom - 1 and abs(l.x0 - tx) < 8 and not l.bold
                         and l.y0 < FOOTER_Y and not l.text.startswith("di ")], key=lambda l: l.y0):
            if last and l.y0 - last.y1 > 8:
                break
            para.append(l)
            last = l
        if para:
            art.synthesis = _join(para)


def _parse_authors(body: list[Line], art: ParsedArticle) -> None:
    top = sorted([l for l in body if l.y0 < 300], key=lambda l: (l.y0, l.x0))
    for i, l in enumerate(top):
        t = l.text.strip()
        if t in ("La Redazione", "a cura della Redazione"):
            art.authors = ["La Redazione"]
            return
        m = re.fullmatch(r"di\s+([A-ZÀ-Ü][\w'’\.]+(?:\s+[A-ZÀ-Ü][\w'’\.]+)*)", t)
        if m:
            name = m.group(1)
            if i + 1 < len(top) and re.fullmatch(r"[A-ZÀ-Ü][\w'’\.]+", top[i + 1].text.strip()):
                name += " " + top[i + 1].text.strip()
            art.authors = [name]
            return


def _margins(doc) -> str:
    """Text the full_text cleaning removes: page-1 header and the footers (codes, issue, dates, page numbers)."""
    parts = []
    for i, page in enumerate(doc):
        words = page.get_text("words")
        if i == 0:
            parts.append(" ".join(w[4] for w in words if w[1] < 75))
        parts.append(f"[p.{i + 1}] " + " ".join(w[4] for w in words if w[1] > FOOTER_Y))
    return norm_quotes("\n".join(p for p in parts if p.strip()))


def _legal_refs(text: str) -> list[str]:
    refs = re.findall(r"(?:Art\.|Artt\.)\s*[\d\-bis ter,]+(?:,?\s*c+\.\s*[\d\-]+)?\s+(?:D\.\s?Lgs\.|D\.P\.R\.|L\.|Tuir|c\.c\.)\s*[\d\./, n]*", text)
    seen, out = set(), []
    for r in refs:
        r = r.strip(" ,")
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out[:15]
