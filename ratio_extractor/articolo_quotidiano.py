"""Service "extract articolo quotidiano": a Word article (.docx, or old .doc) -> Titolo, Alias, Testo intero
(+ Sintesi, Autore).

The editors send two kinds of Word files:

1. Free text (most files)
       [author line]           optional, e.g. "Dott. Luciano Sorgato"            -> autore
       title                   bold / Title style / heading / underlined
       summary                 italic, bold, or bold+italic paragraph (optional) -> sintesi
       body                    everything after                                   -> testo_intero
       [author signature]      optional short name at the end, e.g. "Stefano Natali" -> autore
   When the first line is plain text (not formatted as a title) the file name is used as the title
   and that line becomes the summary (with a warning, so the editor checks it).

2. Template form: labels "Titolo", "Sintesi" / "Sottotitolo", "Approfondimento", each followed by a
   "[max N caratteri…]" hint and a one-cell table holding the text. The tables are read by label.

Testo intero is written the way the back office stores it in tbldocumenti.testoIntero:
<p>…</p> blocks, <strong>/<em>/<u>, lists, <br>, accented letters as HTML entities (&egrave;, &rsquo;),
and empty lines as <p>&nbsp;</p>.

.doc files are converted to .docx first with LibreOffice (soffice) or, on Windows, Microsoft Word.

    python -m ratio_extractor articolo-quotidiano article.docx [--out result.json]
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import asdict, dataclass
from html.entities import codepoint2name
from pathlib import Path

import mammoth

from .logging_setup import event

log = logging.getLogger(__name__)

BLOCK = re.compile(r"<(p|h[1-6]|ul|ol|table)\b[^>]*>.*?</\1>", re.S)
# keep underline (mammoth drops it by default); Word's "Emphasis"/"Strong" character styles -> <em>/<strong>;
# Word's "Title" paragraph style -> <h1> so it is recognised as the title
STYLE_MAP = """u => u
r[style-name='Emphasis'] => em
r[style-name='Enfasi corsivo'] => em
r[style-name='Strong'] => strong
r[style-name='Enfasi grassetto'] => strong
p[style-name='Title'] => h1:fresh
p[style-name='Titolo'] => h1:fresh"""

# template-form labels -> field
LABELS = {"titolo": "titolo", "title": "titolo",
          "sintesi": "sintesi", "sottotitolo": "sintesi", "sommario": "sintesi", "occhiello": "sintesi",
          "abstract": "sintesi",
          "approfondimento": "testo", "testo": "testo", "articolo": "testo", "corpo": "testo", "notizia": "testo"}
HONORIFIC = re.compile(r"^(dott\.?(ssa)?|dr\.?|avv\.?|prof\.?(ssa)?|rag\.?|ing\.?|geom\.?|a cura d[ie]l?l?[ao']?)\s",
                       re.I)
NBSP_P = "<p>&nbsp;</p>"


@dataclass
class ArticoloQuotidiano:
    titolo: str
    alias: str
    sintesi: str | None
    testo_intero: str
    autore: str | None
    layout: str                      # "free text" | "template form"
    warnings: list[str]


def make_alias(title: str) -> str:
    """Same rule as the back office 'Genera alias' button (checked on 370 existing articles):
    lowercase, no accents, punctuation deleted (dell'atto -> dellatto, 4.0 -> 40), spaces -> '-'."""
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    return re.sub(r"[\s-]+", "-", s).strip("-")


def to_entities(s: str) -> str:
    """'è' -> '&egrave;', '’' -> '&rsquo;' (named entity when one exists, else numeric)."""
    return "".join(c if ord(c) < 128 else
                   f"&{codepoint2name[ord(c)]};" if ord(c) in codepoint2name else f"&#{ord(c)};" for c in s)


def _text(block: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", block))).strip()


def _is_empty(block: str) -> bool:
    return not re.search(r"\w", _text(block))          # "", tabs, or a stray "." -> empty


def _all_in(block: str, tag: str) -> bool:
    """True when all the text of the block is inside <tag>…</tag> (e.g. all italic)."""
    inner = re.sub(r"^<(p|h[1-6])[^>]*>|</(p|h[1-6])>$", "", block.strip())
    return f"<{tag}>" in inner and not _text(re.sub(rf"<{tag}>.*?</{tag}>", "", inner, flags=re.S))


def _all_italic(block: str) -> bool:
    return _all_in(block, "em")


def _is_heading(block: str) -> bool:
    return bool(re.match(r"<h[1-6]", block))


def _looks_like_title(block: str) -> bool:
    t = _text(block)
    return (_is_heading(block) or _all_in(block, "strong") or _all_in(block, "u")
            or (t.upper() == t and any(c.isalpha() for c in t)))


def _is_summary(block: str) -> bool:
    return not _is_heading(block) and (_all_in(block, "em") or _all_in(block, "strong"))


def _is_name(text: str) -> bool:
    """A short signature like 'Stefano Natali' or 'Dott. Luciano Sorgato'."""
    t = text.strip()
    if HONORIFIC.match(t):
        return len(t) <= 60
    words = t.split()
    return (1 < len(words) <= 4 and len(t) <= 40 and not re.search(r"[\d.:;!?,()]$|\d", t)
            and all(w[0].isupper() for w in words if w.lower() not in ("di", "de", "del", "della", "e", "van", "von")))


def _blocks(fragment: str) -> list[str]:
    return [m.group(0) for m in BLOCK.finditer(fragment)]


def _cell_html(table: str) -> str:
    """The inner HTML of all the cells of a table (template forms use one-cell tables)."""
    return "".join(re.findall(r"<td[^>]*>(.*?)</td>", table, flags=re.S))


def _body_html(blocks: list[str]) -> str:
    body: list[str] = []
    for b in blocks:
        if _is_empty(b):
            if body and body[-1] != NBSP_P:
                body.append(NBSP_P)                       # one empty line between blocks
            continue
        body.append(b)
    while body and body[-1] == NBSP_P:
        body.pop()
    return to_entities("\n".join(body).replace("<br />", "<br>"))


def _pop_signature(blocks: list[str], known: str | None) -> str | None:
    """Remove an author signature from the end of the body and return it."""
    j = len(blocks) - 1
    while j >= 0 and _is_empty(blocks[j]):
        j -= 1
    if j <= 0 or not blocks[j].startswith("<p"):
        return None
    t = _text(blocks[j])
    same = known and HONORIFIC.sub("", known).strip().lower() == HONORIFIC.sub("", t).strip().lower()
    if same or _is_name(t):
        del blocks[j:]
        return t
    return None


def _read_docx(path: Path) -> tuple[list[str], list[str]]:
    with open(path, "rb") as f:
        result = mammoth.convert_to_html(f, style_map=STYLE_MAP, ignore_empty_paragraphs=False)
    for m in result.messages:
        log.debug("mammoth: %s", m.message)
    warnings = [m.message for m in result.messages
                if m.type == "warning" and not m.message.startswith("Unrecognised")]   # unknown styles: harmless
    value = re.sub(r'<a id="[^"]*"></a>', "", result.value)                         # bookmarks
    return _blocks(value), warnings


def doc_to_docx(path: Path, out_dir: Path) -> Path:
    """Convert an old binary .doc to .docx (LibreOffice, else Microsoft Word on Windows)."""
    candidates = [shutil.which("soffice"), shutil.which("libreoffice"),
                  r"C:\Program Files\LibreOffice\program\soffice.exe",
                  r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"]
    soffice = next((c for c in candidates if c and os.path.exists(c)), None)
    target = out_dir / (path.stem + ".docx")
    if soffice:
        subprocess.run([soffice, "--headless", "--convert-to", "docx", "--outdir", str(out_dir), str(path)],
                       check=True, capture_output=True, timeout=120)
        if target.exists():
            return target
    try:                                                   # Windows with Microsoft Word + pywin32
        import win32com.client  # type: ignore
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        try:
            doc = word.Documents.Open(str(path.resolve()), ReadOnly=True)
            doc.SaveAs2(str(target.resolve()), FileFormat=16)   # 16 = wdFormatXMLDocument (.docx)
            doc.Close(False)
        finally:
            word.Quit()
        if target.exists():
            return target
    except ImportError:
        pass
    raise ValueError("this is an old Word .doc file: install LibreOffice (or pywin32 with Microsoft Word) "
                     "so it can be converted, or open it in Word and save it as .docx")


def _template_form(blocks: list[str]) -> dict[str, str] | None:
    """{'titolo': table, 'sintesi': table, 'testo': table} when the file is the editors' template form."""
    found: dict[str, str] = {}
    current = None
    for b in blocks:
        if b.startswith("<table"):
            if current and current not in found:
                found[current] = b
            current = None
            continue
        label = _text(b).lower().rstrip(":").strip()
        if label in LABELS:
            current = LABELS[label]
    return found if "titolo" in found and "testo" in found else None


def extract_articolo_quotidiano(path: str | Path, filename: str | None = None) -> ArticoloQuotidiano:
    """filename: the original name of the upload (used as the title when the document has none)."""
    path = Path(path)
    name = filename or path.name
    with tempfile.TemporaryDirectory() as tmp:
        docx_path = doc_to_docx(path, Path(tmp)) if path.suffix.lower() == ".doc" else path
        blocks, warnings = _read_docx(docx_path)
    if not any(not _is_empty(b) for b in blocks):
        raise ValueError("the document is empty")

    autore = None
    form = _template_form(blocks)
    if form:
        layout = "template form"
        titolo = _text(_cell_html(form["titolo"]))
        sintesi = _text(_cell_html(form["sintesi"])) if "sintesi" in form else None
        body = _blocks(_cell_html(form["testo"]))
        if sintesi is None:
            warnings.append("no Sintesi/Sottotitolo box in the form")
    else:
        layout = "free text"
        content = blocks
        i = 0
        while i < len(content) and _is_empty(content[i]):
            i += 1
        lead = _text(content[i])
        if _is_name(lead) and (HONORIFIC.match(lead) or re.match(r"<h[3-6]", content[i])):
            autore = _text(content[i])                      # author line before the title
            i += 1
            while i < len(content) and _is_empty(content[i]):
                i += 1
        first = content[i]
        i += 1
        while i < len(content) and _is_empty(content[i]):
            i += 1
        next_is_summary = i < len(content) and _is_summary(content[i])
        if _looks_like_title(first) or next_is_summary:          # plain title + italic summary is fine too
            titolo = _text(first)
            sintesi = None
            if next_is_summary:
                sintesi = _text(content[i])
                i += 1
            else:
                warnings.append("no summary (italic or bold paragraph) after the title")
        else:
            titolo = Path(name).stem.strip()
            sintesi = _text(first)
            warnings.append("the first line is not formatted as a title: the file name was used as the title "
                            "and the first line as the summary - please check")
        body = content[i:]
    signature = _pop_signature(body, autore)
    autore = autore or signature
    titolo = titolo.strip()
    if not titolo:
        raise ValueError("no title found")
    if len(titolo) > 120:
        warnings.append(f"the title is long ({len(titolo)} characters) - check that it is really the title")
    testo = _body_html(body)
    if not testo:
        warnings.append("the article body is empty")
    art = ArticoloQuotidiano(titolo=titolo, alias=make_alias(titolo), sintesi=sintesi or None, testo_intero=testo,
                             autore=autore, layout=layout, warnings=warnings)
    event(log, "articolo quotidiano extracted", file=name, layout=layout, alias=art.alias,
          has_sintesi=art.sintesi is not None, autore=autore, html_chars=len(testo), warnings=len(warnings))
    return art


def _inputs(args: list[str]) -> list[Path]:
    """Files, folders (every .docx/.doc inside) and wildcards (the Windows shell does not expand them)."""
    files: list[Path] = []
    for a in args:
        p = Path(a)
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in (".docx", ".doc") and not f.name.startswith("~$"))
        elif any(c in a for c in "*?"):
            files += sorted(Path(p.parent).glob(p.name))
        else:
            files.append(p)
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ratio_extractor articolo-quotidiano",
                                 description="extract articolo quotidiano: Word article -> Titolo, Alias, Testo intero")
    ap.add_argument("docx", nargs="+", help=".docx/.doc files, folders or wildcards")
    ap.add_argument("--out", help=".json file (default: print)")
    a = ap.parse_args(argv)
    out = []
    for p in _inputs(a.docx):
        try:
            art = extract_articolo_quotidiano(p)
        except Exception as e:                                # one bad file does not stop the others
            print(f"{p.name}: ERROR {e}")
            out.append({"file": p.name, "error": str(e)})
            continue
        out.append({"file": p.name, **asdict(art)})
        print(f"{p.name} [{art.layout}]: titolo={art.titolo!r}\n   alias={art.alias}  autore={art.autore}")
        for w in art.warnings:
            print("   WARNING", w)
    if not out:
        ap.error("no .docx/.doc file found")
    text = json.dumps(out if len(out) > 1 else out[0], ensure_ascii=False, indent=2)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"-> {a.out}")
    elif len(out) == 1:
        print(text)


if __name__ == "__main__":
    main()
