"""Load the dropdown lists from the back-office database (MySQL, schema dev_sistemaratio).

Every run starts here: the lists are read from the DB, saved to data/taxonomy_cache.json,
and only if the DB cannot be reached the last cache is used.

Connection settings come from environment variables / .env:
    DB_HOST, DB_PORT (3306), DB_USER, DB_PASSWORD, DB_NAME (dev_sistemaratio)
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from .config import DATA_DIR

log = logging.getLogger(__name__)

NAME_HINTS = ("nome", "descrizione", "titolo", "keyword", "goldkeyword", "parola", "denominazione",
              "label", "name", "valore", "numero")
SAFE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def db_configured() -> bool:
    return bool(os.getenv("DB_HOST"))


def connect():
    import pymysql

    return pymysql.connect(
        host=os.environ["DB_HOST"], port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", ""), password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "dev_sistemaratio"), charset="utf8mb4",
        connect_timeout=10, read_timeout=60)


def load_table_config() -> dict:
    raw = json.loads(Path(DATA_DIR, "db_tables.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _fetch(conn, sql: str) -> tuple[list[str], list[tuple]]:
    cur = conn.cursor()
    cur.execute(sql)
    cols = [d[0] for d in cur.description]
    return cols, list(cur.fetchall())


def _pick_columns(cols: list[str], rows: list[tuple], cfg: dict) -> tuple[int, list[int]]:
    """Return (id column index, name column indexes)."""
    low = [c.lower() for c in cols]
    id_i = low.index(cfg["id"].lower()) if cfg.get("id") else 0
    name = cfg.get("name")
    if name:
        names = [name] if isinstance(name, str) else name
        return id_i, [low.index(n.lower()) for n in names]
    if "nome" in low and "cognome" in low:                         # people: "Nome Cognome"
        return id_i, [low.index("nome"), low.index("cognome")]
    for hint in NAME_HINTS:                                        # exact, then partial match
        if hint in low:
            return id_i, [low.index(hint)]
    for hint in NAME_HINTS:
        for i, c in enumerate(low):
            if hint in c and i != id_i:
                return id_i, [i]
    for i in range(len(cols)):                                     # first text column
        if i != id_i and any(isinstance(r[i], str) and r[i].strip() for r in rows[:50]):
            return id_i, [i]
    raise ValueError(f"no name column found among {cols}")


def _as_list(v) -> list[str]:
    return [] if not v else [v] if isinstance(v, str) else list(v)


def _table_values(conn, cfg: dict) -> tuple[dict[str, object], dict[str, object], dict]:
    table = cfg["table"]
    if not SAFE_IDENT.match(table):
        raise ValueError(f"bad table name {table!r}")
    sql = f"SELECT * FROM `{table}`"
    if cfg.get("order_by"):
        col, *direction = cfg["order_by"].split()
        if not SAFE_IDENT.match(col) or (direction and direction[0].upper() not in ("ASC", "DESC")):
            raise ValueError(f"bad order_by {cfg['order_by']!r}")
        sql += f" ORDER BY `{col}` {direction[0].upper() if direction else ''}"
    if cfg.get("limit"):
        sql += f" LIMIT {int(cfg['limit'])}"
    cols, rows = _fetch(conn, sql)
    id_i, name_is = _pick_columns(cols, rows, cfg)
    low = [c.lower() for c in cols]
    fb_is = [low.index(c.lower()) for c in _as_list(cfg.get("fallback"))]     # used when the name is NULL
    alias_is = [low.index(c.lower()) for c in _as_list(cfg.get("aliases"))]   # other spellings, same id

    def joined(r, idx):
        return " ".join(str(r[i]).strip() for i in idx if r[i] is not None and str(r[i]).strip()).strip()

    values: dict[str, object] = {}
    aliases: dict[str, object] = {}
    for r in rows:
        name = joined(r, name_is) or joined(r, fb_is)
        if name and name not in values:
            values[name] = r[id_i]
        for i in alias_is:
            a = joined(r, [i])
            if a and a not in values:
                aliases[a] = r[id_i]
    info = {"table": table, "columns": cols, "id_column": cols[id_i],
            "name_columns": [cols[i] for i in name_is], "fallback": [cols[i] for i in fb_is],
            "rows": len(rows), "sample": list(values)[:5]}
    return values, aliases, info


def load_from_db(conn=None) -> tuple[dict, dict]:
    """Return (taxonomy, report). taxonomy = {key: [names], "_ids": {key: {name: id}}}."""
    own = conn is None
    conn = conn or connect()
    tax: dict = {"_ids": {}}
    report: dict = {}
    try:
        for key, cfg in load_table_config().items():
            try:
                if key == "catalogazione":
                    cols, rows = _fetch(conn, cfg["sql"])
                    low = [c.lower() for c in cols]
                    i_id, i_name, i_cat = low.index("id"), low.index("nome"), low.index("categoria")
                    for target, category in cfg["categories"].items():
                        vals = {str(r[i_name]).strip(): r[i_id] for r in rows
                                if str(r[i_cat]).strip().casefold() == category.casefold()}
                        tax[target], tax["_ids"][target] = list(vals), vals
                        report[target] = {"table": "tblcatalogazione + tblcategoriecatalogazione",
                                          "category": category, "rows": len(vals), "sample": list(vals)[:5]}
                    continue
                vals, aliases, info = _table_values(conn, cfg)
                tax[key], tax["_ids"][key] = list(vals), {**aliases, **vals}
                if aliases:
                    tax.setdefault("_aliases", {})[key] = aliases
                report[key] = info
            except Exception as e:                                  # one bad table must not stop the rest
                log.error("DB: could not load %s (%s): %s", key, cfg.get("table"), e)
                report[key] = {"table": cfg.get("table"), "error": str(e)}
    finally:
        if own:
            conn.close()
    return tax, report


def _ph(conn) -> str:
    """Placeholder style: %s for MySQL (pymysql), ? for sqlite (tests)."""
    return "?" if type(conn).__module__.startswith("sqlite3") else "%s"


def find_issue(service_id, numero, anno, conn=None) -> tuple[object, str] | None:
    """Exact issue lookup in tblpubblicazioni by service id + number + year (works for old issues too)."""
    if service_id is None or not numero or not anno:
        return None
    own = conn is None
    conn = conn or connect()
    try:
        cfg = load_table_config().get("magazine_numbers", {})
        table = cfg.get("table", "tblpubblicazioni")
        ph = _ph(conn)
        cur = conn.cursor()
        cur.execute(f"SELECT idPubblicazione, descrizione FROM `{table}` "
                    f"WHERE idSottoServizio = {ph} AND numero = {ph} AND anno = {ph} "
                    f"ORDER BY idPubblicazione DESC LIMIT 1", (service_id, str(numero), str(anno)))
        row = cur.fetchone()
        return (row[0], row[1]) if row else None
    finally:
        if own:
            conn.close()
