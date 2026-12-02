"""Internal-only mailbox suppression writeback.

The local SQLite suppression remains the source of truth. When an internal
Outreach endpoint is configured, a new opt-out is also written to its
message-suppression mutation. No email is sent and a writeback failure never
resurrects the local opt-out.
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio

from sellbird.state import StateManager
from tests.test_outbox_native import FakeProvider, make_handler, seed_prospect


@pytest_asyncio.fixture
async def state(tmp_path):
    sm = StateManager(str(tmp_path / "writeback.db"))
    await sm.init_db()
    return sm


class _Sink(BaseHTTPRequestHandler):
    captured = {}

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        _Sink.captured = {
            "path": self.path,
            "authorization": self.headers.get("authorization"),
            "body": json.loads(self.rfile.read(length) or b"{}"),
        }
        payload = json.dumps({
            "data": {"createMessageSuppression": {
                "id": "s-1", "emailAddress": "jane@acme.com",
            }},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


@pytest.mark.asyncio
async def test_opt_out_writes_to_internal_mailbox_suppression_endpoint(state, monkeypatch):
    _Sink.captured = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("SUPPRESSION_WRITEBACK_URL",
                           f"http://127.0.0.1:{server.server_port}/graphql")
        monkeypatch.setenv("SUPPRESSION_WRITEBACK_TOKEN", "internal-test-token")
        handler = make_handler(state, FakeProvider(), intent="unsubscribe")
        pid = await seed_prospect(state, status="contacted")

        await handler._process_reply("jane@acme.com", "Please remove me from your list.", "reply-wb-1")

        assert await state.is_suppressed("jane@acme.com") == "opted_out"
        assert _Sink.captured["path"] == "/graphql"
        assert _Sink.captured["authorization"] == "Bearer internal-test-token"
        variables = _Sink.captured["body"]["variables"]
        assert variables["input"]["emailAddress"] == "jane@acme.com"
        assert "createMessageSuppression" in _Sink.captured["body"]["query"]
        assert handler.provider.sent == []
        assert (await state.get_prospect(pid)).status == "opted_out"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_writeback_failure_does_not_undo_local_opt_out(state, monkeypatch):
    monkeypatch.setenv("SUPPRESSION_WRITEBACK_URL", "http://127.0.0.1:9/graphql")
    monkeypatch.setenv("SUPPRESSION_WRITEBACK_TOKEN", "unreachable")
    handler = make_handler(state, FakeProvider(), intent="unsubscribe")
    await seed_prospect(state, status="contacted")

    await handler._process_reply("jane@acme.com", "unsubscribe", "reply-wb-2")

    assert await state.is_suppressed("jane@acme.com") == "opted_out"
    assert handler.provider.sent == []
