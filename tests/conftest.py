"""Shared test guards."""

import pytest

from signalkit.analyst import core
from signalkit.ratelimit import RateLimiter


@pytest.fixture(autouse=True)
def _default_deployment(monkeypatch):
    """Every test starts from the public demo's settings: reviews closed, explorer
    off, and a full day's model calls left."""
    monkeypatch.delenv("SIGNAL_API_KEY", raising=False)
    monkeypatch.delenv("SIGNAL_EXPLORER", raising=False)
    monkeypatch.setattr(core, "_model_budget", RateLimiter(limit=200, window_seconds=86400))


@pytest.fixture(autouse=True)
def _no_ambient_llm_key(monkeypatch):
    """Tests must never pick up a real LLM key from the developer's shell.

    The LLM tests set SIGNAL_LLM_API_KEY explicitly after this runs.
    """
    monkeypatch.delenv("SIGNAL_LLM_API_KEY", raising=False)
    monkeypatch.delenv("SIGNAL_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("SIGNAL_LLM_MODEL", raising=False)
    monkeypatch.delenv("SIGNAL_LLM_PROVIDER", raising=False)


@pytest.fixture(autouse=True)
def _isolated_narrative_cache():
    """The narrative cache is process-global; tests must not share it."""
    core._narrative_cache.clear()
    core._narrative_cache_order.clear()
    core._validation_cache.clear()
    yield
    core._narrative_cache.clear()
    core._narrative_cache_order.clear()
    core._validation_cache.clear()
