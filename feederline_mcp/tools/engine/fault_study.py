# SPDX-License-Identifier: Apache-2.0
"""fault_study: bolted short-circuit current at a bus, and the current through each protective device upstream for a
fault of a given type and impedance. The circuit is restored afterwards."""

from __future__ import annotations

import math
from typing import Any, Literal

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field

from ... import engine
from ...compiler import emit, scope
from ...compiler.overlay import DEFAULT_FAULT_CURRENT_PU
from ...compiler.scope import ScopeError
from ...sessions import Session
from ...shapes import TableData, columns, dump
from ...studies import Envelope, ToolError, resolve_bus
from .._runner import Output, Services, invoke
from ..annotations import READ_ONLY
from ..sql import queries as sql_queries
from ..sql.common import Feeders
from ..sql.topology import upstream
from ._shared import PHASE, sql_call

DER_BASIS = ("inverter-based DER: current-limited source at fault_current_pu x rated current, added arithmetically "
             "(a conservative upper bound); synchronous DER: solved with its subtransient reactance")
DEFAULT_XDPP_PU = 0.20  # the engine's Generator default when the CIM carries no subtransient reactance

FaultType = Literal["3ph", "slg", "ll"]


class FaultStudyInput(BaseModel):
    bus: str = Field(min_length=1, max_length=200)
    fault_type: FaultType = "3ph"
    impedance_ohm: float = Field(default=0.0, ge=0, le=1000)
    include_der_contribution: bool = False
    request_id: str | None = Field(default=None, max_length=128)


def protective_chain(services: Services, s: Session, bus: str) -> list[tuple[str, object, str, str]]:
    """(dss name, mRID, name, CIM class) of the protective devices between the bus and the feeder head."""
    feeding = next((ln for ln in engine.lines(s.dss) if ln["bus2"] == bus), None) \
        or next((ln for ln in engine.lines(s.dss) if ln["bus1"] == bus), None)
    if feeding is None or feeding["dss_name"] not in s.names:
        return []
    c = sql_call(services, s)
    try:
        a = scope.anchor(c.ds, c.principal, s.names[feeding["dss_name"]][0], s.model.case_kind)
    except ScopeError:
        return []
    path, _ = upstream(c, a, s.model.case_kind, Feeders(c, s.model.region_code))
    out = []
    for h in path.hops:
        dss = emit.dss_name(h.mrid)
        if h.protective and dss in s.names:
            out.append((dss, h.mrid, h.name, h.cim_class))
    return out


def _fault_currents(s: Session, bus: str, fault_type: str, impedance_ohm: float, nodes: list[int]) -> dict[int, float]:
    """Current (A) into a fault at the bus, per phase node, on the circuit as it stands (caller sweeps)."""
    engine.run(s.dss, ["Set mode=faultstudy"])
    s.dss.ActiveCircuit.Solution.Solve()
    engine.run(s.dss, emit.fault(bus, fault_type, impedance_ohm, nodes))
    res = engine.solve(s.dss, 100, "off", "direct")
    if not res.converged:
        raise ToolError("not_converged", "fault solution did not converge", iterations=res.iterations)
    full = f"Fault.{emit.FAULT_NAME}"
    return {n: a for n, a in zip(engine.element_nodes(s.dss, full), engine.element_currents(s.dss, full), strict=False)
            if n in PHASE}


def _rated_phase_current(d: dict[str, Any]) -> float:
    """Rated current (A) per conductor of a DER element: kVA over its element voltage and phases."""
    kv = d["kv"]
    if kv <= 0 or d["kva"] <= 0:
        return 0.0
    return d["kva"] / (math.sqrt(3) * kv) if d["phases"] == 3 else d["kva"] / kv


def der_contribution(services: Services, s: Session, bus: str, args: FaultStudyInput, nodes: list[int]
                     ) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Per-DER and aggregate fault contribution at the faulted bus, and the fault current with and without DER."""
    overlay = {r["dss_name"]: r for r in s.model.der_overlay}
    ders = engine.der_elements(s.dss)
    mrids = [s.names[d["name"]][0] for d in ders if d["name"] in s.names and d["name"] not in overlay]
    attrs = {r["mrid"]: r for r in services.ds.query(sql_queries.DER_ATTRS, {"mrids": mrids}, s.principal.region_codes)
             } if mrids else {}
    fault_phases = set(nodes) if args.fault_type == "3ph" else {nodes[0]} if args.fault_type == "slg" \
        else {nodes[0], nodes[1]}
    rows: list[dict[str, Any]] = []
    inverter = {n: 0.0 for n in fault_phases}
    synchronous_names: list[str] = []
    defaulted: list[str] = []
    for d in ders:
        mrid, human = s.names.get(d["name"], (None, d["name"]))
        full = f"{d['cls']}.{d['name']}"
        if d["cls"] == "Generator":
            synchronous_names.append(full)
            a = attrs.get(mrid) or {}
            if (a.get("attrs") or {}).get("xdpp") is None:
                defaulted.append(f"{human}: no subtransient reactance in the model; {DEFAULT_XDPP_PU} pu used")
            continue
        if d["name"] in overlay:
            fpu = overlay[d["name"]]["fault_current_pu"]
            if overlay[d["name"]]["fault_current_pu_defaulted"]:
                defaulted.append(f"{human}: fault_current_pu not given; {fpu} used")
            cls = "DerOverlay"
        else:
            a = attrs.get(mrid) or {}
            fpu = (a.get("attrs") or {}).get("fault_current_pu")
            cls = a.get("cim_class") or d["cls"]
            if fpu is None:
                fpu = DEFAULT_FAULT_CURRENT_PU
                defaulted.append(f"{human}: no fault_current_pu in the model; {fpu} used")
        amps = float(fpu) * _rated_phase_current(d)
        for n in d["nodes"]:
            if n in fault_phases:
                inverter[n] += amps
                rows.append({"mrid": str(mrid) if mrid else None, "name": human, "cim_class": cls,
                             "kind": "der_contribution", "phase": PHASE[n], "current_a": round(amps, 1),
                             "fault_current_pu": float(fpu), "kva": d["kva"], "basis": "inverter"})
    all_der = [f"{d['cls']}.{d['name']}" for d in ders]
    with services.store.sweep(s):
        engine.set_enabled(s.dss, all_der, False)
        without = _fault_currents(s, bus, args.fault_type, args.impedance_ohm, nodes)
    synchronous = {n: 0.0 for n in fault_phases}
    if synchronous_names:
        with services.store.sweep(s):
            engine.set_enabled(s.dss, [f for f in all_der if f not in synchronous_names], False)
            with_sync = _fault_currents(s, bus, args.fault_type, args.impedance_ohm, nodes)
        for n in fault_phases:
            synchronous[n] = max(0.0, with_sync.get(n, 0.0) - without.get(n, 0.0))
            if synchronous[n]:
                rows.append({"mrid": None, "name": "synchronous DER (all)", "cim_class": "SynchronousMachine",
                             "kind": "der_contribution", "phase": PHASE[n], "current_a": round(synchronous[n], 1),
                             "basis": "synchronous"})
    bus_mrid, bus_name = s.names[bus]
    per_phase = {}
    for n in sorted(fault_phases):
        agg = inverter[n] + synchronous[n]
        w = without.get(n, 0.0)
        per_phase[PHASE[n]] = {"der_a": round(agg, 1), "without_der_a": round(w, 1), "with_der_a": round(w + agg, 1)}
        rows.append({"mrid": str(bus_mrid), "name": bus_name, "cim_class": "ConnectivityNode",
                     "kind": "fault_current_without_der", "phase": PHASE[n], "current_a": round(w, 1)})
        rows.append({"mrid": str(bus_mrid), "name": bus_name, "cim_class": "ConnectivityNode",
                     "kind": "fault_current_with_der", "phase": PHASE[n], "current_a": round(w + agg, 1)})
    worst = max(per_phase.values(), key=lambda p: p["with_der_a"], default=None)
    summary = {
        "der_count": len(ders), "per_phase": per_phase,
        "aggregate_der_a": max((p["der_a"] for p in per_phase.values()), default=0.0),
        "max_fault_current_without_der_a": max((p["without_der_a"] for p in per_phase.values()), default=None),
        "max_fault_current_with_der_a": worst["with_der_a"] if worst else None,
        "defaulted": defaulted, "basis": DER_BASIS,
    }
    return rows, summary, defaulted


def execute(services: Services, s: Session, args: FaultStudyInput) -> Output:
    bus = resolve_bus(s.names, args.bus)
    nodes = [n for n in engine.bus_info(s.dss, bus)["nodes"] if n in PHASE]
    if not nodes:
        raise ToolError("invalid_input", f"bus {args.bus} has no phase nodes")
    if args.fault_type == "ll" and len(nodes) < 2:
        raise ToolError("invalid_input", f"bus {args.bus} has one phase; a line-to-line fault needs two")
    chain = protective_chain(services, s, bus)
    bus_mrid, bus_name = s.names[bus]
    rows = []
    with services.store.sweep(s):
        engine.run(s.dss, ["Set mode=faultstudy"])
        s.dss.ActiveCircuit.Solution.Solve()
        for n, amps in sorted(engine.bus_isc(s.dss, bus).items()):
            if n in PHASE:
                rows.append({"mrid": str(bus_mrid), "name": bus_name, "cim_class": "ConnectivityNode",
                             "kind": "bolted_isc", "phase": PHASE[n], "current_a": round(amps, 1)})
        engine.run(s.dss, emit.fault(bus, args.fault_type, args.impedance_ohm, nodes))
        res = engine.solve(s.dss, 100, "off", "direct")
        if not res.converged:
            raise ToolError("not_converged", "fault solution did not converge", iterations=res.iterations)
        fault_nodes = engine.element_nodes(s.dss, f"Fault.{emit.FAULT_NAME}")
        for n, amps in zip(fault_nodes, engine.element_currents(s.dss, f"Fault.{emit.FAULT_NAME}"), strict=False):
            if n in PHASE:
                rows.append({"mrid": str(bus_mrid), "name": bus_name, "cim_class": "ConnectivityNode",
                             "kind": "fault_current", "phase": PHASE[n], "current_a": round(amps, 1)})
        for dss, mrid, name, cls in chain:
            for n, amps in zip(engine.element_nodes(s.dss, f"Line.{dss}"),
                               engine.element_currents(s.dss, f"Line.{dss}"), strict=False):
                if n in PHASE:
                    rows.append({"mrid": str(mrid), "name": name, "cim_class": cls, "kind": "through_current",
                                 "phase": PHASE[n], "current_a": round(amps, 1)})
    fault_a = [r["current_a"] for r in rows if r["kind"] == "fault_current"]
    data = TableData(
        columns=columns(("name", "Location"), ("kind", "Quantity"), ("phase", "Phase"), ("current_a", "Current", "A")),
        rows=rows,
        summary={"bus": bus_name, "bus_mrid": str(bus_mrid), "fault_type": args.fault_type,
                 "impedance_ohm": args.impedance_ohm, "max_fault_current_a": max(fault_a, default=None),
                 "protective_devices": [name for _, _, name, _ in chain]})
    warnings = [] if chain else ["no protective device found between the bus and the feeder head"]
    if args.include_der_contribution:
        der_rows, der_summary, defaulted = der_contribution(services, s, bus, args, nodes)
        data.rows.extend(der_rows)
        data.summary["der_contribution"] = der_summary
        warnings += [f"DER fault contribution defaulted: {d}" for d in defaulted]
    if s.model.modified:
        warnings.append("computed on the modified in-memory circuit (set_control)")
    return Output(dump(data), warnings, record=True)


def register(mcp, services: Services) -> None:
    @mcp.tool(name="fault_study", structured_output=True, annotations=READ_ONLY)
    async def fault_study_tool(ctx: Context, bus: str, fault_type: FaultType = "3ph", impedance_ohm: float = 0.0,
                               include_der_contribution: bool = False, request_id: str | None = None) -> Envelope:
        """Fault currents at a bus (mRID or name) of the loaded feeder: the bolted short-circuit current per phase
        (A), the current into a 3ph, slg or ll fault through impedance_ohm (ohm), and the current (A) through each
        protective device (fuse, recloser, breaker) between the bus and the feeder head. The circuit is restored
        afterwards. Returns a table (data.viz = "table").

        include_der_contribution adds, for the same fault, each DER's contribution (kind der_contribution: inverter
        DER as a current-limited source at fault_current_pu times rated current, synchronous DER solved with its
        subtransient reactance), and the fault current without and with DER per faulted phase (kinds
        fault_current_without_der, fault_current_with_der), summarised in summary.der_contribution. Values the
        model does not carry are defaulted and listed in summary.der_contribution.defaulted and the warnings."""
        raw = {"bus": bus, "fault_type": fault_type, "impedance_ohm": impedance_ohm, "request_id": request_id}
        if include_der_contribution:
            raw["include_der_contribution"] = True
        return await invoke(services, ctx, "fault_study", FaultStudyInput, raw, lambda s, a: execute(services, s, a))
