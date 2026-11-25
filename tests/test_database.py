"""Tests against the REAL back-office database (fresh data every run). Skipped when DB_HOST is not set.

    pytest -q -m db        # only these
"""
from pathlib import Path

import pytest

from ratio_extractor.pipeline import extract

pytestmark = pytest.mark.db
S = Path(__file__).resolve().parent.parent / "samples"


class FakeLLM:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def complete_json(self, system, user):
        self.prompts.append(user)
        return self.answer


def test_lists_are_read_fresh_from_the_database():
    from ratio_extractor.taxonomy import load_taxonomy
    tax = load_taxonomy()
    assert tax["_source"] == "database"
    assert "IVA" in tax["families"] and "Contabilità e bilancio" in tax["families"]
    assert "Scritture" in tax["presence_of_examples"] and "Tavole-Esempi" in tax["presence_of_examples"]
    assert "Imposte e tasse" in tax["gold_keywords"]
    assert "Ratio Azienda" in tax["service"] and len(tax["keywords"]) > 1000 and len(tax["authors"]) > 100
    assert all(isinstance(i, int) for i in tax["_ids"]["families"].values())


def test_every_table_is_read_with_the_right_columns():
    from ratio_extractor.db import load_from_db
    _, report = load_from_db()
    assert not [k for k, v in report.items() if "error" in v], report
    assert report["service"]["name_columns"] == ["testata"]
    assert report["authors"]["name_columns"] == ["nome", "cognome"]
    assert report["keywords"]["name_columns"] == ["descrizione"]


def test_service_issue_and_keyword_ids_from_the_database():
    f = extract(S / "17242.pdf")
    assert f.servizio == "Ratio Azienda" and isinstance(f.ids["servizio"], int)
    assert isinstance(f.ids["numero_rivista"], int)                         # Ratio Azienda 1/2021 in tblpubblicazioni
    kw = dict(zip(f.parole_chiave, f.ids["parole_chiave"]))
    assert isinstance(kw.get("Accertamento"), int)                          # tblkeyword spelling and id


def test_find_issue_by_service_number_year():
    from ratio_extractor.db import find_issue
    from ratio_extractor.taxonomy import id_of, load_taxonomy
    sid = id_of(load_taxonomy(), "service", "Ratio Azienda")
    hit = find_issue(sid, "11", "2026")
    assert hit and isinstance(hit[0], int) and "11/2026" in hit[1]


def test_ai_values_not_in_the_tables_are_discarded(monkeypatch):
    import ratio_extractor.pipeline as pl
    real = pl.parse_pdf

    def no_header(p):                                                       # force the AI to supply servizio/settore
        a = real(p)
        a.magazine_raw, a.sector_raw = None, None
        return a
    monkeypatch.setattr(pl, "parse_pdf", no_header)
    fake = FakeLLM({"parole_chiave_gold": ["Gold inventato", "imposte e tasse"], "famiglie": ["iva", "Famiglia inventata"],
                    "presenza_di_esempi": ["Esempio inventato"], "servizio": "Servizio inventato",
                    "settore": "imposte e tasse", "parole_chiave": ["Cashback", "Parola inventata xyz"]})
    f = extract(S / "17172-1.pdf", llm=fake)
    assert f.parole_chiave_gold == ["Imposte e tasse"] and "Gold inventato" in f.meta["parole_chiave_gold"].note
    assert f.famiglie == ["IVA"] and f.presenza_di_esempi == []
    assert f.servizio is None and "tblsottoservizi" in f.meta["servizio"].note
    assert f.settore == "Imposte e tasse" and isinstance(f.ids["settore"], int)
    assert "Cashback" in f.parole_chiave and "Parola inventata xyz" not in f.parole_chiave
    assert "Cashback" in fake.prompts[0]                                    # offered as a tblkeyword candidate


def test_testset_builder_reads_the_database(tmp_path):
    import ratio_extractor.testset as ts
    from openpyxl import load_workbook
    from ratio_extractor.db import connect
    conn = connect()
    try:
        info = ts.discover(conn)
        assert set(ts.LOOKUPS) <= set(info["links"])
        rows = ts.build(2, str(tmp_path / "t.xlsx"), conn=conn)
    finally:
        conn.close()
    assert 1 <= len(rows) <= 2
    assert all(r["CODE*"] and r["SERVICE*"] and r["SYNTHESIS"] for r in rows)
    assert load_workbook(tmp_path / "t.xlsx")["Articles"].cell(2, 1).value == rows[0]["CODE*"]
