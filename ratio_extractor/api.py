"""HTTP API for the bigger project:  uvicorn ratio_extractor.api:app

Services
    POST /extract-articolo              PDF  -> back-office form (rules + database lists + LLM)
    POST /extract-articolo-quotidiano   DOCX/DOC -> titolo, alias, sintesi, testo_intero, autore
Health
    GET  /health                        liveness (no external calls)
    GET  /health/ready                  database, LLM provider, lists, data files (200 ok/degraded, 503 down)

Every response carries X-Request-ID (taken from the request header or generated); every log line has it too.
"""
from __future__ import annotations

import logging
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from .config import REVIEW_THRESHOLD, VERSION, llm_settings
from .logging_setup import configure, event, request_id

configure()
log = logging.getLogger("ratio_extractor.api")
app = FastAPI(title="Ratio extractor", version=VERSION,
              description="extract articolo (PDF) and extract articolo quotidiano (DOCX)")
_llm = None
MAX_UPLOAD_MB = 25


def get_llm():
    global _llm
    if _llm is None:
        from .llm import LLMClient
        _llm = LLMClient()
    return _llm


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    token = request_id.set(rid)
    t0 = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("unhandled error")
        response = JSONResponse({"detail": "internal error", "request_id": rid}, status_code=500)
    duration = int((time.monotonic() - t0) * 1000)
    response.headers["X-Request-ID"] = rid
    if request.url.path != "/health":                       # liveness probes would flood the log
        event(log, "request", method=request.method, path=request.url.path,
              status=response.status_code, duration_ms=duration)
    request_id.reset(token)
    return response


async def _save_upload(file: UploadFile, folder: str, types: dict[str, bytes]) -> Path:
    """types: allowed extension -> magic bytes the file must start with."""
    first = next(iter(types))
    name = Path(file.filename or f"upload{first}").name
    suffix = next((s for s in types if name.lower().endswith(s)), None)
    if suffix is None:
        raise HTTPException(400, f"Upload a {' or '.join(types)} file")
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File larger than {MAX_UPLOAD_MB} MB")
    if not data.startswith(types[suffix]):                    # real file type, not only the extension
        raise HTTPException(400, f"{name} is not a valid {suffix} file")
    path = Path(folder, name)                                 # keep the name: it is a fallback for the code
    path.write_bytes(data)
    return path


@app.get("/health")
def health():
    return {"status": "ok", "version": VERSION}


@app.get("/health/ready")
def health_ready(force_llm: bool = Query(False, description="skip the 60 s cache of the LLM check")):
    from .health import readiness
    report = readiness(force_llm)
    if report["status"] != "ok":
        event(log, "health not ok", logging.WARNING, status=report["status"],
              failing={k: v["status"] for k, v in report["checks"].items() if v["status"] != "ok"})
    return JSONResponse(report, status_code=503 if report["status"] == "down" else 200)


@app.post("/extract-articolo")
async def extract_articolo_endpoint(file: UploadFile = File(...), use_llm: bool = Query(True)):
    """extract articolo: PDF -> back-office form."""
    from .pipeline import extract_articolo
    from .taxonomy import refresh_taxonomy
    with tempfile.TemporaryDirectory() as d:
        path = await _save_upload(file, d, {".pdf": b"%PDF"})
        try:
            refresh_taxonomy()                             # every request starts from the database
            form = extract_articolo(path, llm=get_llm() if use_llm else None)
        except RuntimeError as e:
            event(log, "extract articolo failed", logging.ERROR, file=path.name, error=str(e)[:300])
            raise HTTPException(503, str(e))
    return {"form": form.to_form_json(), "ids": form.ids,
            "meta": {k: m.model_dump() for k, m in form.meta.items()},
            "needs_review": form.needs_review(REVIEW_THRESHOLD),
            "llm": {"provider": llm_settings().provider, "model": llm_settings().model} if use_llm else None}


@app.post("/extract-articolo-quotidiano")
async def extract_articolo_quotidiano_endpoint(file: UploadFile = File(...)):
    """extract articolo quotidiano: Word article (.docx/.doc) -> titolo, alias, sintesi, testo_intero
    (HTML as in tbldocumenti), autore, layout, warnings."""
    from .articolo_quotidiano import extract_articolo_quotidiano
    with tempfile.TemporaryDirectory() as d:
        path = await _save_upload(file, d, {".docx": b"PK",                    # a .docx is a zip file
                                                  ".doc": bytes.fromhex("D0CF11E0A1B11AE1")})  # old Word
        try:
            return asdict(extract_articolo_quotidiano(path))
        except Exception as e:
            event(log, "extract articolo quotidiano failed", logging.ERROR, file=path.name, error=str(e)[:300])
            raise HTTPException(422, f"cannot read {path.name}: {e}")
