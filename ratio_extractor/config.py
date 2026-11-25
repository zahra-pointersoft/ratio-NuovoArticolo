"""All settings come from environment variables (or the .env file next to the project).

LLM provider: one OpenAI-compatible client for Groq, OpenAI and Gemini.
    LLM_PROVIDER=groq | openai | gemini        (default: groq)
    Provider-specific settings win over the generic LLM_* ones, so each provider keeps its own key/model
    and switching LLM_PROVIDER never sends one provider's key or model to another:
        key       GROQ_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY        then LLM_API_KEY
        model     GROQ_MODEL / OPENAI_MODEL / GEMINI_MODEL               then LLM_MODEL      then default below
        fallback  <PROVIDER>_FALLBACK_MODEL                               then LLM_FALLBACK_MODEL
        effort    <PROVIDER>_REASONING_EFFORT                             then LLM_REASONING_EFFORT (default low)
    LLM_BASE_URL=...                           (only for a custom / self-hosted endpoint)
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:                                    # read .env (LLM_*, DB_*, LOG_*) if present
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("RATIO_DATA_DIR", ROOT / "data"))
VERSION = "0.3.0"

# ---------------------------------------------------------------- LLM providers
# Model ids change often: check yours with  python -m ratio_extractor --list-models
PROVIDERS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "model": "openai/gpt-oss-120b",
        "fallback": "openai/gpt-oss-20b",
        "temperature": 0.1,
        "reasoning": lambda m: "gpt-oss" in m or "qwen3" in m,
    },
    "openai": {
        "base_url": None,                                   # official endpoint
        "key_env": "OPENAI_API_KEY",
        "model": "gpt-5.6-terra",
        "fallback": None,
        "temperature": None,                                # reasoning models accept only the default
        "reasoning": lambda m: m.startswith(("gpt-5", "gpt-6", "o")),
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key_env": "GEMINI_API_KEY",
        "model": "gemini-3.8-flash",
        "fallback": None,
        "temperature": 0.1,
        "reasoning": lambda m: m.startswith("gemini"),
    },
}


@dataclass
class LLMSettings:
    provider: str
    api_key: str
    base_url: str | None
    model: str
    fallback_model: str | None
    temperature: float | None
    reasoning_effort: str | None          # low / medium / high; empty = provider default
    max_completion_tokens: int
    timeout: float
    max_retries: int

    def uses_reasoning(self, model: str) -> bool:
        return bool(self.reasoning_effort) and PROVIDERS.get(self.provider, {}).get("reasoning", lambda m: False)(model)


def _env(*names: str, default: str | None = None) -> str | None:
    for n in names:
        v = os.getenv(n)
        if v not in (None, ""):
            return v
    return default


def llm_settings(provider: str | None = None, model: str | None = None) -> LLMSettings:
    provider = (provider or _env("LLM_PROVIDER", default="groq")).lower()
    if provider not in PROVIDERS:
        raise ValueError(f"LLM_PROVIDER must be one of {list(PROVIDERS)}, got {provider!r}")
    p = PROVIDERS[provider]
    P = provider.upper() + "_"                                   # GROQ_ / OPENAI_ / GEMINI_
    temp = _env(f"{P}TEMPERATURE", "LLM_TEMPERATURE")
    return LLMSettings(
        provider=provider,
        api_key=_env(p["key_env"], "LLM_API_KEY", default="") or "",
        base_url=_env(f"{P}BASE_URL", "LLM_BASE_URL", default=p["base_url"]),
        model=model or _env(f"{P}MODEL", "LLM_MODEL", default=p["model"]),
        fallback_model=_env(f"{P}FALLBACK_MODEL", "LLM_FALLBACK_MODEL", default=p["fallback"]),
        temperature=float(temp) if temp else p["temperature"],
        reasoning_effort=_env(f"{P}REASONING_EFFORT", "LLM_REASONING_EFFORT", default="low"),
        max_completion_tokens=int(_env(f"{P}MAX_COMPLETION_TOKENS", "LLM_MAX_COMPLETION_TOKENS", default="4096")),
        timeout=float(_env("LLM_TIMEOUT", default="90")),
        max_retries=int(_env("LLM_MAX_RETRIES", default="5")),
    )


# Only the start of the article goes to the LLM (keeps requests inside small rate limits).
LLM_MAX_CHARS = int(os.getenv("LLM_MAX_CHARS", "9000"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "5"))

# Below this confidence a field is highlighted for the editor.
REVIEW_THRESHOLD = float(os.getenv("REVIEW_THRESHOLD", "0.8"))

# ---------------------------------------------------------------- logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
LOG_FORMAT = os.getenv("LOG_FORMAT", "text").lower()        # text | json
LOG_FILE = os.getenv("LOG_FILE", "")                        # e.g. logs/ratio-extractor.log (rotated daily)
LOG_KEEP_DAYS = int(os.getenv("LOG_KEEP_DAYS", "30"))
