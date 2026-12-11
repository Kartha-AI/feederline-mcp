# SPDX-License-Identifier: Apache-2.0
"""load_feeder der_overlay: validation against the feeder, effect on the power flow, model record, rehydration."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from feederline_mcp import engine
from feederline_mcp.adapters.base import Principal
from feederline_mcp.compiler.overlay import DerOverlayRow, element_kv
from feederline_mcp.sessions import SessionStore
from feederline_mcp.tools._runner import Services, run_tool
from feederline_mcp.tools.engine import compare_cases, load_feeder, power_flow
from loaders.common import mrid

P = Principal("tester", ["*"])
H123 = str(mrid("ieee123", "breaker", "head"))
PV500 = {"id": "Q-1001", "bus": "83", "phases": "ABC", "kw": 500, "kva": 550, "technology": "pv",
         "fault_current_pu": 1.1}


def load(services, sid, overlay=None, n=123):
    raw = {"root_mrid": str(mrid(f"ieee{n}", "breaker", "head")), "region_code": f"IEEE{n}", "case": "planning"}
    if overlay is not None:
        raw["der_overlay"] = overlay
    return run_tool(services, sid, P, "load_feeder", load_feeder.LoadFeederInput, raw,
                    lambda s, a: load_feeder.execute(services, s, a), needs_model=False)


def pf(services, sid):
    return run_tool(services, sid, P, "run_power_flow", power_flow.PowerFlowInput, {}, power_flow.execute)


# --- row validation (no database) -------------------------------------------------------------------------------
@pytest.mark.parametrize("bad, msg", [
    ({**PV500, "kva": 400}, "kva must be at least kw"),
    ({**PV500, "kw": -1}, "greater than or equal to 0"),
    ({**PV500, "technology": "wind"}, "technology"),
    ({**PV500, "control_mode": "fixed_pf"}, "fixed_pf needs pf"),
    ({**PV500, "control_mode": "fixed_pf", "pf": 0.5}, "fixed_pf needs pf"),
    ({**PV500, "pf": 0.95}, "pf is only allowed"),
    ({**PV500, "phases": "ABD"}, "phases must be one of"),
    ({**PV500, "fault_current_pu": 9}, "less than or equal to 3"),
    ({**PV500, "dss": "New Line.x"}, "Extra inputs"),
    ({**PV500, "id": "a b;c"}, "pattern"),
])
def test_row_validation(bad, msg):
    with pytest.raises(ValidationError, match=msg):
        DerOverlayRow.model_validate(bad)


def test_row_normalises_phases_and_kv():
    assert DerOverlayRow.model_validate({**PV500, "phases": "CA"}).phases == "AC"
    assert element_kv("ABC", 4.16) == (3, 4.16, ".1.2.3")
    n, kv, suffix = element_kv("B", 4.16)
    assert (n, suffix) == (1, ".2") and kv == pytest.approx(2.4018, abs=1e-4)
    assert element_kv("s12", 0.24) == (1, 0.24, ".1.2")


# --- against the IEEE feeders -----------------------------------------------------------------------------------
@pytest.mark.db
def test_overlay_changes_power_flow(loaded, services):
    assert load(services, "ov-base")["success"]
    base = pf(services, "ov-base")["data"]["total_load_kw"]
    env = load(services, "ov-pv", [PV500])
    assert env["success"], env["errors"]
    rec = env["data"]["der_overlay"]
    assert len(rec) == 1 and rec[0]["id"] == "Q-1001" and rec[0]["bus"] == "83" and rec[0]["kw"] == 500
    assert rec[0]["fault_current_pu"] == 1.1 and rec[0]["fault_current_pu_defaulted"] is False
    with_pv = pf(services, "ov-pv")["data"]["total_load_kw"]
    s = services.store.get("ov-pv")
    s.dss.ActiveCircuit.SetActiveElement("PVSystem.der_overlay_0")
    pv_kw = -sum(s.dss.ActiveCircuit.ActiveCktElement.Powers[0::2])
    assert pv_kw == pytest.approx(500, abs=1)  # the overlay PV produces its kW at full irradiance
    assert 500 <= base - with_pv <= 560  # the head import drops by that, plus the losses and voltage effects it removes
    assert "der_overlay" not in load(services, "ov-base")["data"]  # report unchanged without an overlay


@pytest.mark.db
def test_overlay_technologies_and_controls(loaded, services):
    rows = [
        {"bus": "83", "phases": "ABC", "kw": 300, "kva": 330, "technology": "storage"},
        {"bus": "83", "phases": "ABC", "kw": 0, "kva": 200, "technology": "storage"},
        {"bus": "76", "phases": "ABC", "kw": 400, "kva": 440, "technology": "pv_storage", "control_mode": "volt_var"},
        {"bus": "76", "phases": "ABC", "kw": 200, "kva": 220, "control_mode": "volt_watt"},
        {"bus": "76", "phases": "ABC", "kw": 200, "kva": 220, "control_mode": "volt_var_volt_watt"},
        {"bus": "76", "phases": "ABC", "kw": 100, "kva": 110, "control_mode": "fixed_pf", "pf": -0.95},
    ]
    env = load(services, "ov-mix", rows)
    assert env["success"], env["errors"]
    assert sum("fault_current_pu not given" in w for w in env["warnings"]) == len(rows)
    r = pf(services, "ov-mix")
    assert r["success"] and r["data"]["converged"]


@pytest.mark.db
def test_overlay_rejected_against_feeder(loaded, services):
    unknown = load(services, "ov-bad", [{**PV500, "bus": "no-such-bus"}])
    assert unknown["errors"][0]["code"] == "invalid_input" and "not on the feeder" in unknown["errors"][0]["message"]
    other_feeder = load(services, "ov-bad", [{**PV500, "bus": "671"}], n=123)  # an IEEE 13 bus
    assert other_feeder["errors"][0]["code"] == "invalid_input"
    # A single-phase bus of IEEE 123 cannot take a three-phase or other-phase DER.
    assert load(services, "ov-1ph")["success"]
    s = services.store.get("ov-1ph")
    one = next(s.names[b][1] for b in sorted(s.names) if b.startswith("cn_") and engine.bus_exists(s.dss, b)
               and [n for n in engine.bus_info(s.dss, b)["nodes"] if n in (1, 2, 3)] == [1])
    wrong = load(services, "ov-bad", [{**PV500, "bus": one, "phases": "B", "kw": 10, "kva": 11}])
    assert wrong["errors"][0]["code"] == "invalid_input" and "not all present" in wrong["errors"][0]["message"]
    ok = load(services, "ov-1ph-ok", [{**PV500, "bus": one, "phases": "A", "kw": 10, "kva": 11}])
    assert ok["success"], ok["errors"]
    dup = load(services, "ov-bad", [PV500, PV500])
    assert "duplicate id" in dup["errors"][0]["message"]
    raw = load(services, "ov-bad", [{**PV500, "kva": 1}])
    assert raw["errors"][0]["code"] == "invalid_input"


@pytest.mark.db
def test_overlay_survives_rehydration(loaded, ds, tmp_path):
    from feederline_mcp.adapters.local import PostgresStudySink

    a = Services(ds, PostgresStudySink(ds), SessionStore(snapshot_dir=tmp_path))
    env = load(a, "ov-rh", [PV500, {"bus": "76", "phases": "ABC", "kw": 200, "kva": 220, "control_mode": "volt_var"}])
    assert env["success"]
    first = pf(a, "ov-rh")
    b = Services(ds, PostgresStudySink(ds), SessionStore(snapshot_dir=tmp_path))  # a restart or another replica
    second = pf(b, "ov-rh")
    s = b.store.get("ov-rh")
    assert second["success"] and s.rehydrated
    assert second["data"] == first["data"]
    assert [r["id"] for r in s.model.der_overlay] == ["Q-1001", None]
    assert "der_overlay_0" in s.names and engine.element_exists(s.dss, "PVSystem.der_overlay_0")


@pytest.mark.db
def test_compare_cases_keeps_overlay(loaded, services):
    assert load(services, "ov-cmp", [PV500])["success"]
    env = run_tool(services, "ov-cmp", P, "compare_cases", compare_cases.CompareCasesInput, {"baseline": "planning"},
                   lambda s, a: compare_cases.execute(services, s, a))
    assert env["success"]
    total = next(r for r in env["data"]["rows"] if r["metric"] == "total_load_kw")
    assert total["delta"] == pytest.approx(0, abs=0.01)  # the planning baseline is recompiled with the same overlay
