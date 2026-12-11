# SPDX-License-Identifier: Apache-2.0
"""check_voltages: steady-state voltage limits, or (mode="flicker") the rapid voltage change when a DER steps from full
output to zero with load held, at the DER bus, the service transformer's low-voltage terminals and the worst
neighbouring service on the same transformer."""

from __future__ import annotations

import math
from typing import Any, Literal

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field, model_validator

from ... import engine
from ...compiler import emit
from ...compiler.overlay import DerOverlayRow, emit_der
from ...sessions import Session
from ...studies import ToolError, converged, resolve_bus
from .._runner import Output, Services, invoke
from ..annotations import READ_ONLY

PHASE = {1: "A", 2: "B", 3: "C"}
SERVICE_KV = 1.0  # a transformer winding at or below this line-to-line kV is a service transformer's low side
FLICKER_DER = "flicker_der"


class SecondaryDefaults(BaseModel):
    """Assumed secondary where none is modelled (flicker mode): service transformer and service drop."""

    transformer_kva: float = Field(default=50.0, gt=0, le=10_000)
    transformer_pct_z: float = Field(default=2.0, gt=0, le=20)
    transformer_x_over_r: float = Field(default=2.0, gt=0, le=50)
    service_drop_r_ohm: float = Field(default=0.025, ge=0, le=10)
    service_drop_x_ohm: float = Field(default=0.01, ge=0, le=10)
    secondary_kv: float = Field(default=0.24, gt=0, le=1.0)


class CheckVoltagesInput(BaseModel):
    min_pu: float = Field(default=0.95, gt=0, lt=2)
    max_pu: float = Field(default=1.05, gt=0, lt=2)
    limit: int = Field(default=200, ge=1, le=5000)
    mode: Literal["steady", "flicker"] = "steady"
    der_bus: str | None = Field(default=None, min_length=1, max_length=200)
    der_kw: float | None = Field(default=None, gt=0, le=100_000)
    der_kva: float | None = Field(default=None, gt=0, le=100_000)
    der_phases: str | None = Field(default=None, pattern=r"^(A|B|C|AB|BC|AC|ABC|s1|s2|s12)$")
    secondary_defaults: SecondaryDefaults | None = None
    request_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def ordered(self):
        if self.min_pu >= self.max_pu:
            raise ValueError("min_pu must be below max_pu")
        if self.mode == "flicker" and (self.der_bus is None or self.der_kw is None):
            raise ValueError("flicker mode needs der_bus and der_kw")
        if self.der_kva is not None and self.der_kw is not None and self.der_kva < self.der_kw:
            raise ValueError("der_kva must be at least der_kw")
        return self


def ensure_solved(s: Session) -> None:
    if not s.solved:
        res = engine.solve(s.dss)
        s.solved = res.converged
        converged(s.dss, res)


def steady(s: Session, args: CheckVoltagesInput) -> Output:
    ensure_solved(s)
    violations = []
    for n in engine.node_voltages(s.dss):
        if n.kv_base <= 0 or n.node not in PHASE:
            continue
        kind = "under" if n.pu < args.min_pu else "over" if n.pu > args.max_pu else None
        if kind:
            mrid, human = s.names.get(n.bus, (None, n.bus))
            violations.append({"bus": n.bus, "mrid": str(mrid) if mrid else None, "name": human, "phase": PHASE[n.node],
                               "v_pu": round(n.pu, 5), "kind": kind})
    violations.sort(key=lambda v: -max(args.min_pu - v["v_pu"], v["v_pu"] - args.max_pu))
    data = {"violations": violations[: args.limit], "count": len(violations),
            "worst": violations[0] if violations else None, "compliant": not violations}
    return Output(data, [] if len(violations) <= args.limit else [f"{len(violations) - args.limit} violations not listed"])


def _volts(s: Session) -> dict[tuple[str, int], float]:
    return {(n.bus, n.node): n.pu for n in engine.node_voltages(s.dss) if n.kv_base > 0 and n.node in PHASE}


def _dv(v1: dict[tuple[str, int], float], v0: dict[tuple[str, int], float], bus: str) -> float | None:
    vals = [abs(v1[k] - v0[k]) / v0[k] * 100 for k in v1 if k[0] == bus and k in v0 and v0[k] > 0.01]
    return max(vals) if vals else None


def service_transformer(s: Session, bus: str) -> tuple[dict[str, Any], str] | None:
    """The first transformer upstream of the bus whose der-side winding is at or below 1 kV, and that winding's bus."""
    parents = engine.radial_parents(s.dss)
    tx = {t["dss_name"]: t for t in engine.transformers(s.dss)}
    b = bus
    while b in parents:
        el, up = parents[b]
        if el.startswith("Transformer."):
            t = tx[el.split(".", 1)[1]]
            i = t["buses"].index(b) if b in t["buses"] else len(t["buses"]) - 1
            return (t, b) if t["kvs"][i] <= SERVICE_KV else None  # a regulator or power transformer is not one
        b = up
    return None


def downstream(s: Session, root: str) -> set[str]:
    parents = engine.radial_parents(s.dss)
    children: dict[str, list[str]] = {}
    for b, (_, p) in parents.items():
        children.setdefault(p, []).append(b)
    out, stack = set(), [root]
    while stack:
        b = stack.pop()
        out.add(b)
        stack.extend(children.get(b, []))
    return out


def flicker(s: Session, args: CheckVoltagesInput, services: Services) -> Output:
    bus = resolve_bus(s.names, args.der_bus or "")
    info = engine.bus_info(s.dss, bus)
    nodes = [n for n in info["nodes"] if n in PHASE]
    if not nodes:
        raise ToolError("invalid_input", f"bus {args.der_bus} has no phase nodes")
    phases = args.der_phases or "".join(PHASE[n] for n in sorted(nodes))
    if not set(emit.node_list(phases)) <= {str(n) for n in nodes}:
        raise ToolError("invalid_input", f"phases {phases} are not all present at bus {args.der_bus}")
    kw = float(args.der_kw or 0)
    row = DerOverlayRow(bus=bus, phases=phases, kw=kw, kva=float(args.der_kva or kw))
    out = emit.Emitted()
    emit_der(FLICKER_DER, bus, row, info["kv_base_ll"], out)
    with services.store.sweep(s):
        engine.run(s.dss, [*out.commands, "CalcVoltageBases"])
        r1 = engine.solve(s.dss)  # full output; controls settle
        converged(s.dss, r1)
        v1 = _volts(s)
        engine.run(s.dss, [f"Edit PVSystem.{FLICKER_DER} pmpp=0 irradiance=0"])
        r0 = engine.solve(s.dss, control_mode="off")  # output lost: regulators and capacitors have not moved yet
        converged(s.dss, r0)
        v0 = _volts(s)
    dv_bus = _dv(v1, v0, bus) or 0.0
    v_max = max((v for (b, _), v in v1.items() if b == bus), default=None)
    found = service_transformer(s, bus)
    loads = engine.load_buses(s.dss)
    if found:
        t, lv = found
        dv_lv = _dv(v1, v0, lv) or 0.0
        served = [b for b in downstream(s, lv) if b in loads and b != bus]
        worst = max(((b, _dv(v1, v0, b) or 0.0) for b in served), key=lambda x: x[1], default=(lv, dv_lv))
        data = {"dv_pct_poi": dv_bus, "dv_pct_transformer_lv": dv_lv, "dv_pct_worst_neighbour": worst[1],
                "worst_neighbour": s.names.get(worst[0], (None, worst[0]))[1], "v_pu_at_max_export": v_max,
                "transformer": s.names.get(t["dss_name"], (None, t["dss_name"]))[1], "estimated": False,
                "basis": "secondary modelled: DER stepped from full output to zero with load held; second solution "
                         "with controls frozen"}
    else:
        d = args.secondary_defaults or SecondaryDefaults()
        r_pct = d.transformer_pct_z / math.sqrt(1 + d.transformer_x_over_r ** 2)
        dv_tx = kw / d.transformer_kva * r_pct
        dv_drop = kw * 1000 * d.service_drop_r_ohm / (d.secondary_kv * 1000) ** 2 * 100
        dv_lv = dv_bus + dv_tx
        data = {"dv_pct_poi": dv_lv + dv_drop, "dv_pct_transformer_lv": dv_lv, "dv_pct_worst_neighbour": dv_lv,
                "worst_neighbour": None,
                "v_pu_at_max_export": (v_max + (dv_tx + dv_drop) / 100) if v_max is not None else None,
                "transformer": None, "estimated": True,
                "basis": (f"no secondary modelled: primary voltage change at the bus ({dv_bus:.3f}%) plus an assumed "
                          f"{d.transformer_kva:g} kVA service transformer ({d.transformer_pct_z:g}% Z, X/R "
                          f"{d.transformer_x_over_r:g}: {dv_tx:.3f}%) and service drop ({d.service_drop_r_ohm:g} ohm "
                          f"at {d.secondary_kv:g} kV: {dv_drop:.3f}%) at unity power factor")}
    for k in ("dv_pct_poi", "dv_pct_transformer_lv", "dv_pct_worst_neighbour", "v_pu_at_max_export"):
        if data[k] is not None:
            data[k] = round(data[k], 5)
    mrid, human = s.names[bus]
    data = {"mode": "flicker", "der_bus": human, "der_bus_mrid": str(mrid), "der_kw": kw, "phases": phases, **data}
    warnings = ["secondary not modelled: the flicker result is estimated"] if data["estimated"] else []
    return Output(data, warnings, record=True)


def execute(s: Session, args: CheckVoltagesInput, services: Services | None = None) -> Output:
    if args.mode == "steady":
        return steady(s, args)
    if services is None:
        raise ToolError("internal", "flicker mode needs the session store")
    return flicker(s, args, services)


def register(mcp, services: Services) -> None:
    @mcp.tool(annotations=READ_ONLY)
    async def check_voltages(ctx: Context, min_pu: float = 0.95, max_pu: float = 1.05, limit: int = 200,
                             mode: Literal["steady", "flicker"] = "steady", der_bus: str | None = None,
                             der_kw: float | None = None, der_kva: float | None = None, der_phases: str | None = None,
                             secondary_defaults: SecondaryDefaults | None = None,
                             request_id: str | None = None) -> dict:
        """List bus/phase voltages outside [min_pu, max_pu] on the solved feeder (solving first if needed), worst
        first. Voltages are per unit of the bus voltage base.

        mode="flicker" instead steps a DER of der_kw (kva der_kva, phases der_phases) at der_bus from full output to
        zero with load held and controls frozen, and returns the rapid voltage change (%): dv_pct_poi at the DER's
        service, dv_pct_transformer_lv at the service transformer's low-voltage terminals, dv_pct_worst_neighbour at
        the worst other service on that transformer, and v_pu_at_max_export. Where no secondary is modelled, the
        secondary part is estimated from secondary_defaults (transformer kVA, %Z, X/R, service-drop ohms, secondary
        kV), with estimated=true and the basis. The circuit is restored afterwards."""
        raw = {"min_pu": min_pu, "max_pu": max_pu, "limit": limit, "request_id": request_id}
        if mode != "steady":
            raw.update(mode=mode, der_bus=der_bus, der_kw=der_kw, der_kva=der_kva, der_phases=der_phases,
                       secondary_defaults=secondary_defaults.model_dump() if isinstance(secondary_defaults, BaseModel)
                       else secondary_defaults)
        return await invoke(services, ctx, "check_voltages", CheckVoltagesInput, raw,
                            lambda s, a: execute(s, a, services))
