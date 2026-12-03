"""Connecting the dashboard to a model server on another machine.

The setup screen's and the settings page's "connect to a server": an address,
optionally a model, and a key for a server started with one
(``vllm serve --api-key``). The key is stored like any provider's, never in
``config.yaml``, and is never sent to a different address.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

pytest.importorskip("gui", reason="the GUI adapter is a Pro-edition build")

from gui.bridge import BridgeError, SessionBridge
from logic.config import AutoSEConfig
from logic.credentials import CredentialStore
from logic.inference.settings import InferenceSettings

_KEY = "srv-key-1234abcd"


class _Server:
    """A vLLM-shaped ``/v1/models``, with or without a required key."""

    def __init__(self, key: str = "") -> None:
        self.key = key
        self.seen: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the stdlib's name
                outer.seen.append(self.headers.get("Authorization", ""))
                if outer.key and self.headers.get("Authorization") != f"Bearer {outer.key}":
                    self._send(401, {"error": "Unauthorized"})
                    return
                self._send(
                    200,
                    {"object": "list", "data": [{"id": "qwen3.5-4b", "max_model_len": 65536}]},
                )

            def _send(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def keyed():
    server = _Server(_KEY)
    yield server
    server.close()


@pytest.fixture
def open_server():
    server = _Server()
    yield server
    server.close()


@pytest.fixture
def setup(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config_path = tmp_path / "config.yaml"
    credentials = CredentialStore(tmp_path / "credentials.yaml")
    config = AutoSEConfig(
        # Nothing serving here: the dashboard starts on its setup screen.
        inference=InferenceSettings(base_url="http://127.0.0.1:9/v1", provider="vllm"),
        workspace_root=workspace,
    )
    bridge = SessionBridge(
        config, default_tier="spark", config_path=config_path, credentials=credentials
    )
    return {
        "bridge": bridge,
        "config": config_path,
        "credentials": credentials,
        "workspace": workspace,
    }


def test_a_server_that_needs_a_key_says_so(setup, keyed):
    with pytest.raises(BridgeError, match="needs an API key"):
        setup["bridge"].connect(keyed.url)
    assert not setup["config"].exists()


def test_a_wrong_key_is_refused_and_nothing_is_saved(setup, keyed):
    with pytest.raises(BridgeError, match="refused this one"):
        setup["bridge"].connect(keyed.url, api_key="not-the-key")
    assert not setup["config"].exists()
    assert setup["credentials"].stored("openai-compatible") == ""


def test_the_key_is_stored_apart_from_the_config(setup, keyed):
    state = setup["bridge"].connect(keyed.url, api_key=_KEY)

    assert state["model"] == "qwen3.5-4b"
    assert state["base_url"] == keyed.url
    saved = yaml.safe_load(setup["config"].read_text())
    assert saved["inference"]["base_url"] == keyed.url
    assert _KEY not in setup["config"].read_text()
    assert setup["credentials"].stored("openai-compatible") == _KEY


def test_connecting_keeps_the_workspace_the_dashboard_was_started_on(setup, keyed):
    setup["bridge"].connect(keyed.url, api_key=_KEY)
    assert setup["bridge"]._config.resolve_workspace_root() == setup["workspace"]


def test_the_same_server_again_needs_no_key_retyped(setup, keyed):
    setup["bridge"].connect(keyed.url, api_key=_KEY)
    state = setup["bridge"].connect(keyed.url)
    assert state["model"] == "qwen3.5-4b"
    assert setup["credentials"].stored("openai-compatible") == _KEY


def test_a_stored_key_is_never_sent_to_another_server(setup, keyed, open_server):
    setup["bridge"].connect(keyed.url, api_key=_KEY)
    state = setup["bridge"].connect(open_server.url)

    assert state["base_url"] == open_server.url
    assert all(_KEY not in header for header in open_server.seen)
    # The old server's key went with the old server.
    assert setup["credentials"].stored("openai-compatible") == ""
