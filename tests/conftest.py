from __future__ import annotations

import os

import pytest

from logic.common.environment import AUTOSE_PREFIX
from logic.common.workspace import Workspace
from logic.inference import registry


@pytest.fixture
def workspace(tmp_path) -> Workspace:
    """An isolated workspace root for tools that touch the filesystem."""
    return Workspace.at(tmp_path)


@pytest.fixture(autouse=True)
def isolated_provider_registry():
    """Undo any provider a test registered.

    The registry is process-global by design — registering a backend is meant
    to be a one-line import-time act (DR-006). That makes it shared mutable
    state between tests: a fake provider registered by one module stays
    registered for every module collected after it, and assertions about the
    *real* provider set then pass or fail depending on filename ordering.

    Snapshot and restore rather than clear, so tests keep seeing the built-in
    providers their imports registered.
    """
    saved = dict(registry._PROVIDERS)
    try:
        yield
    finally:
        registry._PROVIDERS.clear()
        registry._PROVIDERS.update(saved)


@pytest.fixture(autouse=True)
def scripted_execute_may_write_nothing(monkeypatch):
    """Most workflow tests script an execute stage that answers without
    writing; the no-change guard would nudge it and exhaust the script. The
    guard itself is covered directly in tests/test_limits.py."""
    from logic.workflows import stages

    monkeypatch.setattr(stages, "EXECUTE_REQUIRES_CHANGES", False)


@pytest.fixture(autouse=True)
def no_retry_waits(monkeypatch):
    """Transient inference failures are retried with real waits in production;
    tests that simulate an unreachable backend should not sit through them."""
    from logic.inference import openai_compatible

    monkeypatch.setattr(openai_compatible, "_TRANSIENT_RETRY_DELAYS", (0, 0))


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path_factory, monkeypatch):
    """Point the per-user config directory at a scratch one (DR-036).

    The dashboard can now *write* there — a stored API key, the default model
    — and a test must never touch the developer's own files, nor pick up their
    real keys. Tests that care about the location set these again themselves.
    """
    home = tmp_path_factory.mktemp("user-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    return home


@pytest.fixture(autouse=True)
def no_ambient_autose_settings(monkeypatch):
    """Start every test without AutoSE's own settings in the environment (DR-073).

    The suite is often run from a shell that launched AutoSE, and
    ``autose-go`` exports ``AUTOSE_PROVIDER``, ``AUTOSE_BASE_URL``,
    ``AUTOSE_MODEL`` and ``AUTOSE_CONTEXT_LIMIT``. Those configure AutoSE: a
    test that loads a config reads them, and three tests went red only
    because the shell that ran them had. Clearing them here makes the suite
    independent of the shell it is started from; a test that wants one sets
    it itself, which runs after this fixture and so wins.
    """
    for name in list(os.environ):
        if name.upper().startswith(AUTOSE_PREFIX):
            monkeypatch.delenv(name, raising=False)
