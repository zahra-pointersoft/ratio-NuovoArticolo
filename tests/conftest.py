"""Test setup.

- Normal tests use the fixed lists in data/taxonomy.json, so they give the same result on every PC.
- Tests marked @pytest.mark.db use the REAL back-office database from .env (DB_HOST, ...):
  the lists are read fresh from the database for every test. Without DB_HOST they are skipped.
"""
import os

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "db: needs the real back-office database (DB_HOST in .env)")


AI_ENV_PREFIXES = ("LLM_", "GROQ_", "OPENAI_", "GEMINI_")


@pytest.fixture(autouse=True)
def no_personal_ai_settings(monkeypatch):
    """Tests never use the AI settings from your .env (provider, model, keys, effort)."""
    for k in list(os.environ):
        if k.startswith(AI_ENV_PREFIXES):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def lists_for_test(request, monkeypatch):
    import ratio_extractor.taxonomy as tx
    if request.node.get_closest_marker("db"):
        if not os.getenv("DB_HOST"):
            pytest.skip("DB_HOST not set: real-database test skipped")
        monkeypatch.setattr(tx, "_CURRENT", None)          # nothing kept in memory between tests
        tx.refresh_taxonomy()                               # fresh lists from the database
        yield
        return
    tax = tx._static(tx.DATA_DIR)
    tax["_ids"], tax["_source"] = {}, "taxonomy.json"
    monkeypatch.setattr(tx, "_CURRENT", tax)
    monkeypatch.delenv("DB_HOST", raising=False)
    yield
