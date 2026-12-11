# SPDX-License-Identifier: Apache-2.0
"""Existing tool outputs stay byte-identical for existing inputs.

Every one of the 34 tools is called through a real MCP client session (in memory) with the inputs recorded in
tests/fixtures/output_stability.json, and its envelope compared with the envelope recorded before a change. Fields
that differ between two runs of the same code (IDs, timings, timestamps) are normalised first; tools whose result
depends on the wall clock (telemetry windows relative to now) are compared by shape: success and the same keys. Tools whose result depends on which telemetry days the database
holds ("ran") are only called.

Regenerate only on a commit whose outputs are known good: STABILITY_REGEN=1 make test PYTEST_ARGS=-ktest_output_stability
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from feederline_mcp.tools import register_all
from loaders.common import mrid

pytestmark = pytest.mark.db
FIXTURE = Path(__file__).parent.parent / "fixtures" / "output_stability.json"
VOLATILE = {"session_id", "study_id", "duration_ms", "model_id", "cim_updated_at", "telemetry_ts", "created",
            "updated_at", "ts", "computed_at", "as_of", "generated_at", "image_png_base64", "image_svg",
            "measured_ts", "open_ts", "valid_from", "age_s"}
H13, H34, H123 = (str(mrid(f"ieee{n}", "breaker", "head")) for n in (13, 34, 123))


def _day(offset: int) -> str:
    return (datetime.now(UTC) - timedelta(days=offset)).date().isoformat()


def cases() -> list[tuple[str, str, dict[str, Any], str]]:
    """(case id, tool, arguments, mode). Engine tools run in order on one session per feeder."""
    yesterday, week = _day(1), _day(7)
    return [
        # --- engine, IEEE 13, planning (no telemetry dependence) -------------------------------------------------
        ("e13.load", "load_feeder", {"root_mrid": H13, "region_code": "IEEE13", "case": "planning"}, "strict"),
        ("e13.pf", "run_power_flow", {}, "strict"),
        ("e13.volt", "check_voltages", {"min_pu": 0.97, "max_pu": 1.03}, "strict"),
        ("e13.cap", "analyze_capacity", {"bus_mrid": "675", "max_kw": 2000, "step_kw": 500}, "strict"),
        ("e13.opt", "optimize_der", {"capacity_kw": 300}, "strict"),
        ("e13.fault3", "fault_study", {"bus": "671", "fault_type": "3ph"}, "strict"),
        ("e13.faultslg", "fault_study", {"bus": "675", "fault_type": "slg", "impedance_ohm": 2}, "strict"),
        ("e13.bal", "phase_balance", {}, "strict"),
        ("e13.loss", "losses_by_segment", {"top_n": 5}, "strict"),
        ("e13.load_pct", "line_loading", {"threshold_pct": 50}, "strict"),
        ("e13.reg", "regulator_status", {}, "strict"),
        ("e13.viz", "create_visualization", {"plot": "voltage_profile"}, "shape"),
        ("e13.cmp", "compare_cases", {"baseline": "planning", "actions": [{"mrid": "671692", "kind": "open"}]},
         "strict"),
        ("e13.ts", "run_timeseries", {"date": yesterday}, "ran"),
        ("e13.ctl", "set_control", {"actions": [{"mrid": "CAP1", "kind": "cap", "value": 0}]}, "strict"),
        # --- engine, IEEE 34 and 123 ---------------------------------------------------------------------------
        ("e34.load", "load_feeder", {"root_mrid": H34, "region_code": "IEEE34", "case": "planning"}, "strict"),
        ("e34.pf", "run_power_flow", {}, "strict"),
        ("e34.fault", "fault_study", {"bus": "890", "fault_type": "3ph"}, "strict"),
        ("e123.load", "load_feeder", {"root_mrid": H123, "region_code": "IEEE123", "case": "planning"}, "strict"),
        ("e123.pf", "run_power_flow", {}, "strict"),
        ("e123.volt", "check_voltages", {}, "strict"),
        ("e123.fault", "fault_study", {"bus": "83", "fault_type": "3ph"}, "strict"),
        ("e123.reg", "regulator_status", {}, "strict"),
        # --- SQL ---------------------------------------------------------------------------------------------
        ("s.search", "search_equipment", {"query": "671", "region_code": "IEEE13"}, "strict"),
        ("s.describe", "describe_equipment", {"mrid": H13, "region_code": "IEEE13"}, "strict"),
        ("s.down", "trace_downstream", {"mrid": H13, "region_code": "IEEE13", "case": "planning"}, "strict"),
        ("s.up", "trace_upstream", {"mrid": "675A", "region_code": "IEEE13", "case": "planning"}, "strict"),
        ("s.path", "find_path", {"from_mrid": H13, "to_mrid": "692675", "region_code": "IEEE13", "case": "planning"},
         "strict"),
        ("s.isolate", "isolate", {"mrid": "671692", "region_code": "IEEE13", "case": "planning"}, "strict"),
        ("s.ties", "tie_options", {"region_code": "IEEE123", "feeder_mrid": H123}, "strict"),
        ("s.conn", "connectivity_report", {"feeder_mrid": H123, "region_code": "IEEE123"}, "strict"),
        ("s.geom", "feeder_geometry", {"feeder_mrid": H13, "region_code": "IEEE13"}, "strict"),
        ("s.near", "equipment_near", {"lat": 0.0, "lon": 0.0, "region_code": "IEEE13", "radius_m": 5000}, "shape"),
        ("s.subs", "nearest_substation", {"lat": 0.0, "lon": 0.0, "region_code": "IEEE13"}, "shape"),
        ("s.area", "affected_by_area", {"polygon": {"type": "Polygon", "coordinates": [[[0, 0], [0, 0.01], [0.01, 0.01],
                                                                                       [0.01, 0], [0, 0]]]},
                                        "region_code": "IEEE13"}, "shape"),
        ("s.validate", "validate_feeder", {"feeder_mrid": H123, "region_code": "IEEE123", "case": "planning"},
         "strict"),
        ("t.latest", "latest_readings", {"region_code": "IEEE13", "feeder_mrid": H13}, "shape"),
        ("t.hist", "measurement_history", {"measurement_mrids": [str(mrid("ieee13", "meas", "head:P"))],
                                           "region_code": "IEEE13", "from": week, "to": yesterday}, "ran"),
        ("t.profile", "load_profile", {"feeder_mrid": H13, "date": yesterday, "region_code": "IEEE13"}, "shape"),
        ("t.peak", "peak_load", {"feeder_mrid": H13, "region_code": "IEEE13", "from": week, "to": yesterday}, "shape"),
        ("t.limits", "limit_exceedances", {"region_code": "IEEE13"}, "shape"),
        ("t.quality", "telemetry_quality", {"feeder_mrid": H13, "region_code": "IEEE13"}, "shape"),
        ("t.changes", "model_changes", {"feeder_mrid": H13, "region_code": "IEEE13", "since": "2000-01-01T00:00:00Z"},
         "shape"),
    ]


def normalise(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: ("<volatile>" if k in VOLATILE else normalise(x)) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [normalise(x) for x in v]
    return v


def shape(v: Any, top: bool = True) -> Any:
    if top and isinstance(v, dict):
        return {**shape(v, False), "success": v.get("success")}
    if isinstance(v, dict):
        return {k: shape(x, False) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return "list"  # row counts and values follow the wall clock and the data loaded
    return "value"


async def _run(services) -> dict[str, Any]:
    mcp = FastMCP("stability")
    register_all(mcp, services)
    out: dict[str, Any] = {}
    async with create_connected_server_and_client_session(mcp._mcp_server) as client:
        for cid, tool, args, mode in cases():
            res = await client.call_tool(tool, args)
            env = res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)
            env = env.get("result", env) if isinstance(env, dict) and set(env) == {"result"} else env
            out[cid] = {"tool": tool, "mode": mode,
                        "envelope": normalise(env) if mode == "strict" else shape(normalise(env)) if mode == "shape"
                        else None}
    return out


def test_output_stability(loaded, services):
    got = asyncio.run(_run(services))
    tools = {c["tool"] for c in got.values()}
    assert len(tools) == 34, sorted(tools)
    if os.environ.get("STABILITY_REGEN") == "1":
        FIXTURE.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip(f"regenerated {FIXTURE.name}")
    want = json.loads(FIXTURE.read_text())
    for cid, w in want.items():
        assert cid in got, f"{cid} missing"
        assert got[cid]["envelope"] == w["envelope"], f"{cid} ({w['tool']}) output changed"
