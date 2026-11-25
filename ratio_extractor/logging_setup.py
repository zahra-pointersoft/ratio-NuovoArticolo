"""Logging for production.

- LOG_FORMAT=json  one JSON object per line (for Loki / ELK / Datadog), LOG_FORMAT=text for humans
- LOG_FILE         also write to a file, rotated every midnight, LOG_KEEP_DAYS kept
- every line carries the request id of the API call (X-Request-ID), so one upload can be followed end to end
- never log article text, prompts or API keys: only codes, field names, timings and counts
"""
from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import sys
import time
from pathlib import Path

from .config import LOG_FILE, LOG_FORMAT, LOG_KEEP_DAYS, LOG_LEVEL

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_configured = False


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        if not hasattr(record, "fields"):
            record.fields = {}
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
               "level": record.levelname, "logger": record.name, "request_id": getattr(record, "request_id", "-"),
               "msg": record.getMessage()}
        out.update(getattr(record, "fields", {}) or {})
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = (f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(record.created))} {record.levelname:7} "
                f"[{getattr(record, 'request_id', '-')}] {record.name}: {record.getMessage()}")
        fields = getattr(record, "fields", {}) or {}
        if fields:
            base += "  " + " ".join(f"{k}={v}" for k, v in fields.items())
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def configure(level: str | None = None, fmt: str | None = None, log_file: str | None = None) -> None:
    """Idempotent: safe to call from the CLI and from the API."""
    global _configured
    if _configured:
        return
    formatter = JsonFormatter() if (fmt or LOG_FORMAT) == "json" else TextFormatter()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    path = log_file if log_file is not None else LOG_FILE
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.TimedRotatingFileHandler(
            path, when="midnight", backupCount=LOG_KEEP_DAYS, encoding="utf-8"))
    root = logging.getLogger("ratio_extractor")
    root.setLevel(level or LOG_LEVEL)
    root.propagate = False
    for h in handlers:
        h.setFormatter(formatter)
        h.addFilter(_ContextFilter())
        root.addHandler(h)
    _configured = True


def event(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields) -> None:
    """Structured log line: event(log, 'articolo extracted', code='17242', duration_ms=812)."""
    logger.log(level, msg, extra={"fields": fields})
