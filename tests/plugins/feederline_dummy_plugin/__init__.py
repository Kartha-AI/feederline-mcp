# SPDX-License-Identifier: Apache-2.0
"""A tool plug-in for tests: one SQL tool and one engine tool, registered through the feederline_mcp.tools entry point."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field

COUNT_SQL = "SELECT count(*) AS n FROM conducting_equipment WHERE region_code = %(region)s AND valid_to IS NULL"


class CountInput(BaseModel):
    region_code: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,64}$")


class ProbeInput(BaseModel):
    bus: str = Field(min_length=1, max_length=200)
    kw: float = Field(default=100.0, gt=0, le=10_000)
    request_id: str | None = Field(default=None, max_length=128)


def register(ctx) -> None:
    def count_body(call, args: CountInput):
        rows = call.ds.query(COUNT_SQL, {"region": args.region_code}, call.principal.region_codes)
        return ctx.Output({"region_code": args.region_code, "equipment": rows[0]["n"]})

    def probe_body(s, args: ProbeInput):
        eng = ctx.engine
        bus = ctx.resolve_bus(s.names, args.bus)
        base = eng.solve(s.dss)
        base_kw = eng.totals(s.dss)["total_load_kw"] if base.converged else None
        with ctx.sweep(s):
            info = eng.bus_info(s.dss, bus)
            nodes = [n for n in info["nodes"] if n in (1, 2, 3)]
            eng.add_der(s.dss, "probe", bus, nodes, info["kv_base_ll"], args.kw, "pv")
            res = eng.solve(s.dss)
            with_kw = eng.totals(s.dss)["total_load_kw"] if res.converged else None
        fault = ctx.call_core(s, "fault_study", {"bus": args.bus})
        return ctx.Output({"bus": s.names[bus][1], "buses": sum(1 for k in s.names if k.startswith("cn_")),
                           "load_kw": base_kw, "head_kw_with_der": with_kw,
                           "max_fault_current_a": fault.data["summary"]["max_fault_current_a"]}, record=True)

    @ctx.tool(annotations=ctx.READ_ONLY)
    async def dummy_equipment_count(c: Context, region_code: str) -> dict:
        """Test plug-in SQL tool: equipment count in a region."""
        return await ctx.invoke(c, "dummy_equipment_count", CountInput, {"region_code": region_code}, count_body,
                                needs_model=False, needs_session=False)

    @ctx.tool(annotations=ctx.READ_ONLY)
    async def dummy_engine_probe(c: Context, bus: str, kw: float = 100.0, request_id: str | None = None) -> dict:
        """Test plug-in engine tool: adds a PV at a bus inside a sweep, solves, restores, and runs fault_study."""
        raw = {"bus": bus, "kw": kw, "request_id": request_id}
        return await ctx.invoke(c, "dummy_engine_probe", ProbeInput, raw, probe_body)
