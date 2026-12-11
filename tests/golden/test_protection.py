# SPDX-License-Identifier: Apache-2.0
"""check_protection on IEEE 34 and 123 with the bundled synthetic settings; never ok when it cannot evaluate."""

from __future__ import annotations

import pytest

from feederline_mcp import engine
from feederline_mcp.adapters.base import Principal
from feederline_mcp.tools._runner import run_tool
from feederline_mcp.tools.engine import load_feeder, protection, tcc
from loaders.common import mrid
from tests.conftest import LOADER_URL

P = Principal("tester", ["*"])


@pytest.fixture(scope="module")
def settings_loaded(loaded):
    from loaders import protection as prot

    return {r: prot.load(r, LOADER_URL) for r in ("IEEE34", "IEEE123")}


def load(services, sid, n):
    raw = {"root_mrid": str(mrid(f"ieee{n}", "breaker", "head")), "region_code": f"IEEE{n}", "case": "planning"}
    assert run_tool(services, sid, P, "load_feeder", load_feeder.LoadFeederInput, raw,
                    lambda s, a: load_feeder.execute(services, s, a), needs_model=False)["success"]


def check(services, sid, **raw):
    return run_tool(services, sid, P, "check_protection", protection.CheckProtectionInput, raw,
                    lambda s, a: protection.execute(services, s, a))


def by(env, device, chk):
    return next(r for r in env["data"]["rows"] if r["device"] == device and r["check"] == chk)


def test_tcc_curves():
    fuse = {"kind": "points", "axis": "amps", "points": [[100, 100], [1000, 0.1]]}
    assert tcc.operate_time(fuse, 50, None) is None
    assert tcc.operate_time(fuse, 316.2278, None) == pytest.approx(3.162, rel=1e-3)  # log-log midpoint
    vi = {"kind": "ieee", "params": {"A": 19.61, "B": 0.491, "p": 2.0, "TD": 1.0}}
    assert tcc.operate_time(vi, 200, 100) == pytest.approx(19.61 / 3 + 0.491)
    assert tcc.operate_time(vi, 90, 100) is None


@pytest.mark.db
def test_ieee123_small_der_ok_and_fuse_saving(settings_loaded, services, tmp_path):
    load(services, "pr123", 123)
    s = services.store.get("pr123")
    before, after = tmp_path / "b", tmp_path / "a"
    before.mkdir(), after.mkdir()
    engine.save_circuit(s.dss, str(before))
    # Bus 10 is downstream of recloser R1 (L7) and fuse F9 (L9, 8-9).
    env = check(services, "pr123", der=[{"bus": "10", "kva": 25}], poi_bus="10")
    assert env["success"], env["errors"]
    d = env["data"]
    assert d["summary"]["method_status"] == "pending_protection_engineer_review"
    assert {"IEEE123 fuse F9", "IEEE123 recloser R1", "IEEE123 feeder relay"} <= set(d["summary"]["devices"])
    # Duty = bolted fault current just downstream of the device + all DER (25 kVA on one 2.4 kV phase at 1.2 pu:
    # 1.2 * 25 / 2.4018 = 12.49 A).
    der_a = 1.2 * 25 / (4.16 / 3 ** 0.5)
    assert d["summary"]["der_fault_current_a"] == pytest.approx(der_a, abs=0.05)
    f9 = by(env, "IEEE123 fuse F9", "interrupting_duty")
    assert f9["limit"] == pytest.approx(12000 * 0.9) and f9["verdict"] == "ok"
    assert by(env, "IEEE123 recloser R1", "interrupting_duty")["verdict"] == "ok"
    # The public IEEE 123 model has a stiff source, so the substation bus fault level exceeds any breaker rating.
    assert by(env, "IEEE123 feeder relay", "interrupting_duty")["verdict"] == "fail"
    reach = by(env, "IEEE123 fuse F9", "reach")
    assert reach["value"] > reach["limit"]
    coord = next(r for r in d["rows"] if r["check"] == "coordination" and "F9" in r["reason"])
    assert coord["curve_source"] == "utility" and coord["value"] is not None
    recl = by(env, "IEEE123 recloser R1", "reclosing")
    assert recl["verdict"] == "fail" and recl["limit"] == 0.5  # 2 s cease-to-energise vs 0.5 s first open interval
    assert by(env, "POI", "grounding")["verdict"] == "ok"
    engine.save_circuit(s.dss, str(after))
    for f in before.iterdir():
        assert f.read_text().splitlines()[1:] == (after / f.name).read_text().splitlines()[1:], f.name


@pytest.mark.db
def test_large_der_desensitises_and_trips_sympathetically(settings_loaded, services):
    load(services, "pr123b", 123)
    small = check(services, "pr123b", der=[{"bus": "10", "kva": 25}], poi_bus="10", checks=["sympathetic_trip", "reach"])
    big = check(services, "pr123b", der=[{"bus": "10", "kva": 8000, "fault_current_pu": 2.0}], poi_bus="10",
                checks=["sympathetic_trip", "reach"])
    assert by(small, "IEEE123 feeder relay", "sympathetic_trip")["verdict"] == "ok"
    assert by(big, "IEEE123 feeder relay", "sympathetic_trip")["verdict"] == "fail"
    assert by(big, "IEEE123 fuse F9", "reach")["value"] < by(small, "IEEE123 fuse F9", "reach")["value"]


@pytest.mark.db
def test_missing_settings_are_marginal_never_ok(settings_loaded, services):
    load(services, "pr13", 13)  # IEEE 13 has no protection settings: the head breaker gets default curves
    env = check(services, "pr13", der=[{"bus": "675", "kva": 100}], poi_bus="675")
    assert env["success"], env["errors"]
    head = [r for r in env["data"]["rows"] if r["device"] == "IEEE13 Head"]
    assert head and all(r["verdict"] != "ok" for r in head)
    assert all(r["curve_source"] == "default" for r in head)
    assert env["data"]["summary"]["default_curves_used"] is True


@pytest.mark.db
def test_ieee34(settings_loaded, services):
    load(services, "pr34", 34)
    env = check(services, "pr34", der=[{"bus": "810", "kva": 20}], poi_bus="810")
    assert env["success"], env["errors"]
    assert {"IEEE34 fuse F4", "IEEE34 recloser R1", "IEEE34 feeder relay"} <= set(env["data"]["summary"]["devices"])
    assert {r["verdict"] for r in env["data"]["rows"]} <= {"ok", "marginal", "fail"}
