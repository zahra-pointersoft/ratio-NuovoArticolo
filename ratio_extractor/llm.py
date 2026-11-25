"""LLM client (Groq / OpenAI / Gemini through one OpenAI-compatible API) for the fields that need understanding."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .config import DATA_DIR, LLM_MAX_CHARS, PROVIDERS, llm_settings
from .logging_setup import event

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """Sei un redattore esperto di Ratio (Centro Studi Castelli), editore italiano di riviste fiscali,
contabili e del lavoro per commercialisti. Il tuo compito è classificare un articolo per il back office.

Regole:
- Rispondi SOLO con un oggetto JSON valido, senza testo prima o dopo.
- Per i campi con un elenco di valori ammessi usa SOLO valori presi esattamente da quell'elenco.
  Se nessun valore è adatto restituisci una lista vuota. Non inventare valori.
- "parole_chiave": 3-6 parole chiave scelte SOLO dall'elenco di parole chiave esistenti fornito
  (sono le voci del database che compaiono nel testo). Scegli le più specifiche e centrali per l'argomento.
  Scrivile esattamente come nell'elenco.
- "parole_chiave_gold": di solito 1 valore, la macro-area dell'articolo.
- "famiglie": 1-2 valori.
- "presenza_di_esempi": solo se l'articolo contiene davvero quel tipo di contenuto
  (es. "Scritture" se ci sono scritture contabili dare/avere, "Tavole-Esempi" per schemi/tabelle ed esempi numerici,
  "Modulistica"/"Contratti"/"Fattura" se c'è un fac-simile). Altrimenti lista vuota.
- "sintesi" (solo se richiesta): 1-3 frasi in italiano che riassumono l'articolo, stile neutro.
- Per gli altri campi richiesti (dati che di solito si leggono nel PDF) rispondi SOLO con informazioni
  presenti nel testo, nell'intestazione o nel piè di pagina. Se il dato non c'è, restituisci null.
  Non dedurre e non inventare autori, date, numeri di pagina o codici.
- "confidence": per ogni campo restituito un numero tra 0 e 1."""

FIELD_SPECS = {
    "parole_chiave_gold": "lista di valori dall'elenco ammesso",
    "famiglie": "lista di valori dall'elenco ammesso",
    "presenza_di_esempi": "lista di valori dall'elenco ammesso (vuota se non pertinente)",
    "parole_chiave": "lista di 3-6 valori dall'elenco di parole chiave esistenti",
    "sintesi": "stringa, 1-3 frasi",
    "codice": "stringa: codice dell'articolo come stampato nel piè di pagina (es. 17242, 17172-1), altrimenti null",
    "titolo": "stringa: il titolo dell'articolo come stampato",
    "servizio": "stringa: nome della rivista/servizio (dall'elenco se presente)",
    "numero_rivista": "stringa nel formato '<Servizio> <numero>/<anno>' (es. 'Ratio Azienda 1/2021'), solo se numero e anno sono stampati",
    "numero_pagina_rivista": "intero: numero di pagina stampato sulla prima pagina dell'articolo",
    "data_pubblicazione": "stringa 'YYYY-MM-DD': la data 'Aggiornato al' stampata, altrimenti null",
    "settore": "stringa (dall'elenco se presente)",
    "tematica": "stringa (dall'elenco se presente)",
    "autori": "lista di nomi degli autori SOLO se stampati nell'articolo, altrimenti null",
    "capitolo": "stringa 'Parte <n> - <titolo della parte>'",
    "sezione": "stringa 'Cap. <n> - <titolo del capitolo>'",
}


def build_user_prompt(article: dict, wanted: list[str], options: dict[str, list[str]],
                      examples: list[dict]) -> str:
    ex = "\n".join(
        json.dumps({k: e[k] for k in ("title", "theme", "keywords", "gold_keywords", "families",
                                       "presence_of_examples") if k in e}, ensure_ascii=False)
        for e in examples)
    # long lists (sectors, authors: hundreds of rows) don't fit the free-tier budget:
    # they are not sent, the answer is checked against them afterwards
    opts = "\n".join(f'- "{k}" valori ammessi: {json.dumps(v, ensure_ascii=False)}'
                     for k, v in options.items() if k in wanted and v and len(v) <= MAX_LIST_IN_PROMPT)
    text = article["text"][:LLM_MAX_CHARS]
    specs = "\n".join(f'- "{w}": {FIELD_SPECS.get(w, "stringa")}' for w in wanted)
    return f"""Campi da restituire: {json.dumps(wanted)}
{specs}

Valori ammessi:
{opts or '(nessun elenco: valori liberi)'}

Esempi di articoli già classificati dalla redazione:
{ex}

ARTICOLO
Servizio: {article.get('service')}
Titolo: {article.get('title')}
Tematica: {article.get('theme')}
Settore: {article.get('sector')}
Sommario: {article.get('sommario')}
Riferimenti normativi: {article.get('legal_refs')}
Sintesi: {article.get('synthesis')}
Indizi sugli esempi (conteggi nel testo): {article.get('example_hints')}
Nome file: {article.get('file_name')}

Intestazione e piè di pagina:
\"\"\"{article.get('margins', '')[:1500]}\"\"\"

Testo (inizio):
\"\"\"{text}\"\"\"

Rispondi con JSON: {{{", ".join(f'"{w}": ...' for w in wanted)}, "confidence": {{...}}}}"""


MAX_LIST_IN_PROMPT = 150


class LLMClient:
    """One OpenAI-compatible client for Groq, OpenAI and Gemini (choose with LLM_PROVIDER)."""

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 fallback_model: str | None = "__default__", provider: str | None = None):
        from openai import OpenAI

        self.settings = llm_settings(provider, model)
        if api_key:
            self.settings.api_key = api_key
        if fallback_model != "__default__":
            self.settings.fallback_model = fallback_model
        if not self.settings.api_key:
            raise RuntimeError(f"No API key for {self.settings.provider}: set LLM_API_KEY "
                               f"(or {PROVIDERS[self.settings.provider]['key_env']}).")
        self.client = OpenAI(api_key=self.settings.api_key, base_url=self.settings.base_url,
                             timeout=self.settings.timeout, max_retries=0)
        self.provider = self.settings.provider
        self.model = self.settings.model
        self.fallback_model = self.settings.fallback_model
        self.last_usage: dict = {}

    def _request(self, model: str, system: str, user: str):
        s = self.settings
        kwargs = dict(model=model, response_format={"type": "json_object"},
                      messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        if s.provider == "gemini":
            kwargs["max_tokens"] = s.max_completion_tokens
        else:
            kwargs["max_completion_tokens"] = s.max_completion_tokens
        if s.temperature is not None:
            kwargs["temperature"] = s.temperature
        if s.uses_reasoning(model):                              # thinking counts against the output budget
            kwargs["extra_body"] = {"reasoning_effort": s.reasoning_effort}
        return self.client.chat.completions.create(**kwargs)

    def complete_json(self, system: str, user: str) -> dict:
        import openai

        model, delay, bad_json = self.model, 4.0, 0
        for attempt in range(1, self.settings.max_retries + 1):
            t0 = time.monotonic()
            try:
                resp = self._request(model, system, user)
                content = resp.choices[0].message.content or ""
                if resp.choices[0].finish_reason == "length":
                    raise ValueError("answer cut off (max tokens reached)")
                data = json.loads(content)
                u = getattr(resp, "usage", None)
                self.last_usage = {"provider": self.provider, "model": model, "attempts": attempt,
                                   "duration_ms": int((time.monotonic() - t0) * 1000),
                                   "prompt_tokens": getattr(u, "prompt_tokens", None),
                                   "completion_tokens": getattr(u, "completion_tokens", None)}
                event(log, "llm call ok", **self.last_usage)
                return data
            except openai.RateLimitError as e:          # 429: limit hit -> wait and retry
                wait = _retry_after(e) or delay
                event(log, "llm rate limited", logging.WARNING, provider=self.provider, model=model,
                      attempt=attempt, wait_s=round(wait, 1))
                time.sleep(wait)
                delay = min(delay * 2, 60)
            except (openai.NotFoundError, openai.PermissionDeniedError, openai.BadRequestError,
                    openai.AuthenticationError, ValueError) as e:
                msg = _error_message(e)
                event(log, "llm call failed", logging.WARNING, provider=self.provider, model=model,
                      attempt=attempt, error=msg[:300])
                if isinstance(e, openai.AuthenticationError):
                    raise RuntimeError(f"{self.provider}: invalid API key") from e
                # invalid/cut JSON: one more try with the same model, then switch
                if ("json" in msg.lower() or "cut off" in msg) and bad_json == 0:
                    bad_json += 1
                    continue
                if self.fallback_model and model != self.fallback_model:
                    event(log, "llm switching to fallback model", logging.WARNING, provider=self.provider,
                          model=self.fallback_model)
                    model, bad_json = self.fallback_model, 0
                    continue
                raise RuntimeError(f"{self.provider} model {model}: {msg}") from e
            except (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError) as e:
                event(log, "llm connection/server error", logging.WARNING, provider=self.provider, model=model,
                      attempt=attempt, error=str(e)[:200])
                time.sleep(delay)
                delay = min(delay * 2, 60)
        raise RuntimeError(f"{self.provider}: no valid answer after {self.settings.max_retries} attempts")

    def list_models(self) -> list[str]:
        return sorted(m.id for m in self.client.models.list().data)


GroqLLM = LLMClient          # old name, kept so existing scripts keep working


def _error_message(e) -> str:
    try:
        body = getattr(e, "body", None)
        if isinstance(body, dict):
            err = body.get("error", body)
            return err.get("message", str(e)) if isinstance(err, dict) else str(err)
        return str(e)
    except Exception:
        return str(e)


def _retry_after(err) -> float | None:
    try:
        return float(err.response.headers.get("retry-after"))
    except Exception:
        return None


def load_examples() -> list[dict]:
    p = Path(DATA_DIR, "examples.json")
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
