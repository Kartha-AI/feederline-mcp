# SPDX-License-Identifier: Apache-2.0
"""fault_study include_der_contribution: hand-checked inverter contributions on IEEE 13 and 34, circuit restored."""

from __future__ import annotations

import math

import pytest

from feederline_mcp import engine
from feederline_mcp.adapters.base import Principal
from feederline_mcp.tools._runner import run_tool
from feederline_mcp.tools.engine import fault_study, load_feeder
from loaders.common import mrid

pytestmark = pytest.mark.db
P = Principal("tester", ["*"])


def load(services, sid, n, overlay):
    raw = {"root_mrid": str(mrid(f"ieee{n}", "breaker", "head")), "region_code": f"IEEE{n}", "case": "planning",
           "der_overlay": overlay}
    env = run_tool(services, sid, P, "load_feeder", load_feeder.LoadFeederInput, raw,
                   lambda s, a: load_feeder.execute(services, s, a), needs_model=False)
    assert env["success"], env["errors"]
    return env


def fault(services, sid, **raw):
    return run_tool(services, sid, P, "fault_study", fault_study.FaultStudyInput, raw,
                    lambda s, a: fault_study.execute(services, s, a))


def rows(env, kind):
    return [r for r in env["data"]["rows"] if r["kind"] == kind]


def test_ieee13_hand_checked(loaded, services, tmp_path):
    # 500 kVA three-phase PV at 675 (4.16 kV), 1.2 x rated: 1.2 * 500 / (sqrt(3) * 4.16) = 83.27 A per phase.
    # 50 kVA single-phase PV on phase B at 675, default 1.2 x rated: 1.2 * 50 / (4.16 / sqrt(3)) = 24.98 A.
    load(services, "fd13", 13, [
        {"id": "PV3", "bus": "675", "phases": "ABC", "kw": 500, "kva": 500, "fault_current_pu": 1.2},
        {"id": "PV1", "bus": "675", "phases": "B", "kw": 50, "kva": 50},
    ])
    s = services.store.get("fd13")
    before, after = tmp_path / "b", tmp_path / "a"
    before.mkdir(), after.mkdir()
    engine.save_circuit(s.dss, str(before))
    env = fault(services, "fd13", bus="675", fault_type="3ph", include_der_contribution=True)
    assert env["success"], env["errors"]
    i3 = 1.2 * 500 / (math.sqrt(3) * 4.16)
    i1 = 1.2 * 50 / (4.16 / math.sqrt(3))
    contrib = rows(env, "der_contribution")
    pv3 = [r for r in contrib if r["name"] == "overlay PV3"]
    pv1 = [r for r in contrib if r["name"] == "overlay PV1"]
    assert sorted(r["phase"] for r in pv3) == ["A", "B", "C"] and all(r["current_a"] == pytest.approx(i3, abs=0.1)
                                                                       for r in pv3)
    assert [r["phase"] for r in pv1] == ["B"] and pv1[0]["current_a"] == pytest.approx(i1, abs=0.1)
    summ = env["data"]["summary"]["der_contribution"]
    assert summ["per_phase"]["A"]["der_a"] == pytest.approx(i3, abs=0.1)
    assert summ["per_phase"]["B"]["der_a"] == pytest.approx(i3 + i1, abs=0.2)
    assert summ["aggregate_der_a"] == pytest.approx(i3 + i1, abs=0.2)
    for ph, p in summ["per_phase"].items():
        assert p["with_der_a"] == pytest.approx(p["without_der_a"] + p["der_a"], abs=0.11), ph
        assert p["without_der_a"] > 1000
    assert any("PV1" in d for d in summ["defaulted"]) and not any("PV3" in d for d in summ["defaulted"])
    assert any("defaulted" in w and "PV1" in w for w in env["warnings"])
    # A single-line-to-ground fault on A sees only the phase-A contributions.
    slg = fault(services, "fd13", bus="675", fault_type="slg", include_der_contribution=True)
    assert set(slg["data"]["summary"]["der_contribution"]["per_phase"]) == {"A"}
    assert {r["phase"] for r in rows(slg, "der_contribution")} == {"A"}
    # The same contribution reaches a fault elsewhere on the feeder (current-limited, conservative).
    up = fault(services, "fd13", bus="671", fault_type="3ph", include_der_contribution=True)
    assert up["data"]["summary"]["der_contribution"]["per_phase"]["A"]["der_a"] == pytest.approx(i3, abs=0.1)
    engine.save_circuit(s.dss, str(after))
    for f in before.iterdir():
        assert f.read_text().splitlines()[1:] == (after / f.name).read_text().splitlines()[1:], f.name


def test_ieee34_hand_checked(loaded, services):
    # 1 MVA three-phase PV at 848 (24.9 kV), 1.1 x rated: 1.1 * 1000 / (sqrt(3) * 24.9) = 25.51 A per phase.
    load(services, "fd34", 34, [{"id": "PV", "bus": "848", "phases": "ABC", "kw": 1000, "kva": 1000,
                                 "fault_current_pu": 1.1}])
    env = fault(services, "fd34", bus="848", include_der_contribution=True)
    assert env["success"], env["errors"]
    summ = env["data"]["summary"]["der_contribution"]
    i = 1.1 * 1000 / (math.sqrt(3) * 24.9)
    assert summ["aggregate_der_a"] == pytest.approx(i, abs=0.1) and summ["der_count"] == 1
    assert summ["max_fault_current_with_der_a"] == pytest.approx(summ["max_fault_current_without_der_a"] + i, abs=0.2)
    assert summ["defaulted"] == []


def test_flag_off_leaves_output_unchanged(loaded, services):
    load(services, "fd-off", 13, [{"bus": "675", "phases": "ABC", "kw": 500, "kva": 500}])
    env = fault(services, "fd-off", bus="675")
    assert "der_contribution" not in env["data"]["summary"]
    assert {r["kind"] for r in env["data"]["rows"]} <= {"bolted_isc", "fault_current", "through_current"}


def test_no_der(loaded, services):
    load(services, "fd-none", 13, [])
    env = fault(services, "fd-none", bus="671", include_der_contribution=True)
    summ = env["data"]["summary"]["der_contribution"]
    assert summ["der_count"] == 0 and summ["aggregate_der_a"] == 0
    assert summ["max_fault_current_with_der_a"] == summ["max_fault_current_without_der_a"]
