# SPDX-License-Identifier: Apache-2.0
"""The app with a stand-in adapter (no database): the mirror, /healthz details, params._meta and session owners."""

import asyncio
import json
import threading

import pytest
from starlette.testclient import TestClient

from feederline_mcp import config
from feederline_mcp.adapters.base import AuthError, Principal
from feederline_mcp.adapters.local import LocalDataSource
from feederline_mcp.transport import McpMetaMiddleware, mcp_meta

USER = "example.com/user"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


class Source:
    source_name = "fake"
    db_up = True
    details = {}

    def query(self, sql, params, region_codes):
        if not self.db_up:
            raise RuntimeError("down")
        return [{"ok": 1, "change": "m", "n": 3}]

    def health(self):
        if isinstance(self.details, Exception):
            raise self.details
        return self.details


class Mirror:
    def __init__(self):
        self.pushed = []

    def push(self, session_id, local_dir):
        self.pushed.append(session_id)

    def pull(self, session_id, local_dir):
        return False

    def health(self):
        return {"mirror": {"pushed": len(self.pushed)}}


class HeaderAuth:
    """Names the principal from the x-user header, or from params._meta for the trusted caller `agent`."""

    def __init__(self):
        self.seen = []

    def principal(self, request):
        self.seen.append((request.method, request.state.mcp_meta))
        user = request.headers.get("x-user")
        if not user:
            raise AuthError(401, "who?")
        return Principal(request.state.mcp_meta.get(USER, user) if user == "agent" else user, ["*"])


@pytest.fixture
def make(monkeypatch, tmp_path):
    monkeypatch.setenv("FEEDERLINE_MCP_NO_APP", "1")
    from feederline_mcp.app import create_app

    def build():
        parts = Source(), None, HeaderAuth(), Mirror()
        monkeypatch.setattr(config, "load_adapter", lambda name: lambda settings: parts)
        return create_app(config.Settings(snapshot_dir=tmp_path)), *parts

    return build


def send(client, body, user="alice", sid=None, method="POST"):
    headers = {"x-user": user, "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if sid:
        headers["mcp-session-id"] = sid
    return client.request(method, "/mcp", content=json.dumps(body) if body else None, headers=headers)


def test_adapter_mirror_reaches_the_session_store(make):
    app, _, _, _, mirror = make()
    assert app.state.services.store.mirror is mirror
    with TestClient(app) as c:
        sid = send(c, INIT).headers["mcp-session-id"]
    assert mirror.pushed == [sid]


def test_healthz_merges_adapter_details(make):
    app, ds, *_ = make()
    c = TestClient(app)
    ds.details = {"latency_ms": 1.5, "db": "spoofed", "version": "spoofed"}
    r = c.get("/healthz")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["latency_ms"] == 1.5
    assert body["mirror"] == {"pushed": 0} and body["db"] == "ok" and body["version"] != "spoofed"
    ds.details = {"status": "degraded"}
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "degraded"
    ds.details, ds.db_up = {"status": "ok", "latency_ms": 9}, False
    r = c.get("/healthz")
    assert r.status_code == 503 and r.json()["status"] == "degraded" and r.json()["latency_ms"] == 9


@pytest.mark.parametrize("bad", [RuntimeError("secret"), {"x": object()}, {"x": float("nan")}])
def test_failing_adapter_health_degrades_without_failing_the_probe(make, bad):
    app, ds, *_ = make()
    ds.details = bad
    r = TestClient(app).get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "degraded" and "secret" not in r.text
    assert r.json()["adapter_health"].startswith("error: ") and "mirror" in r.json()


def test_session_is_bound_to_its_principal_before_any_tool_call(make):
    app, *_ = make()
    with TestClient(app) as c:
        sid = send(c, INIT).headers["mcp-session-id"]
        assert app.state.services.store.get(sid) is None  # no engine context yet
        unknown = send(c, LIST, sid="f" * 32)
        for method, body in (("POST", LIST), ("GET", None), ("DELETE", None)):
            r = send(c, body, user="mallory", sid=sid, method=method)
            assert r.status_code == 404 and r.json() == unknown.json(), method
        assert send(c, LIST, sid=sid).status_code == 200  # still open for its owner


def test_resumed_session_is_bound_to_its_principal(make):
    first, *_ = make()
    with TestClient(first) as c:
        sid = send(c, INIT).headers["mcp-session-id"]
    second, *_ = make()  # a replica sharing the snapshot directory
    with TestClient(second) as c:
        assert send(c, LIST, user="mallory", sid=sid).status_code == 404
        assert send(c, LIST, sid=sid).status_code == 200
        assert send(c, LIST, user="mallory", sid=sid).status_code == 404
        assert send(c, LIST, sid=sid).status_code == 200


def test_auth_can_delegate_from_meta(make):
    app, _, _, auth, _ = make()

    def as_user(body, user):
        return {**body, "params": {**body.get("params", {}), "_meta": {USER: user}}}

    with TestClient(app) as c:
        sid = send(c, as_user(INIT, "ana"), user="agent").headers["mcp-session-id"]
        assert auth.seen[-1] == ("POST", {USER: "ana"})
        assert send(c, as_user(LIST, "ana"), user="agent", sid=sid).status_code == 200
        assert send(c, as_user(LIST, "bob"), user="agent", sid=sid).status_code == 404
        assert send(c, None, user="agent", sid=sid, method="DELETE").status_code == 404
        assert auth.seen[-1] == ("DELETE", {})


def test_oversized_body_never_reaches_auth(make):
    app, _, _, auth, _ = make()
    c = TestClient(app)
    big = b" " * (4 * 1024 * 1024 + 1)
    assert c.post("/mcp", content=big, headers={"x-user": "agent"}).status_code == 413
    assert c.post("/mcp", content=iter([big]), headers={"x-user": "agent"}).status_code == 413  # no content-length
    assert auth.seen == []


@pytest.mark.parametrize("body", [b"", b"{", b"\xff", b"[" * 200_000, b"[]", b"1", b'{"params": []}',
                                  b'{"params": {"_meta": 1}}', b'[{"params": {"_meta": {"a": 1}}}]'])
def test_meta_is_empty_for_anything_but_one_message_with_meta(body):
    assert mcp_meta(body) == {}


def test_meta_middleware_replays_the_body_and_replaces_stale_meta():
    body = b'{"params": {"_meta": {"a": 1}}}'
    incoming = [{"type": "http.request", "body": body[:9], "more_body": True},
                {"type": "http.request", "body": body[9:], "more_body": False}, {"type": "http.disconnect"}]
    got = []

    async def receive():
        return incoming.pop(0)

    async def app(scope, receive, send):
        got.extend([scope["state"]["mcp_meta"], await receive(), await receive()])

    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [], "state": {"mcp_meta": {"stale": 1}}}
    asyncio.run(McpMetaMiddleware(app, 1000)(scope, receive, None))
    assert got == [{"a": 1}, {"type": "http.request", "body": body, "more_body": False}, {"type": "http.disconnect"}]


def test_data_source_takes_a_url_or_a_pool():
    class Pool:
        closed = False

        def close(self):
            self.closed = True

    pool = Pool()
    ds = LocalDataSource(pool=pool)
    assert ds.pool is pool
    ds.close()
    assert pool.closed
    for kwargs in ({}, {"url": "postgresql://x", "pool": pool}):
        with pytest.raises(ValueError, match="either a database URL or a connection pool"):
            LocalDataSource(**kwargs)


def test_adapter_health_runs_off_the_event_loop(make):
    app, ds, *_ = make()
    threads = []
    ds.health = lambda: threads.append(threading.current_thread().name) or {}
    assert TestClient(app).get("/healthz").status_code == 200
    assert "AnyIO worker" in threads[0]
