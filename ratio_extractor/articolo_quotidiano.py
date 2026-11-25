"""Service "extract articolo quotidiano": a Word (.docx) article -> Titolo, Alias, Testo intero (+ Sintesi).

Layout of the Word file (as in rq-example.docx):
    paragraph 1            title
    italic paragraph       summary (optional)        -> 'descrizione' in tbldocumenti
    everything after       body                      -> Testo intero (HTML)

Testo intero is written the way the back office stores it in tbldocumenti.testoIntero:
<p>…</p> blocks, <strong>/<em>/<u>, <br>, accented letters as HTML entities (&egrave;, &rsquo;),
and empty lines as <p>&nbsp;</p>.

    python -m ratio_extractor articolo-quotidiano article.docx [--out result.json]
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass
from html.entities import codepoint2name
from pathlib import Path

import mammoth

from .logging_setup import event

log = logging.getLogger(__name__)

BLOCK = re.compile(r"<(p|h[1-6]|ul|ol|table)\b[^>]*>.*?</\1>", re.S)
# keep underline (mammoth drops it by default); Word's "Emphasis"/"Strong" character styles -> <em>/<strong>
STYLE_MAP = """u => u
r[style-name='Emphasis'] => em
r[style-name='Enfasi corsivo'] => em
r[style-name='Strong'] => strong
r[style-name='Enfasi grassetto'] => strong"""


@dataclass
class ArticoloQuotidiano:
    titolo: str
    alias: str
    sintesi: str | None
    testo_intero: str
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
    return not _text(block)


def _all_italic(block: str) -> bool:
    inner = re.sub(r"^<p[^>]*>|</p>$", "", block.strip())
    without_em = re.sub(r"<em>.*?</em>", "", inner, flags=re.S)
    return "<em>" in inner and not _text(without_em)


def extract_articolo_quotidiano(path: str | Path) -> ArticoloQuotidiano:
    with open(path, "rb") as f:
        result = mammoth.convert_to_html(f, style_map=STYLE_MAP, ignore_empty_paragraphs=False)
    warnings = [m.message for m in result.messages if m.type == "warning"]
    blocks = [m.group(0) for m in BLOCK.finditer(result.value)]
    i = 0
    while i < len(blocks) and _is_empty(blocks[i]):
        i += 1
    if i == len(blocks):
        raise ValueError("the document is empty")
    titolo = _text(blocks[i])
    i += 1
    while i < len(blocks) and _is_empty(blocks[i]):
        i += 1
    sintesi = None
    if i < len(blocks) and _all_italic(blocks[i]):
        sintesi = _text(blocks[i])
        i += 1
    else:
        warnings.append("no italic summary after the title")

    body: list[str] = []
    for b in blocks[i:]:
        if _is_empty(b):
            if body and body[-1] != "<p>&nbsp;</p>":
                body.append("<p>&nbsp;</p>")                # empty line between blocks
            continue
        body.append(b)
    while body and body[-1] == "<p>&nbsp;</p>":
        body.pop()
    testo = "\n".join(body).replace("<br />", "<br>")
    testo = to_entities(testo)
    art = ArticoloQuotidiano(titolo=titolo, alias=make_alias(titolo), sintesi=sintesi, testo_intero=testo,
                             warnings=warnings)
    event(log, "articolo quotidiano extracted", file=Path(path).name, alias=art.alias,
          has_sintesi=sintesi is not None, html_chars=len(testo), warnings=len(warnings))
    return art


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ratio_extractor articolo-quotidiano",
                                 description="extract articolo quotidiano: Word article -> Titolo, Alias, Testo intero")
    ap.add_argument("docx", nargs="+")
    ap.add_argument("--out", help=".json file (default: print)")
    a = ap.parse_args(argv)
    out = []
    for p in a.docx:
        art = extract_articolo_quotidiano(p)
        out.append({"file": Path(p).name, **asdict(art)})
        print(f"{Path(p).name}: titolo={art.titolo!r}\n   alias={art.alias}")
        for w in art.warnings:
            print("   WARNING", w)
    text = json.dumps(out if len(out) > 1 else out[0], ensure_ascii=False, indent=2)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"-> {a.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
