# SPDX-License-Identifier: Apache-2.0
"""Tool plug-ins: other packages add MCP tools without subclassing create_app().

A plug-in package declares an entry point in the group `feederline_mcp.tools`:

    [project.entry-points."feederline_mcp.tools"]
    mytools = "my_package.tools:register"

The entry point is a callable `register(ctx: PluginContext) -> None`. It registers its tools with `ctx.tool(...)`,
which works like FastMCP's `mcp.tool(...)` but refuses a name that is already registered. A tool body runs through
`ctx.invoke(...)`, so it gets the core's envelope, session lock, timing, request_id cache, study record and log line:

    def register(ctx):
        @ctx.tool(annotations=ctx.READ_ONLY)
        async def my_engine_tool(c: Context, bus: str, request_id: str | None = None) -> dict:
            "Docstring the client sees."
            raw = {"bus": bus, "request_id": request_id}
            return await ctx.invoke(c, "my_engine_tool", MyInput, raw, lambda s, a: body(ctx, s, a))

    SQL tools pass needs_session=False and receive a Call (data source, sink, principal) instead of a Session.

An engine plug-in tool reads the session circuit (`s.dss`, `s.names`, `s.model`, `s.compiled`), wraps any change in
`ctx.sweep(s)` (snapshot before, restore after, always), and may run a core tool's body in-process on the same session
with `ctx.call_core(s, "fault_study", {...})`, which validates the arguments with the core tool's own input model.

FEEDERLINE_MCP_TOOL_PLUGINS selects plug-ins: unset or "*" loads every installed one, "none" loads none, a
comma-separated list loads only those entry-point names.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any

from pydantic import BaseModel, ValidationError

from .. import engine, shapes
from ..compiler import emit
from ..compiler.overlay import DEFAULT_FAULT_CURRENT_PU, DerOverlayRow, emit_der
from ..sessions import Session
from ..studies import Envelope, ToolError, resolve_bus
from . import annotations
from ._runner import Call, Output, Services, invoke, run_tool
from .engine.registry import core_bodies

log = logging.getLogger("feederline_mcp.plugins")

TOOLS_GROUP = "feederline_mcp.tools"
PLUGIN_API_VERSION = 1


@dataclass
class PluginContext:
    """What a plug-in's register() receives: the server, the shared services and the core's tool helpers."""

    mcp: Any
    services: Services
    plugin: str = ""
    registered: list[str] = field(default_factory=list)

    api_version = PLUGIN_API_VERSION
    # Helpers a plug-in tool uses so its envelope, annotations and errors are the core's.
    Output = Output
    Call = Call
    Session = Session
    ToolError = ToolError
    Envelope = Envelope
    shapes = shapes
    engine = engine
    resolve_bus = staticmethod(resolve_bus)
    READ_ONLY = annotations.READ_ONLY

    def tool(self, name: str | None = None, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """mcp.tool(...) that refuses a name already registered (FastMCP would keep the first silently)."""

        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            tool_name = name or fn.__name__
            if tool_name in existing_tools(self.mcp):
                raise RuntimeError(f"plug-in {self.plugin!r} registers tool {tool_name!r}, which already exists")
            self.registered.append(tool_name)
            return self.mcp.tool(name=tool_name, **kwargs)(fn)

        return deco

    async def invoke(self, ctx: Any, tool: str, input_cls: type[BaseModel], raw: dict[str, Any],
                     body: Callable[[Any, Any], Output], *, needs_model: bool = True,
                     needs_session: bool = True) -> dict[str, Any]:
        return await invoke(self.services, ctx, tool, input_cls, raw, body, needs_model=needs_model,
                            needs_session=needs_session)

    def run_tool(self, sid: str, principal: Any, tool: str, input_cls: type[BaseModel], raw: dict[str, Any],
                 body: Callable[[Any, Any], Output], *, needs_model: bool = True,
                 needs_session: bool = True) -> dict[str, Any]:
        """The synchronous path invoke() takes (tests, jobs)."""
        return run_tool(self.services, sid, principal, tool, input_cls, raw, body, needs_model=needs_model,
                        needs_session=needs_session)

    @contextmanager
    def sweep(self, s: Session) -> Iterator[None]:
        """Snapshot the session circuit before a change and restore it afterwards, always."""
        with self.services.store.sweep(s):
            yield

    @contextmanager
    def temporary_der(self, s: Session, rows: list[DerOverlayRow | dict[str, Any]], prefix: str = "tmp_der"
                      ) -> Iterator[list[dict[str, Any]]]:
        """Inside a sweep: add DER rows to the session circuit (as the compiler emits overlay rows, recorded in the
        model's der_overlay so fault_study sees their fault current), yield their records, then restore the circuit
        and the record. Rows are validated like load_feeder's der_overlay; the bus must be on the loaded circuit."""
        parsed = [r if isinstance(r, DerOverlayRow) else DerOverlayRow.model_validate(r) for r in rows]
        before = list(s.model.der_overlay)
        with self.sweep(s):
            try:
                out = emit.Emitted()
                records = []
                for i, row in enumerate(parsed):
                    bus = resolve_bus(s.names, row.bus)
                    info = engine.bus_info(s.dss, bus)
                    have = {str(n) for n in info["nodes"]}
                    if not set(emit.node_list(row.phases)) <= have:
                        raise ToolError("invalid_input", f"phases {row.phases} are not all present at bus {row.bus}")
                    name = f"{prefix}_{i}"
                    emit_der(name, bus, row, info["kv_base_ll"], out)
                    records.append({"id": row.id, "dss_name": name, "mrid": None, "bus": s.names[bus][1],
                                    "bus_mrid": str(s.names[bus][0]), "phases": row.phases, "kw": row.kw,
                                    "kva": row.kva, "technology": row.technology, "control_mode": row.control_mode,
                                    "pf": row.pf, "fault_current_pu": row.fault_current_pu
                                    if row.fault_current_pu is not None else DEFAULT_FAULT_CURRENT_PU,
                                    "fault_current_pu_defaulted": row.fault_current_pu is None, "temporary": True})
                # New PC elements must be initialised before a fault-study solve, or the engine crashes.
                engine.run(s.dss, [*out.commands, "CalcVoltageBases"])
                s.model.der_overlay = before + records
                s.solved = False
                yield records
            finally:
                s.model.der_overlay = before

    def sql_call(self, s: Session) -> Call:
        """The SQL family's call context for this session's principal."""
        return Call(self.services.ds, self.services.sink, s.principal, s.id, self.services.areas, self.services.cache)

    def call_core(self, s: Session, tool: str, raw: dict[str, Any]) -> Output:
        """Run a core engine tool's body on this session (already locked by the caller's invoke)."""
        bodies = core_bodies(self.services)
        if tool not in bodies:
            raise ToolError("invalid_input", f"{tool!r} is not a core engine tool callable in-process")
        input_cls, body = bodies[tool]
        try:
            args = input_cls.model_validate(raw)
        except ValidationError as e:
            raise ToolError("invalid_input", f"{tool}: " + "; ".join(
                f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())) from None
        s.require_model()
        return body(s, args)


def existing_tools(mcp: Any) -> set[str]:
    return {t.name for t in mcp._tool_manager.list_tools()}


def selected(spec: str | None) -> Callable[[str], bool]:
    if spec is None or spec.strip() in ("", "*"):
        return lambda _name: True
    if spec.strip().lower() == "none":
        return lambda _name: False
    names = {n.strip() for n in spec.split(",") if n.strip()}
    return lambda name: name in names


def register_plugins(mcp: Any, services: Services, spec: str | None = None) -> dict[str, list[str]]:
    """Load every selected `feederline_mcp.tools` entry point; returns {plug-in name: tool names}."""
    want = selected(spec)
    loaded: dict[str, list[str]] = {}
    for ep in sorted(entry_points(group=TOOLS_GROUP), key=lambda e: e.name):
        if not want(ep.name):
            log.info('{"plugin": "%s", "skipped": true}', ep.name)
            continue
        register = ep.load()
        if not callable(register):
            raise RuntimeError(f"tool plug-in {ep.name!r} ({ep.value}) is not callable")
        ctx = PluginContext(mcp=mcp, services=services, plugin=ep.name)
        register(ctx)
        loaded[ep.name] = list(ctx.registered)
        log.info('{"plugin": "%s", "tools": %d}', ep.name, len(ctx.registered))
    return loaded
