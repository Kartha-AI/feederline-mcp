# SPDX-License-Identifier: Apache-2.0
"""DER overlay: validated rows of DER that are not in the CIM model (queued or proposed), added to a compiled feeder.

A client never sends engine text. It sends rows (bus, phases, kW, kVA, technology, control mode, fault current
ratio); this module checks each row against the feeder being compiled (the bus exists, the phases are a subset of
the bus's) and emits the DER with the same element classes the compiler uses for CIM DER. The resolved rows go into
the model record, so a study can say which overlay it ran with and a session rebuilt from its snapshot keeps it.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import emit

MAX_ROWS = 500
# Smart-inverter controls take more control iterations than the engine's default 10 to settle on a large feeder.
CONTROL_ITERATIONS = 100
DEFAULT_FAULT_CURRENT_PU = 1.2  # inverter-based DER, multiple of rated current, when the caller gives none
OVERLAY_NS = uuid.UUID("5b1b1f3e-0c1e-4f1e-9a57-6f7665726c61")
PREFIX = "der_overlay_"
PHASE_CODES = {"A", "B", "C", "AB", "BC", "AC", "ABC", "s1", "s2", "s12"}

# IEEE 1547-2018 Category B default curves (per unit of rated voltage; reactive power per unit of rated kVA).
VOLT_VAR = ([0.5, 0.92, 0.98, 1.02, 1.08, 1.5], [0.44, 0.44, 0.0, 0.0, -0.44, -0.44])
VOLT_WATT = ([0.5, 1.06, 1.10, 1.5], [1.0, 1.0, 0.2, 0.2])

Technology = Literal["pv", "storage", "pv_storage"]
ControlMode = Literal["unity_pf", "fixed_pf", "volt_var", "volt_watt", "volt_var_volt_watt"]


class OverlayError(ValueError):
    """A row that does not fit the feeder being compiled (unknown bus, phases not on the bus)."""


class DerOverlayRow(BaseModel):
    """One DER to add to the session circuit. kW is the AC output studied (full export), kVA the inverter rating."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$",
                           description="Caller's reference (e.g. a queue or application id), echoed in the model record")
    bus: str = Field(min_length=1, max_length=200, description="Connectivity node mRID, name or DSS bus name")
    phases: str = Field(description="A, B, C, AB, BC, AC, ABC, or split-phase s1, s2, s12")
    kw: float = Field(ge=0, le=100_000)
    kva: float = Field(gt=0, le=100_000)
    technology: Technology = "pv"
    control_mode: ControlMode = "unity_pf"
    pf: float | None = Field(default=None, ge=-1, le=1, description="Fixed power factor, fixed_pf only (|pf| >= 0.8)")
    fault_current_pu: float | None = Field(default=None, ge=1.0, le=3.0,
                                           description="Fault current as a multiple of rated current (default 1.2)")

    @field_validator("phases")
    @classmethod
    def phase_code(cls, v: str) -> str:
        code = v if v.startswith("s") else "".join(sorted(v.upper()))
        if code == "AC" or code in PHASE_CODES:
            return code
        raise ValueError(f"phases must be one of {sorted(PHASE_CODES)}")

    @model_validator(mode="after")
    def consistent(self) -> DerOverlayRow:
        if self.kva < self.kw:
            raise ValueError("kva must be at least kw")
        if self.control_mode == "fixed_pf":
            if self.pf is None or abs(self.pf) < 0.8:
                raise ValueError("fixed_pf needs pf with |pf| between 0.8 and 1")
        elif self.pf is not None:
            raise ValueError("pf is only allowed with control_mode fixed_pf")
        return self


def bus_phases(rows: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    """str(connectivity node mRID) -> engine node numbers present at it, from every terminal-bearing row."""
    out: dict[str, set[str]] = {}

    def add(cn: Any, phases: str | None) -> None:
        if cn is not None and phases:
            out.setdefault(str(cn), set()).update(emit.node_list(phases))

    for r in rows:
        if "cn1" in r:
            add(r["cn1"], r.get("phases1"))
            add(r["cn2"], r.get("phases2"))
        elif "ends" in r:
            for e in r["ends"]:
                add(e["cn"], e["phases"])
        else:
            add(r.get("cn"), r.get("phases"))
    return out


def _lookup(nodes: Iterable[Mapping[str, Any]], out: emit.Emitted) -> dict[str, str]:
    """Every way a row may name a bus (mRID, node name, DSS bus name), lower-cased -> str(mRID)."""
    keys: dict[str, str] = {}
    for n in nodes:
        m = str(n["mrid"])
        for k in (m, out.bus_base(m), n.get("name")):
            if k:
                keys.setdefault(str(k).strip().lower(), m)
    return keys


def apply(rows: list[DerOverlayRow], nodes: list[Mapping[str, Any]], phases_at: dict[str, set[str]],
          nominal_kv: Mapping[str, float], out: emit.Emitted) -> list[dict[str, Any]]:
    """Check and emit each row; returns the model record entries. Raises OverlayError on the first bad row."""
    if len(rows) > MAX_ROWS:
        raise OverlayError(f"der_overlay has {len(rows)} rows; at most {MAX_ROWS}")
    keys = _lookup(nodes, out)
    node_names = {str(n["mrid"]): n.get("name") or out.bus_base(n["mrid"]) for n in nodes}
    record: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if any(r.control_mode in ("volt_var", "volt_watt", "volt_var_volt_watt") for r in rows):
        out.add(f"Set maxcontroliter={CONTROL_ITERATIONS}")
    for i, row in enumerate(rows):
        where = f"der_overlay[{i}]"
        cn = keys.get(row.bus.strip().lower())
        if cn is None:
            raise OverlayError(f"{where}: bus {row.bus!r} is not on the feeder being compiled")
        have = phases_at.get(cn, set())
        want = set(emit.node_list(row.phases))
        if not want <= have:
            have_s = "".join(sorted(have)) or "none"
            raise OverlayError(f"{where}: phases {row.phases} are not all present at bus {node_names[cn]} (nodes {have_s})")
        kv_ll = float(nominal_kv.get(cn) or 0)
        if kv_ll <= 0:
            raise OverlayError(f"{where}: bus {node_names[cn]} has no nominal voltage")
        if row.id is not None:
            if row.id in seen_ids:
                raise OverlayError(f"{where}: duplicate id {row.id!r}")
            seen_ids.add(row.id)
        name = f"{PREFIX}{i}"
        label = f"overlay {row.id or i}"
        mrid = uuid.uuid5(OVERLAY_NS, f"{row.id or i}:{cn}:{row.phases}")
        emit_der(name, out.bus_base(cn), row, kv_ll, out)
        out.names[name] = (mrid, label)
        record.append({
            "id": row.id, "dss_name": name, "mrid": str(mrid), "bus": node_names[cn], "bus_mrid": cn,
            "phases": row.phases, "kw": row.kw, "kva": row.kva, "technology": row.technology,
            "control_mode": row.control_mode, "pf": row.pf,
            "fault_current_pu": row.fault_current_pu if row.fault_current_pu is not None else DEFAULT_FAULT_CURRENT_PU,
            "fault_current_pu_defaulted": row.fault_current_pu is None,
        })
    return record


def element_kv(phases: str, kv_ll: float) -> tuple[int, float, str]:
    """(engine phases, element kV, node suffix) for a DER on these phases of a bus whose line-to-line kV is kv_ll."""
    nodes = emit.node_list(phases)
    suffix = "".join(f".{n}" for n in nodes)
    if phases == "s12":
        return 1, kv_ll, suffix  # across both legs of a 120/240 V secondary
    if phases in ("s1", "s2"):
        return 1, kv_ll / 2, suffix
    n = len(nodes)
    if n == 1:
        return 1, kv_ll / math.sqrt(3), suffix
    if n == 2:
        return 1, kv_ll, suffix  # phase-to-phase connection
    return 3, kv_ll, suffix


def emit_der(name: str, bus_base: str, row: DerOverlayRow, kv_ll: float, out: emit.Emitted) -> None:
    n, kv, suffix = element_kv(row.phases, kv_ll)
    f = emit.fmt
    pf = row.pf if row.control_mode == "fixed_pf" and row.pf is not None else 1.0
    bus = bus_base + suffix
    if row.technology == "storage":
        if row.kw > 0:
            out.add(f"New Storage.{name} bus1={bus} phases={n} kv={f(kv)} kva={f(row.kva)} kwrated={f(row.kw)}"
                    f" kwhrated={f(4 * row.kw)} kwhstored={f(4 * row.kw)} pf={f(pf)} dispmode=external"
                    " state=discharging %discharge=100")
        else:
            out.add(f"New Storage.{name} bus1={bus} phases={n} kv={f(kv)} kva={f(row.kva)} kwrated={f(row.kva)}"
                    f" kwhrated={f(4 * row.kva)} kwhstored={f(2 * row.kva)} pf={f(pf)} dispmode=external state=idling")
        der_ref = f"Storage.{name}"
    else:  # pv, and pv_storage studied as one inverter at its combined AC output
        out.add(f"New PVSystem.{name} bus1={bus} phases={n} kv={f(kv)} kva={f(row.kva)} pmpp={f(row.kw)}"
                f" irradiance=1 pf={f(pf)}")
        der_ref = f"PVSystem.{name}"
    if row.control_mode in ("volt_var", "volt_var_volt_watt"):
        xs, ys = VOLT_VAR
        out.add(f"New XYcurve.vv_{name} npts={len(xs)} xarray=[{' '.join(map(f, xs))}] yarray=[{' '.join(map(f, ys))}]")
    if row.control_mode in ("volt_watt", "volt_var_volt_watt"):
        xs, ys = VOLT_WATT
        out.add(f"New XYcurve.vw_{name} npts={len(xs)} xarray=[{' '.join(map(f, xs))}] yarray=[{' '.join(map(f, ys))}]")
    if row.control_mode == "volt_var":
        out.add(f"New InvControl.ic_{name} DERList=[{der_ref}] mode=VOLTVAR vvc_curve1=vv_{name}"
                " voltage_curvex_ref=rated")
    elif row.control_mode == "volt_watt":
        out.add(f"New InvControl.ic_{name} DERList=[{der_ref}] mode=VOLTWATT voltwatt_curve=vw_{name}"
                " voltage_curvex_ref=rated VoltwattYAxis=PMPPPU")
    elif row.control_mode == "volt_var_volt_watt":
        out.add(f"New InvControl.ic_{name} DERList=[{der_ref}] CombiMode=VV_VW vvc_curve1=vv_{name}"
                f" voltwatt_curve=vw_{name} voltage_curvex_ref=rated VoltwattYAxis=PMPPPU")


def rows_from_record(record: Iterable[Mapping[str, Any]]) -> list[DerOverlayRow]:
    """The rows a model record was compiled with, to compile the same overlay again (compare_cases)."""
    return [DerOverlayRow(id=r.get("id"), bus=r["bus_mrid"], phases=r["phases"], kw=r["kw"], kva=r["kva"],
                          technology=r["technology"], control_mode=r["control_mode"], pf=r.get("pf"),
                          fault_current_pu=None if r.get("fault_current_pu_defaulted") else r.get("fault_current_pu"))
            for r in record]
