# SPDX-License-Identifier: Apache-2.0
"""Streamable HTTP session manager whose sessions survive a replica change or restart.

The SDK answers 404 for a Mcp-Session-Id it did not create. Behind a proxy that hashes on that header the
initialize request (no id yet) and the session's later requests can land on different replicas, and a restart
forgets every transport. This manager records each new session in the shared SessionStore and, for an unknown id
the store knows and that belongs to the same principal, opens a transport with that id in the initialized state;
the tools then rehydrate the engine context from the store's snapshot.

Every open transport is bound to the principal that opened it. Anyone else gets the same 404 as for an unknown id.

McpMetaMiddleware reads a request's JSON-RPC `params._meta` before authentication (see adapters.base.Auth).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection
from typing import Any

import anyio
from anyio.abc import TaskStatus
from mcp.server.streamable_http import MCP_SESSION_ID_HEADER, StreamableHTTPServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import INVALID_REQUEST
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .sessions import SessionStore

log = logging.getLogger(__name__)


def mcp_meta(body: bytes) -> dict[str, Any]:
    """`params._meta` of one JSON-RPC message; {} when absent or the body is anything else."""
    try:
        msg = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    params = msg.get("params") if isinstance(msg, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else {}


class McpMetaMiddleware:
    """Set request.state.mcp_meta on every HTTP request, then pass the body on unchanged.

    A body over `max_body` gets 413 here, so no request reaches Auth with its _meta unread.
    """

    def __init__(self, app: ASGIApp, max_body: int, open_paths: Collection[str] = ()):
        self.app = app
        self.max_body = max_body
        self.open_paths = open_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        state["mcp_meta"] = {}
        if scope["method"] != "POST" or scope["path"] in self.open_paths:
            await self.app(scope, receive, send)
            return
        too_large = PlainTextResponse("Request body too large", status_code=413)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared) > self.max_body:
            await too_large(scope, receive, send)
            return
        body = bytearray()
        pending: list[Message] = []
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":  # the client went away
                pending.append(message)
                break
            body.extend(message.get("body", b""))
            more = message.get("more_body", False)
            if len(body) > self.max_body:
                await too_large(scope, receive, send)
                return
        state["mcp_meta"] = mcp_meta(bytes(body))
        pending.insert(0, {"type": "http.request", "body": bytes(body), "more_body": more})

        async def replay() -> Message:
            return pending.pop(0) if pending else await receive()

        await self.app(scope, replay, send)


class RehydratingSessionManager(StreamableHTTPSessionManager):
    def __init__(self, *args, store: SessionStore, **kwargs):
        super().__init__(*args, **kwargs)
        self.store = store
        self._principals: dict[str, str] = {}  # open transport's session id -> name of the principal that opened it

    async def _handle_stateful_request(self, scope: Scope, receive: Receive, send: Send) -> None:
        sid = Request(scope).headers.get(MCP_SESSION_ID_HEADER)
        principal = scope.get("state", {}).get("principal")
        if sid is not None and sid not in self._server_instances:
            if await anyio.to_thread.run_sync(self.store.resumable, sid, principal):
                await self._resume(sid, principal.name, scope, receive, send)
                return
        # Checked after the await above: another request may have opened the transport in the meantime.
        if sid in self._server_instances and self._principals.get(sid) != getattr(principal, "name", None):
            log.warning("rejected a request for session %s: it belongs to another principal", sid[:64])
            await _not_found(scope, receive, send)
            return
        if sid is not None or principal is None:
            await super()._handle_stateful_request(scope, receive, send)
            return

        async def recording_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = dict(message.get("headers") or [])
                new_id = headers.get(MCP_SESSION_ID_HEADER.encode())
                if new_id and message.get("status", 500) < 400:
                    self._principals[new_id.decode()] = principal.name  # before the client learns the id
                    await anyio.to_thread.run_sync(self.store.mark, new_id.decode(), principal)
            await send(message)

        await super()._handle_stateful_request(scope, receive, recording_send)

    async def _discard_session(self, session_id: str, transport: StreamableHTTPServerTransport) -> None:
        self._principals.pop(session_id, None)
        await super()._discard_session(session_id, transport)

    async def _resume(self, sid: str, owner: str, scope: Scope, receive: Receive, send: Send) -> None:
        async with self._session_creation_lock:
            transport = self._server_instances.get(sid)
            if transport is None:
                transport = StreamableHTTPServerTransport(
                    mcp_session_id=sid,
                    is_json_response_enabled=self.json_response,
                    event_store=self.event_store,
                    security_settings=self.security_settings,
                    retry_interval=self.retry_interval,
                    idle_timeout=self.session_idle_timeout,
                )
                self._server_instances[sid] = transport
                self._principals[sid] = owner

                async def run_server(*, task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED) -> None:
                    async with transport.connect() as (read_stream, write_stream):
                        task_status.started()
                        try:
                            async with anyio.create_task_group() as tg:
                                if transport.idle_scope is not None:

                                    async def end_when_idle(idle_scope: anyio.CancelScope) -> None:
                                        with idle_scope:
                                            await anyio.sleep_forever()
                                        await self._discard_session(sid, transport)

                                    tg.start_soon(end_when_idle, transport.idle_scope)
                                # stateless=True starts the server session initialized: the client already did that.
                                await self.app.run(read_stream, write_stream, self.app.create_initialization_options(),
                                                   stateless=True)
                                tg.cancel_scope.cancel()
                        except Exception:
                            log.exception("resumed session %s crashed", sid)
                        finally:
                            await self._discard_session(sid, transport)

                assert self._task_group is not None
                await self._task_group.start(run_server)
                log.info("resumed MCP session %s from the snapshot store", sid)
        await transport.handle_request(scope, receive, send)
        if transport.is_terminated:
            await self._discard_session(sid, transport)


async def _not_found(scope: Scope, receive: Receive, send: Send) -> None:
    """The SDK's answer to an unknown session id, so a mismatch doesn't reveal that the session exists."""
    body = {"jsonrpc": "2.0", "id": "server-error", "error": {"code": INVALID_REQUEST, "message": "Session not found"}}
    await JSONResponse(body, status_code=404)(scope, receive, send)
