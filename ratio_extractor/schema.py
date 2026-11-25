"""Output schema: one field per input of the Ratio back-office "Nuovo articolo" form."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

Source = Literal["pdf", "llm", "default", "derived", "missing"]


class FieldInfo(BaseModel):
    source: Source
    confidence: float = Field(ge=0, le=1)
    note: str = ""


class ArticleForm(BaseModel):
    # --- required in the form (*) ---
    titolo: Optional[str] = None
    servizio: Optional[str] = None
    codice: Optional[str] = None
    numero_pagina_rivista: Optional[int] = None
    numero_pagine_articolo: Optional[int] = None
    settore: Optional[str] = None
    tematica: Optional[str] = None
    data_pubblicazione: Optional[str] = None          # ISO date: YYYY-MM-DD
    file_pdf: Optional[str] = None
    # --- optional ---
    numero_rivista: Optional[str] = None             # e.g. "Ratio Azienda 1/2021"
    capitolo: Optional[str] = None                   # only Ratio in Tasca (books)
    sezione: Optional[str] = None                    # only Ratio in Tasca (books)
    autori: list[str] = []
    totale_euro_articolo: Optional[float] = None
    parole_chiave: list[str] = []
    parole_chiave_gold: list[str] = []
    articoli_correlati: list[str] = []
    formulari: list[str] = []
    famiglie: list[str] = []
    presenza_di_esempi: list[str] = []
    video_allegati: list[str] = []
    sintesi: Optional[str] = None
    note: Optional[str] = None
    # --- subscriber search ---
    testo_per_ricerca: Optional[str] = None
    testo_intero_per_ricerca: Optional[str] = None

    # database ids of the chosen values (None = value not in the table yet)
    ids: dict[str, Any] = {}

    # where each value came from + how sure we are (for the review screen)
    meta: dict[str, FieldInfo] = {}

    def set(self, field: str, value: Any, source: Source, confidence: float, note: str = "") -> None:
        if source == "pdf" and (value is None or value == ""):
            source, confidence = "missing", 0.0          # the rule ran but found nothing
        setattr(self, field, value)
        self.meta[field] = FieldInfo(source=source, confidence=confidence, note=note)

    def to_form_json(self) -> dict:
        """Values only, ready to POST to the back office."""
        return self.model_dump(exclude={"meta", "ids"})

    def needs_review(self, threshold: float = 0.8) -> list[str]:
        return [f for f, m in self.meta.items() if m.source != "default" and m.confidence < threshold]
