# SPDX-License-Identifier: Apache-2.0
"""check_voltages flicker mode on IEEE 13 (secondary modelled behind XFM1) and IEEE 123 (estimated)."""

from __future__ import annotations

import math

import pytest

from feederline_mcp import engine
from feederline_mcp.adapters.base import Principal
from feederline_mcp.tools._runner import run_tool
from feederline_mcp.tools.engine import load_feeder, voltages
from loaders.common import mrid

pytestmark = pytest.mark.db
P = Principal("tester", ["*"])


def load(services, sid, n):
    raw = {"root_mrid": str(mrid(f"ieee{n}", "breaker", "head")), "region_code": f"IEEE{n}", "case": "planning"}
    assert run_tool(services, sid, P, "load_feeder", load_feeder.LoadFeederInput, raw,
                    lambda s, a: load_feeder.execute(services, s, a), needs_model=False)["success"]


def cv(services, sid, **raw):
    return run_tool(services, sid, P, "check_voltages", voltages.CheckVoltagesInput, raw,
                    lambda s, a: voltages.execute(s, a, services))


def test_flicker_secondary_modelled_ieee13(loaded, services, tmp_path):
    load(services, "fl13", 13)
    s = services.store.get("fl13")
    before, after = tmp_path / "b", tmp_path / "a"
    before.mkdir(), after.mkdir()
    engine.save_circuit(s.dss, str(before))
    env = cv(services, "fl13", mode="flicker", der_bus="634", der_kw=100)
    assert env["success"], env["errors"]
    d = env["data"]
    assert d["estimated"] is False and d["transformer"] == "XFM1"
    assert 0 < d["dv_pct_transformer_lv"] <= d["dv_pct_poi"] + 1e-9 and d["v_pu_at_max_export"] > 0.9
    bigger = cv(services, "fl13", mode="flicker", der_bus="634", der_kw=300)["data"]
    assert bigger["dv_pct_poi"] > d["dv_pct_poi"] * 2  # roughly proportional to the step
    engine.save_circuit(s.dss, str(after))
    for f in before.iterdir():
        assert f.read_text().splitlines()[1:] == (after / f.name).read_text().splitlines()[1:], f.name


def test_flicker_estimated_ieee123(loaded, services):
    load(services, "fl123", 123)
    defaults = {"transformer_kva": 25, "transformer_pct_z": 2.5, "transformer_x_over_r": 2.0,
                "service_drop_r_ohm": 0.03, "service_drop_x_ohm": 0.01, "secondary_kv": 0.24}
    env = cv(services, "fl123", mode="flicker", der_bus="83", der_kw=10, der_phases="A", secondary_defaults=defaults)
    assert env["success"], env["errors"]
    d = env["data"]
    assert d["estimated"] is True and "no secondary modelled" in d["basis"] and env["warnings"]
    # Hand check of the estimated secondary: transformer %R = 2.5 / sqrt(1 + 2^2) = 1.1180; 10 kW / 25 kVA x 1.1180 =
    # 0.4472 %; service drop 10 kW x 0.03 ohm / 240 V^2 = 0.5208 %.
    dv_tx = 10 / 25 * 2.5 / math.sqrt(5)
    dv_drop = 10_000 * 0.03 / 240 ** 2 * 100
    assert d["dv_pct_transformer_lv"] - d["dv_pct_worst_neighbour"] == pytest.approx(0)
    assert d["dv_pct_poi"] - d["dv_pct_transformer_lv"] == pytest.approx(dv_drop, abs=1e-4)
    primary = d["dv_pct_transformer_lv"] - dv_tx
    assert 0 < primary < 0.5


def test_steady_mode_unchanged_and_validation(loaded, services):
    load(services, "fl-st", 13)
    env = cv(services, "fl-st", min_pu=0.97, max_pu=1.03)
    assert set(env["data"]) == {"violations", "count", "worst", "compliant"}
    bad = cv(services, "fl-st", mode="flicker", der_bus="634")
    assert bad["errors"][0]["code"] == "invalid_input"
