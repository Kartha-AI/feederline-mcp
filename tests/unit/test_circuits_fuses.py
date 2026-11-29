# SPDX-License-Identifier: Apache-2.0
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from feederline_mcp.compiler.validate import switch_stale
from feederline_mcp.tools.sql import common
from tests import smartds_mini


def test_each_circuit_is_a_line_container_and_the_rest_is_in_the_substation(tmp_path):
    rows = smartds_mini.build(smartds_mini.write(tmp_path))
    lines = {r["mrid"]: r["name"] for r in rows.tables["line"]}
    levels = {r["mrid"]: r["name"] for r in rows.tables["voltage_level"]}
    where = {r["name"]: {**lines, **levels}[r["equipment_container_mrid"]] for r in rows.tables["conducting_equipment"]}
    assert where == {
        "mini Head": "mini 69 kV", "BANK": "mini 69 kV", "SB_EXIT1": "mini 12.47 kV", "SB_EXIT2": "mini 12.47 kV",
        "AMAIN": "A1", "FUSE(A)": "A1", "ABRANCH": "A1", "ALOAD": "A1",
        "BMAIN": "B1", "FUSE(B)": "B1", "BBRANCH": "B1", "BLOAD": "B1",
    }


def test_fuses_are_switches_that_keep_their_line_mrid(tmp_path):
    source = smartds_mini.write(tmp_path)
    before, after = smartds_mini.build(source, fuses=False), smartds_mini.build(source)

    def equipment(rows):
        return {r["name"]: r for r in rows.tables["conducting_equipment"]}

    old, new = equipment(before)["FUSE(A)"], equipment(after)["FUSE(A)"]
    assert (old["cim_class"], new["cim_class"]) == ("ACLineSegment", "Fuse") and old["mrid"] == new["mrid"]
    assert old["attrs"] == new["attrs"]  # the same impedance
    switch = next(r for r in after.tables["switch"] if r["mrid"] == new["mrid"])
    assert not switch["open"] and not switch["normal_open"] and switch["rated_current"] > 0
    assert new["mrid"] not in {r["mrid"] for r in after.tables["ac_line_segment"]}
    assert new["mrid"] not in {r["power_system_resource_mrid"] for r in after.tables["measurement"]}


def test_a_fuse_without_a_position_measurement_is_never_stale():
    now = datetime.now(UTC)
    row = {"cim_class": "Fuse", "open_ts": now - timedelta(days=30), "scan_interval": None}
    assert not switch_stale(row, now)
    assert switch_stale({**row, "scan_interval": 10}, now)
    assert switch_stale({**row, "cim_class": "LoadBreakSwitch"}, now)


def test_circuits_are_reported_only_when_there_are_several(monkeypatch):
    a, b, sub, line1, line2 = (uuid4() for _ in range(5))

    def row(mrid, circuit, name):
        return {"mrid": mrid, "nominal_kv": 12.47, "equipment_kind": None, "circuit_mrid": circuit, "circuit_name": name}

    found = [row(a, line1, "X"), row(sub, None, None)]
    monkeypatch.setattr(common, "rows", lambda c, sql, params: found)
    one = common.equipment_fields(None, [a, sub])
    assert one.circuits == [] and one.of(a) == {"nominal_kv": 12.47}
    found.append(row(b, line2, "W"))
    two = common.equipment_fields(None, [a, b, sub])
    assert two.circuits == [{"mrid": str(line2), "name": "W"}, {"mrid": str(line1), "name": "X"}]
    assert two.of(a)["circuit_mrid"] == str(line1) and two.of(sub)["circuit_mrid"] is None
    assert two.of(uuid4()) == {}
