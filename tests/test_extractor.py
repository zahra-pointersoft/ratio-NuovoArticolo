"""Run with:  pytest -q   (no Groq key needed: the LLM is faked)"""
import os
from pathlib import Path

import pytest

from ratio_extractor.llm import SYSTEM_PROMPT, build_user_prompt, load_examples
from ratio_extractor.pipeline import extract

S = Path(__file__).resolve().parent.parent / "samples"

FORM_17172_SINTESI = (
    "Con D.M. 24.11.2020 il Ministero dell'Economia, in applicazione dell'art. 1, cc. 288-290 L. 160/2019, "
    "ha disciplinato le condizioni, i casi, i criteri e le modalità attuative per l'attribuzione di un rimborso "
    "in denaro, a favore dell'aderente che, fuori dall'esercizio di attività d'impresa, arte o professione, "
    "effettua acquisti da esercenti, con strumenti di pagamento elettronici. Gli aderenti possono partecipare e "
    "visualizzare la graduatoria mediante l'applicazione APP IO.\n"
    "Sul sito istituzionale https://io.italia.it/cashback/ sono disponibili l'applicazione e le Faq.")


def test_17242_ratio_azienda_matches_form():
    f = extract(S / "17242.pdf")
    assert (f.codice, f.servizio, f.numero_rivista) == ("17242", "Ratio Azienda", "Ratio Azienda 1/2021")
    assert (f.numero_pagina_rivista, f.numero_pagine_articolo, f.data_pubblicazione) == (25, 4, "2020-12-23")
    assert (f.settore, f.tematica) == ("Ratio Azienda", "Fisco e amministrazione")
    # as printed in the PAROLE CHIAVE box (no table in tests; with the DB they take the tblkeyword spelling)
    assert set(f.parole_chiave) == {"accertamento", "scrittura contabile", "avviso di accertamento", "contabilità"}
    assert f.sintesi == ("Passaggi previsti a seguito della notifica di un avviso di accertamento "
                         "e le procedure contabili da adottare.")
    # Sintesi + Parole chiave (+ Gold) with no punctuation
    assert f.testo_per_ricerca.startswith("Passaggi previsti a seguito della notifica")
    assert "adottare accertamento" in f.testo_per_ricerca
    assert not any(ch in f.testo_per_ricerca for ch in ".,;:'()")


def test_17172_ratio_matches_form():
    f = extract(S / "17172-1.pdf")
    assert (f.codice, f.servizio, f.numero_rivista) == ("17172-1", "Ratio", "Ratio 1/2021")
    assert (f.numero_pagina_rivista, f.data_pubblicazione) == (35, "2020-12-15")
    assert (f.settore, f.tematica) == ("imposte e tasse", "IMPOSTE DIRETTE")     # as printed (no capitalisation)
    assert f.sintesi.replace("’", "'") == FORM_17172_SINTESI      # quotes kept as printed in the PDF


@pytest.mark.parametrize("name,code,page", [("13441.pdf", "13441", 28), ("22548.pdf", "22548", 30),
                                            ("27628-ai.pdf", "27628-ai", 19), ("27979_web.pdf", "27979", 34)])
def test_footer_on_other_magazines(name, code, page):
    f = extract(S / name)
    assert (f.codice, f.numero_pagina_rivista) == (code, page)
    assert f.data_pubblicazione and f.servizio


class FakeLLM:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def complete_json(self, system, user):
        self.prompts.append(user)
        return self.answer


def test_llm_output_is_validated_against_lists():
    fake = FakeLLM({"parole_chiave_gold": ["Imposte e tasse"],
                    "famiglie": ["iva", "Famiglia inventata"],          # case fixed, invented value dropped
                    "presenza_di_esempi": ["Tavole-Esempi"],
                    "parole_chiave": ["cashback", "PagoPA", "lotteria scontrini"],
                    "confidence": {"famiglie": 0.9}})
    f = extract(S / "17172-1.pdf", llm=fake)
    assert f.parole_chiave_gold == ["Imposte e tasse"]
    assert f.famiglie == ["IVA"]
    assert "Famiglia inventata" in f.meta["famiglie"].note
    assert f.meta["famiglie"].confidence <= 0.75            # LLM output always reviewed
    assert f.parole_chiave[0] == "cashback"                 # no table in tests -> kept as returned
    assert "parole_chiave" in fake.prompts[0]               # asked only because the PDF has no keyword box


def test_llm_not_asked_for_fields_in_pdf():
    fake = FakeLLM({"parole_chiave_gold": [], "famiglie": [], "presenza_di_esempi": []})
    extract(S / "17242.pdf", llm=fake)
    first_line = fake.prompts[0].splitlines()[0]
    assert "parole_chiave\"" not in first_line.replace("parole_chiave_gold", "")
    assert "sintesi" not in first_line


def test_llm_failure_keeps_rule_results():
    class Broken:
        def complete_json(self, *a):
            raise RuntimeError("429 forever")
    f = extract(S / "17242.pdf", llm=Broken())
    assert f.codice == "17242" and f.meta["famiglie"].source == "missing"


def test_prompt_fits_free_tier():
    from ratio_extractor.pdf_parser import parse_pdf
    a = parse_pdf(S / "22548.pdf")                           # longest sample (7 pages)
    p = build_user_prompt({"text": a.full_text, "title": a.title}, ["famiglie", "parole_chiave"],
                          {"famiglie": ["x"] * 47}, load_examples())
    approx_tokens = (len(SYSTEM_PROMPT) + len(p)) / 3.5
    assert approx_tokens < 5000, approx_tokens


def test_16625_ratio_in_tasca_book():
    f = extract(S / "16625-ncci-2026.pdf")
    assert f.codice == "16625-ncci-2026"
    assert f.titolo == "ADEGUATO ASSETTO AMMINISTRATIVO DELLE PMI"
    assert f.servizio == "Ratio in Tasca Codice della crisi d'impresa"
    assert f.numero_rivista == "Ratio in Tasca Codice della crisi d'impresa 1/2026"
    assert f.capitolo == "PARTE II - Disposizioni di carattere societario"
    assert f.sezione == "Cap. 1 - Adeguati assetti organizzativi"
    assert (f.settore, f.tematica, f.numero_pagina_rivista) == ("Disposizioni di carattere societario", "PARTE II", 68)
    assert "effettuare la verifica" in f.sintesi and "¿" not in f.sintesi     # ligatures repaired
    assert f.sintesi.splitlines()[1].startswith("Il D. Lgs. 12.01.2019")      # right column after left


def test_rassegna_aggiornamenti_fixed_rules():
    f = extract(S / "rassegna_rit_231-2_2026.pdf", llm=FakeLLM({}))
    svc = "Ratio in Tasca Modelli Organizzativi D.Lgs. 231"
    assert (f.codice, f.servizio, f.settore) == ("rassegna_rit_231-2_2026", svc, svc)
    assert f.numero_rivista == svc + " 1/2026"
    assert (f.capitolo, f.sezione, f.tematica) == (
        "Rassegna aggiornamenti Modelli Organizzativi D.Lgs. 231", "Rassegna aggiornamenti", "Aggiornamento")
    assert (f.numero_pagina_rivista, f.numero_pagine_articolo) == (0, 0)
    assert f.sintesi.startswith("Sintesi dei principali aggiornamenti")
    assert f.parole_chiave == []
    assert not hasattr(f, "aggiornamento_rit") or "aggiornamento_rit" not in f.model_fields


# ---------------- LLM fallback for fields the rules could not find ----------------
def test_missing_fields_are_sent_to_llm_and_grounded(monkeypatch):
    """Simulate a PDF where the rules miss title and page number: the LLM fills them, checked against the PDF."""
    import ratio_extractor.pipeline as pl
    real = pl.parse_pdf

    def broken_parse(p):
        a = real(p)
        a.title, a.first_page_number = None, None
        return a
    monkeypatch.setattr(pl, "parse_pdf", broken_parse)
    fake = FakeLLM({"parole_chiave_gold": [], "famiglie": [], "presenza_di_esempi": [],
                    "titolo": "Riflessi della lite fiscale nelle scritture contabili",
                    "numero_pagina_rivista": 25, "autori": ["Mario Rossi"]})
    f = extract(S / "17242.pdf", llm=fake)
    asked = fake.prompts[0].splitlines()[0]
    assert "titolo" in asked and "numero_pagina_rivista" in asked
    assert "autori" not in asked                                       # Ratio Azienda: default author, AI not asked
    assert f.titolo.startswith("Riflessi") and f.meta["titolo"].source == "llm"
    assert f.numero_pagina_rivista == 25 and f.meta["numero_pagina_rivista"].source == "llm"
    assert f.autori == ["Ratio Azienda Redazione"]                    # the invented "Mario Rossi" is never used


def test_invented_date_is_discarded():
    fake = FakeLLM({"data_pubblicazione": "2026-10-30", "parole_chiave_gold": [], "famiglie": [],
                    "presenza_di_esempi": []})
    f = extract(S / "16625-ncci-2026.pdf", llm=fake)          # Ratio in Tasca: no date printed
    assert "data_pubblicazione" in fake.prompts[0].splitlines()[0]
    assert f.data_pubblicazione is None and "discarded" in f.meta["data_pubblicazione"].note


def test_found_fields_are_not_sent_again():
    fake = FakeLLM({"parole_chiave_gold": [], "famiglie": [], "presenza_di_esempi": []})
    extract(S / "17172-1.pdf", llm=fake)
    asked = fake.prompts[0].splitlines()[0]
    for f in ("codice", "titolo", "servizio", "numero_rivista", "data_pubblicazione", "sintesi", "tematica", "settore"):
        assert f'"{f}"' not in asked


# ---------------- Groq client: fallback and cut-off answers (mocked API) ----------------
def _api_error(cls, status, msg):
    import httpx
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls(msg, response=httpx.Response(status, request=req), body={"error": {"message": msg}})


class _Resp:
    def __init__(self, content, finish="stop"):
        from types import SimpleNamespace as NS
        self.choices = [NS(message=NS(content=content), finish_reason=finish)]


def test_llm_switches_to_fallback_and_reports_error(monkeypatch):
    import openai
    from ratio_extractor.llm import LLMClient
    llm = LLMClient(api_key="test", model="openai/gpt-oss-120b", fallback_model="openai/gpt-oss-20b", provider="groq")
    calls = []

    def fake_request(model, system, user):
        calls.append(model)
        if model == "openai/gpt-oss-120b":
            raise _api_error(openai.NotFoundError, 404, "model_not_found")
        return _Resp('{"famiglie": ["IVA"]}')
    monkeypatch.setattr(llm, "_request", fake_request)
    assert llm.complete_json("s", "u") == {"famiglie": ["IVA"]}
    assert calls == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]


def test_llm_retries_cut_off_answer(monkeypatch):
    from ratio_extractor.llm import LLMClient
    llm = LLMClient(api_key="test", model="openai/gpt-oss-120b", fallback_model=None, provider="groq")
    answers = iter([_Resp('{"famig', "length"), _Resp('{"ok": true}')])
    monkeypatch.setattr(llm, "_request", lambda *a: next(answers))
    assert llm.complete_json("s", "u") == {"ok": True}


def test_reasoning_effort_sent_to_gpt_oss(monkeypatch):
    from ratio_extractor.llm import LLMClient
    llm = LLMClient(api_key="test", provider="groq")
    seen = {}
    monkeypatch.setattr(llm.client.chat.completions, "create", lambda **kw: seen.update(kw) or _Resp("{}"))
    llm.complete_json("s", "u")
    assert seen["model"] == "openai/gpt-oss-120b"
    assert seen["extra_body"] == {"reasoning_effort": "low"} and seen["max_completion_tokens"] >= 4000


def test_27852_ratio_azienda_without_keyword_box():
    f = extract(S / "27852.pdf")
    assert (f.codice, f.servizio, f.numero_rivista) == ("27852", "Ratio Azienda", "Ratio Azienda 11/2026")
    assert (f.tematica, f.settore, f.numero_pagina_rivista) == ("Sicurezza e ambiente", "Ratio Azienda", 54)
    assert f.titolo.startswith("PARCO AGRIVOLTAICO")             # as printed
    assert f.sintesi.startswith("La realizzazione di un parco agrivoltaico")
    assert f.parole_chiave == []                       # no box -> the LLM will propose them


# ---------------- search fields, flags, database ----------------
def test_search_text_has_keywords_gold_and_no_signs():
    fake = FakeLLM({"parole_chiave_gold": ["Imposte e tasse"], "famiglie": ["IVA"], "presenza_di_esempi": [],
                    "parole_chiave": ["Cashback", "Lotteria scontrini"]})
    f = extract(S / "17172-1.pdf", llm=fake)
    t = f.testo_per_ricerca
    assert t.startswith("Con D M 24 11 2020 il Ministero dell Economia")
    assert t.endswith("Cashback Lotteria scontrini Imposte e tasse")
    assert "https" in t and "://" not in t and "€" not in f.testo_intero_per_ricerca
    assert "  " not in f.testo_intero_per_ricerca


def test_no_flags_or_ubiquita_in_output():
    out = extract(S / "17242.pdf").to_form_json()
    for gone in ("ubiquita", "ratio_sfera", "pubblicato", "aggiornamento_rit", "gratuito",
                 "box_notizie", "fatturato", "inviato_estratto_conto", "articolo_top"):
        assert gone not in out


def test_27979_tourism_is_not_ratio_azienda():
    from ratio_extractor.pdf_parser import parse_pdf
    a = parse_pdf(S / "27979_web.pdf")
    assert a.template == "generic" and a.theme_raw is None and not a.synthesis


# ---------------- every AI value must exist in its table ----------------
def test_keyword_candidates_come_from_tblkeyword_in_text():
    from ratio_extractor.pdf_parser import parse_pdf
    from ratio_extractor.pipeline import keyword_candidates
    text = parse_pdf(S / "17242.pdf").full_text
    c = keyword_candidates(text, ["Accertamento", "Avviso di accertamento", "Cashback", "IVA", "Ricorso"])
    assert "Avviso di accertamento" in c and "Accertamento" in c and "Ricorso" in c
    assert "Cashback" not in c                                     # not in the article


@pytest.mark.parametrize("raw,expected", [("riÀesso", "riflesso"), ("CONTINUITÀ AZIENDALE", "CONTINUITÀ AZIENDALE"),
                                          ("veri¿ca", "verifica"), ("l’art. “5G”", "l’art. “5G”")])
def test_glyph_repair_keeps_real_letters_and_quotes(raw, expected):
    from ratio_extractor.pdf_parser import norm_quotes
    assert norm_quotes(raw) == expected


def test_ratio_azienda_unsigned_gets_redazione():
    f = extract(S / "27852.pdf")
    assert f.autori == ["Ratio Azienda Redazione"] and f.meta["autori"].source == "default"
    assert "autori" in f.needs_review() or f.meta["autori"].confidence < 0.8
    g = extract(S / "17172-1.pdf")                           # other services: no default author
    assert g.autori == []


# ---------------- second service: Word article -> titolo, alias, testo intero ----------------
@pytest.mark.parametrize("title,alias", [
    ("INL: formazione in materia di salute e sicurezza sul lavoro", "inl-formazione-in-materia-di-salute-e-sicurezza-sul-lavoro"),
    ("Restare fedeli a sé stessi", "restare-fedeli-a-se-stessi"),
    ("Dinamiche negative per industria (Istat)", "dinamiche-negative-per-industria-istat"),
    ("Cartella consegnata a familiare presume la conoscenza dell'atto", "cartella-consegnata-a-familiare-presume-la-conoscenza-dellatto"),
    ("Agricoltura 4.0, più risorse per gli investimenti dal 2027", "agricoltura-40-piu-risorse-per-gli-investimenti-dal-2027"),
    ("S.r.l. inattiva in visura: è possibile emettere regolarmente fattura?", "srl-inattiva-in-visura-e-possibile-emettere-regolarmente-fattura"),
    ("Eurozona, i consumi si fermano: vendite al dettaglio -0,7% a settembre", "eurozona-i-consumi-si-fermano-vendite-al-dettaglio-07-a-settembre"),
    ("Nel 2027 si compensa solo 1/10 dei crediti superbonus 2023", "nel-2027-si-compensa-solo-110-dei-crediti-superbonus-2023"),
    ("Call internazionale Loacker per start-up dell'Agrifoodtech", "call-internazionale-loacker-per-start-up-dellagrifoodtech"),
])
def test_alias_like_the_back_office(title, alias):
    from ratio_extractor.articolo_quotidiano import make_alias
    assert make_alias(title) == alias


def test_articolo_quotidiano_sample():
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    a = extract_articolo_quotidiano(S / "rq-example.docx")
    assert a.titolo == "Hai ritirato la raccomandata? La notifica è valida"
    assert a.alias == "hai-ritirato-la-raccomandata-la-notifica-e-valida"
    assert a.sintesi.startswith("Ancora un intervento sulla notifica postale")
    t = a.testo_intero
    assert t.startswith("<p>Nel difficile e complicato rapporto")               # no title, no summary
    assert "Hai ritirato" not in t and "Ancora un intervento" not in t
    assert "<strong>sentenza 23.10.2026, n. 27642,</strong>" in t
    assert "&rsquo;" in t and "&agrave;" in t and "<br>" in t and "<br />" not in t
    assert all(ord(c) < 128 for c in t)                                         # accents as entities
    assert t.endswith("</p>")


def test_articolo_quotidiano_api():
    from fastapi.testclient import TestClient
    from ratio_extractor.api import app
    r = TestClient(app).post("/extract-articolo-quotidiano", files={"file": ("rq-example.docx", open(S / "rq-example.docx", "rb"),
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200 and r.json()["alias"] == "hai-ritirato-la-raccomandata-la-notifica-e-valida"



# ---------------- providers, health, logging, API ----------------
@pytest.mark.parametrize("provider,base,model", [
    ("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    ("openai", None, "gpt-5.6-terra"),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-3.8-flash")])
def test_provider_settings(monkeypatch, provider, base, model):
    from ratio_extractor.config import llm_settings
    for k in ("LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "GROQ_MODEL", "LLM_TEMPERATURE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv({"groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}[provider], "k-123")
    s = llm_settings()
    assert (s.provider, s.base_url, s.model, s.api_key) == (provider, base, model, "k-123")
    assert (s.temperature is None) == (provider == "openai")       # OpenAI reasoning models: default temperature


def test_request_shape_per_provider(monkeypatch):
    from ratio_extractor.llm import LLMClient
    seen = {}
    for prov, model in (("openai", "gpt-5.6-terra"), ("gemini", "gemini-3.8-flash")):
        c = LLMClient(api_key="k", provider=prov, model=model)
        monkeypatch.setattr(c.client.chat.completions, "create", lambda **kw: seen.update({prov: kw}) or _Resp("{}"))
        c.complete_json("s", "u")
    assert "temperature" not in seen["openai"] and "max_completion_tokens" in seen["openai"]
    assert seen["gemini"]["max_tokens"] >= 4000 and seen["gemini"]["extra_body"] == {"reasoning_effort": "low"}
    assert all(kw["response_format"] == {"type": "json_object"} for kw in seen.values())


def test_unknown_provider_is_rejected(monkeypatch):
    from ratio_extractor.config import llm_settings
    with pytest.raises(ValueError):
        llm_settings("mistral")


def test_health_endpoints(monkeypatch):
    from fastapi.testclient import TestClient
    from ratio_extractor.api import app
    for k in ("LLM_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    c = TestClient(app)
    assert c.get("/health").json()["status"] == "ok"
    r = c.get("/health/ready?force_llm=true")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "degraded"          # no DB, no key: still usable
    assert body["checks"]["files"]["status"] == "ok"
    assert body["checks"]["database"]["status"] == "degraded" and body["checks"]["llm"]["status"] == "degraded"
    assert r.headers["X-Request-ID"]


def test_health_down_when_data_missing(monkeypatch, tmp_path):
    import ratio_extractor.health as h
    monkeypatch.setattr(h, "DATA_DIR", tmp_path)
    assert h.readiness()["status"] == "down"


def test_upload_checks_and_request_id():
    from fastapi.testclient import TestClient
    from ratio_extractor.api import app
    c = TestClient(app)
    r = c.post("/extract-articolo?use_llm=false", files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
               headers={"X-Request-ID": "abc123"})
    assert r.status_code == 400 and r.headers["X-Request-ID"] == "abc123"
    r = c.post("/extract-articolo?use_llm=false", files={"file": ("17242.pdf", open(S / "17242.pdf", "rb"), "application/pdf")})
    assert r.status_code == 200 and r.json()["form"]["codice"] == "17242"


def test_json_logs_have_fields_and_no_text(capsys):
    import json, logging
    from ratio_extractor.logging_setup import JsonFormatter, event, request_id
    rec_log = logging.getLogger("ratio_extractor.testjson")
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    from ratio_extractor.logging_setup import _ContextFilter
    handler.addFilter(_ContextFilter())
    rec_log.addHandler(handler)
    rec_log.setLevel(logging.INFO)
    tok = request_id.set("req-1")
    event(rec_log, "articolo extracted", code="17242", duration_ms=812)
    request_id.reset(tok)
    line = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert line["msg"] == "articolo extracted" and line["code"] == "17242" and line["request_id"] == "req-1"



def test_provider_specific_settings_win(monkeypatch):
    """Switching provider must never send one provider's key or model to another."""
    from ratio_extractor.config import llm_settings
    monkeypatch.setenv("LLM_API_KEY", "openai-key")
    monkeypatch.setenv("LLM_MODEL", "gpt-5.6-terra")
    monkeypatch.setenv("GROQ_API_KEY", "groq-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    g = llm_settings("groq")
    assert (g.api_key, g.model) == ("groq-key", "openai/gpt-oss-120b")
    o = llm_settings("openai")
    assert (o.api_key, o.model) == ("openai-key", "gpt-5.6-terra")      # no OPENAI_* set: generic LLM_* used
    monkeypatch.setenv("OPENAI_REASONING_EFFORT", "high")
    assert llm_settings("openai").reasoning_effort == "high" and llm_settings("groq").reasoning_effort == "low"


# ---------------- extract articolo quotidiano: every layout the editors send ----------------
def _docx(tmp_path, name, build):
    import docx
    d = docx.Document()
    build(d)
    p = tmp_path / name
    d.save(p)
    return p


def _para(d, text, bold=False, italic=False, style=None):
    p = d.add_paragraph(style=style)
    r = p.add_run(text)
    r.bold, r.italic = bold, italic
    return p


def _form(d, labels):
    for label, hint, text in labels:
        d.add_paragraph(label)
        _para(d, hint, italic=True)
        cell = d.add_table(rows=1, cols=1).cell(0, 0)
        for i, t in enumerate(text if isinstance(text, list) else [text]):
            (cell.paragraphs[0] if i == 0 else cell.add_paragraph()).add_run(t)


def test_quotidiano_bold_summary(tmp_path):
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    f = _docx(tmp_path, "x.docx", lambda d: (_para(d, "Cedolare secca e imprese", bold=True),
                                             _para(d, "L’opzione spetta al locatore privato.", bold=True),
                                             _para(d, "La cedolare secca si applica anche…")))
    a = extract_articolo_quotidiano(f)
    assert (a.titolo, a.sintesi, a.layout) == ("Cedolare secca e imprese", "L’opzione spetta al locatore privato.", "free text")
    assert a.testo_intero.startswith("<p>La cedolare") and not a.warnings


def test_quotidiano_bold_italic_summary_and_signature(tmp_path):
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    f = _docx(tmp_path, "x.docx", lambda d: (_para(d, "METODO COMPARATIVO SOLO CON ATTI IN CHIARO", bold=True),
                                             _para(d, "L’utilizzo del metodo comparativo è legittimo.", bold=True, italic=True),
                                             _para(d, "Una recente ordinanza della Corte."), _para(d, ""),
                                             _para(d, "Stefano Natali", bold=True)))
    a = extract_articolo_quotidiano(f)
    assert a.titolo == "METODO COMPARATIVO SOLO CON ATTI IN CHIARO"          # kept as written
    assert a.sintesi.startswith("L’utilizzo") and a.autore == "Stefano Natali"
    assert "Natali" not in a.testo_intero and a.testo_intero.endswith("Corte.</p>")


def test_quotidiano_title_style(tmp_path):
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    f = _docx(tmp_path, "x.docx", lambda d: (_para(d, "ZES UNICA: IL CAMBIO SEDE NON FA PERDERE L’AGEVOLAZIONE", style="Title"),
                                             _para(d, "Con la risposta 232/2026 l'Agenzia ammette…", italic=True),
                                             _para(d, "Con la risposta all’interpello…")))
    a = extract_articolo_quotidiano(f)
    assert a.alias == "zes-unica-il-cambio-sede-non-fa-perdere-lagevolazione" and a.sintesi and not a.warnings


def test_quotidiano_author_first_and_no_title(tmp_path):
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    f = _docx(tmp_path, "La motivazione per relationem secondo la Cassazione.docx",
              lambda d: (_para(d, "Dott. Luciano Sorgato", style="Heading 4"),
                         _para(d, "La Cassazione indica quando la motivazione è legittima."),
                         _para(d, "La Cassazione rappresenta come…"), _para(d, "Luciano Sorgato"), _para(d, ".")))
    a = extract_articolo_quotidiano(f)
    assert a.autore == "Dott. Luciano Sorgato"
    assert a.titolo == "La motivazione per relationem secondo la Cassazione"   # from the file name, with a warning
    assert a.sintesi.startswith("La Cassazione indica") and a.warnings
    assert a.testo_intero == "<p>La Cassazione rappresenta come&hellip;</p>"


@pytest.mark.parametrize("summary_label", ["Sintesi", "Sottotitolo"])
def test_quotidiano_template_form(tmp_path, summary_label):
    from ratio_extractor.articolo_quotidiano import extract_articolo_quotidiano
    f = _docx(tmp_path, "pezzo.docx", lambda d: _form(d, [
        ("Titolo", "[max 70 caratteri, spazi inclusi]", "Prodotti difettosi: nuove responsabilità"),
        (summary_label, "[max 240 caratteri, spazi inclusi]", "Dal 9 dicembre 2026 le nuove regole."),
        ("Approfondimento", "[max 3.500 caratteri, spazi inclusi]", ["Il decreto legislativo 211.", "Secondo paragrafo."])]))
    a = extract_articolo_quotidiano(f)
    assert a.layout == "template form"
    assert a.titolo == "Prodotti difettosi: nuove responsabilità"
    assert a.alias == "prodotti-difettosi-nuove-responsabilita"
    assert a.sintesi == "Dal 9 dicembre 2026 le nuove regole."
    assert a.testo_intero == "<p>Il decreto legislativo 211.</p>\n<p>Secondo paragrafo.</p>"
    assert "max" not in a.testo_intero and "Titolo" not in a.testo_intero


def test_quotidiano_doc_without_converter(tmp_path, monkeypatch):
    import ratio_extractor.articolo_quotidiano as aq
    monkeypatch.setattr(aq.shutil, "which", lambda name: None)
    monkeypatch.setattr(aq.os.path, "exists", lambda p: False)
    f = tmp_path / "old.doc"
    f.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 100)
    with pytest.raises(ValueError, match="save it as .docx"):
        aq.extract_articolo_quotidiano(f)


def test_quotidiano_api_rejects_other_files():
    from fastapi.testclient import TestClient
    from ratio_extractor.api import app
    r = TestClient(app).post("/extract-articolo-quotidiano", files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and ".doc" in r.json()["detail"]


@pytest.mark.skipif(not os.environ.get("RQ_EXAMPLES"), reason="set RQ_EXAMPLES to a folder of Word examples")
def test_quotidiano_examples_folder():
    """RQ_EXAMPLES=C:\\...\\Fw_ R_ Richiesta esempi Ratio Quotidiano pytest -k examples_folder"""
    from ratio_extractor.articolo_quotidiano import _inputs, extract_articolo_quotidiano
    files = _inputs([os.environ["RQ_EXAMPLES"]])
    assert files
    for f in files:
        a = extract_articolo_quotidiano(f)
        assert a.titolo and a.alias and a.testo_intero.startswith("<"), f.name
        assert "[max" not in a.testo_intero and all(ord(c) < 128 for c in a.testo_intero), f.name
