"""Build a test set from the back-office database: the editors' values for N recent articles.

    python -m ratio_extractor.testset --n 10 --out test10.xlsx
    python -m ratio_extractor.testset --discover          # only show which tables were found

Articles live in tbldocumenti; keywords, gold keywords, authors, families/examples and the issue
are in link tables that have an idDocumento column. They are found automatically.
The output has the same 'Articles' sheet as data/ratio_articles_dataset.xlsx, so:

    python -m ratio_extractor.evaluate test10.xlsx test10/
"""
from __future__ import annotations

import argparse
import html
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .db import _ph, connect

SCHEMA = "dev_sistemaratio"
DOC = "tbldocumenti"

# column in a link table -> (lookup table, id column, SQL expression for the value)
LOOKUPS = {
    "idKeyword": ("tblkeyword", "idKeyword", "t.descrizione"),
    "idGoldKeyword": ("tblgoldkeyword", "idGoldKeyword", "t.descrizione"),
    "idAutore": ("tblautori", "idAutore", "t.nome, t.cognome"),        # joined in Python (no CONCAT: portable)
    "idCatalogazione": ("tblcatalogazione", "idCatalogazione", "t.nome"),
    "idPubblicazione": ("tblpubblicazioni", "idPubblicazione", "t.descrizione"),
}

HEADERS = ["CODE*", "PDF FILE*", "TITLE*", "SERVICE*", "MAGAZINE NUMBER", "MAGAZINE PAGE NUMBER*",
           "NUMBER OF ARTICLE PAGES*", "SECTOR*", "THEME*", "PUBLICATION DATE*", "AUTHORS", "KEYWORDS",
           "GOLD KEYWORDS", "FAMILIES", "PRESENCE OF EXAMPLES", "SYNTHESIS", "CAPITOLO", "SEZIONE",
           "idDocumento", "idSottoServizio"]


def _rows(cur, sql, params=None):
    if params is None:
        cur.execute(sql)              # no params: pymysql leaves '%' in LIKE patterns alone
    else:
        cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def discover(conn) -> dict:
    """Link tables (have idDocumento) and the lookup tables for tematica / capitolo / sezione."""
    cur = conn.cursor()
    cols = _rows(cur, "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION FROM information_schema.COLUMNS "
                      "WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME, ORDINAL_POSITION", (SCHEMA,))
    by_table: dict[str, list[str]] = {}
    for c in cols:
        by_table.setdefault(c["TABLE_NAME"], []).append(c["COLUMN_NAME"])
    links = {}
    # relation tables are named tblreldocumenti...; prefer them over other tables that happen to have
    # both columns (e.g. tblfatturazione has idDocumento + idAutore but is billing, not authorship)
    tables = sorted((t for t, cs in by_table.items() if t != DOC and "idDocumento" in cs),
                    key=lambda t: (not t.lower().startswith("tblreldocumenti"), len(t)))
    for t in tables:
        for key in LOOKUPS:
            if key in by_table[t] and key not in links:
                links[key] = t
    owners = {}                                        # idTematica -> table whose FIRST column is idTematica
    for key in ("idTematica", "idCapitolo", "idSezione"):
        for t, cs in by_table.items():
            if cs and cs[0] == key:
                name = next((c for c in ("descrizione", "nome", "titolo") if c in cs), None)
                if name:
                    owners[key] = (t, name)
                    break
    return {"links": links, "owners": owners, "doc_columns": by_table.get(DOC, [])}


def _clean(s) -> str:
    if s is None:
        return ""
    s = html.unescape(re.sub(r"<[^>]+>", " ", str(s)))
    return re.sub(r"\s+", " ", s).strip()


def pick_articles(conn, n: int) -> list[dict]:
    """Recent real articles with a code and a magazine page, at most 2 per service so all templates show up."""
    cur = conn.cursor()
    cands = _rows(cur, f"""
        SELECT d.idDocumento, d.codice, d.titolo, d.data, d.idSettore, d.idTematica, d.idSottoServizio,
               d.idCapitolo, d.idSezione, d.descrizione, d.numeroOrdinamento, d.numeroOrdinamentoArticolo,
               ss.testata, ss.descrizione AS ss_descrizione, se.descrizione AS settore
        FROM `{SCHEMA}`.`{DOC}` d
        LEFT JOIN `{SCHEMA}`.`tblsottoservizi` ss ON ss.idSottoServizio = d.idSottoServizio
        LEFT JOIN `{SCHEMA}`.`tblsettori` se ON se.idSettore = d.idSettore
        WHERE d.codice IS NOT NULL AND d.codice <> '' AND d.codice NOT LIKE '$%'
          AND LOWER(d.titolo) NOT LIKE '%test%'
          AND d.descrizione IS NOT NULL AND d.descrizione <> ''
          AND (d.numeroOrdinamento > 0 OR d.codice LIKE 'rassegna%')
        ORDER BY d.idDocumento DESC
        LIMIT 2000""")
    chosen, per_service = [], {}
    for r in cands:
        k = r["idSottoServizio"]
        if per_service.get(k, 0) >= 2:
            continue
        per_service[k] = per_service.get(k, 0) + 1
        chosen.append(r)
        if len(chosen) == n:
            break
    return chosen


def _linked(conn, link_table: str, key: str, doc_id) -> list[tuple]:
    table, id_col, expr = LOOKUPS[key]
    extra = ", cc.nome AS categoria" if key == "idCatalogazione" else ""
    join = (f" JOIN `{SCHEMA}`.`tblcategoriecatalogazione` cc "
            f"ON cc.idCategoriaCatalogazione = t.idCategoriaCatalogazione") if key == "idCatalogazione" else ""
    cur = conn.cursor()
    cols = expr if key == "idAutore" else f"{expr} AS v"
    cur.execute(f"SELECT {cols}{extra} FROM `{SCHEMA}`.`{link_table}` x "
                f"JOIN `{SCHEMA}`.`{table}` t ON t.{id_col} = x.{key}{join} "
                f"WHERE x.idDocumento = {_ph(conn)}", (doc_id,))
    rows = list(cur.fetchall())
    if key == "idAutore":                                   # (nome, cognome) -> ("Nome Cognome",)
        rows = [(" ".join(str(x).strip() for x in r if x not in (None, "")),) for r in rows]
    return rows


def build(n: int, out: str, conn=None) -> list[dict]:
    own = conn is None
    conn = conn or connect()
    try:
        info = discover(conn)
        links, owners = info["links"], info["owners"]
        arts = pick_articles(conn, n)
        rows = []
        for a in arts:
            did = a["idDocumento"]
            def names(key):
                return [str(r[0]) for r in _linked(conn, links[key], key, did)] if key in links else []
            cat = _linked(conn, links["idCatalogazione"], "idCatalogazione", did) if "idCatalogazione" in links else []
            def owner_name(key, value):
                if key not in owners or value is None:
                    return ""
                t, col = owners[key]
                cur = conn.cursor()
                cur.execute(f"SELECT {col} FROM `{SCHEMA}`.`{t}` WHERE {key} = {_ph(conn)}", (value,))
                r = cur.fetchone()
                return str(r[0]) if r else ""
            issue = names("idPubblicazione")
            rows.append({
                "CODE*": a["codice"], "PDF FILE*": f'{a["codice"]}.pdf', "TITLE*": a["titolo"],
                "SERVICE*": a["testata"] or a["ss_descrizione"] or "",
                "MAGAZINE NUMBER": " ; ".join(issue),
                "MAGAZINE PAGE NUMBER*": a["numeroOrdinamento"],
                "NUMBER OF ARTICLE PAGES*": a["numeroOrdinamentoArticolo"],
                "SECTOR*": a["settore"] or "", "THEME*": owner_name("idTematica", a["idTematica"]),
                "PUBLICATION DATE*": a["data"].strftime("%d/%m/%Y") if hasattr(a["data"], "strftime") else str(a["data"] or ""),
                "AUTHORS": " ; ".join(names("idAutore")), "KEYWORDS": " ; ".join(names("idKeyword")),
                "GOLD KEYWORDS": " ; ".join(names("idGoldKeyword")),
                "FAMILIES": " ; ".join(str(r[0]) for r in cat if str(r[1]).casefold() == "famiglia"),
                "PRESENCE OF EXAMPLES": " ; ".join(str(r[0]) for r in cat if str(r[1]).casefold() == "presenza di esempi"),
                "SYNTHESIS": _clean(a["descrizione"]),
                "CAPITOLO": owner_name("idCapitolo", a["idCapitolo"]),
                "SEZIONE": owner_name("idSezione", a["idSezione"]),
                "idDocumento": did, "idSottoServizio": a["idSottoServizio"]})
        _write(rows, out)
        return rows
    finally:
        if own:
            conn.close()


def _write(rows: list[dict], out: str) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Articles"
    head = PatternFill("solid", fgColor="1F3864")
    for i, h in enumerate(HEADERS, 1):
        c = ws.cell(1, i, h)
        c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF", size=10), head
        ws.column_dimensions[c.column_letter].width = 60 if h == "SYNTHESIS" else 22
    for r, row in enumerate(rows, 2):
        for i, h in enumerate(HEADERS, 1):
            c = ws.cell(r, i, row.get(h))
            c.font = Font(name="Arial", size=10)
            c.alignment = Alignment(vertical="top", wrap_text=h in ("SYNTHESIS", "TITLE*", "KEYWORDS"))
    ws.freeze_panes = "B2"
    wb.save(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a test set (editors' values) from the database.")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--out", default="test10.xlsx")
    ap.add_argument("--discover", action="store_true", help="only show the tables found")
    a = ap.parse_args(argv)
    conn = connect()
    try:
        info = discover(conn)
        print("Link tables (idDocumento ->):")
        for k, t in info["links"].items():
            print(f"   {k:16} {t}")
        missing = [k for k in LOOKUPS if k not in info["links"]]
        if missing:
            print("   NOT FOUND:", missing)
        odd = {k: t for k, t in info["links"].items() if not t.lower().startswith("tblreldocumenti")}
        if odd:
            print("   CHECK (not a tblreldocumenti... table):", odd)
        print("Lookup tables:", {k: f"{t}.{c}" for k, (t, c) in info["owners"].items()})
        if a.discover:
            return
        rows = build(a.n, a.out, conn)
    finally:
        conn.close()
    print(f"\n{len(rows)} articles -> {a.out}\nDownload these PDFs into one folder (named by code):")
    for r in rows:
        print(f"   {r['CODE*']:28} {r['SERVICE*']:40} {r['MAGAZINE NUMBER'] or '-':28} p.{r['MAGAZINE PAGE NUMBER*']}")
    print(f"\nThen:  python -m ratio_extractor.evaluate {a.out} <folder>")


if __name__ == "__main__":
    main()
