"""Shared pytest fixtures for backend tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_call_runtime_state():
    """Isolate module-level call state so one test's leftovers cannot starve the next.

    `son/stream.py` keeps a process-wide concurrency semaphore and a live-session registry.
    Several tests end while a call is still open (waiting for a reconnect grace period that
    never elapses), which leaves a permit held and made later tests hit
    "Max concurrent calls reached".
    """
    import app.main  # noqa: F401  (import first to avoid a circular import via son.stream)
    from app.son import lifecycle, stream

    def _reset() -> None:
        stream._CALL_SESSIONS.clear()
        stream._CONCURRENCY_SEMAPHORE = None
        stream._SEMAPHORE_CAPACITY = None
        lifecycle.clear_active_calls()

    _reset()
    yield
    _reset()
