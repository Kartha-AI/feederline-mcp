# SPDX-License-Identifier: Apache-2.0
"""check_protection: do the protective devices between a DER's point of interconnection and the substation still work
as intended with the DER connected?

METHOD STATUS: pending review by a utility protection engineer (docs/decisions.md C6). It is deliberately
conservative: inverter DER is a current-limited source at fault_current_pu x rated current, and contributions are added
arithmetically (they raise the duty a device must interrupt, and are subtracted in full from what an upstream device
sees for faults beyond the DER). A check that cannot be evaluated returns `marginal` with the reason, never `ok`.

Checks, per device on the POI's path to the source:
  interrupting_duty  maximum bolted fault current just downstream of the device plus all DER, vs its interrupting rating
                     x margin
  reach              minimum bolted fault current in the device's zone less the DER downstream of the device, vs its
                     pickup x reach factor
  sympathetic_trip   (non-directional feeder relays) DER back-feed into an adjacent-feeder fault, vs pickup
  coordination       recloser fast curve vs a downstream fuse's minimum melt (fuse saving), and fuse vs fuse, at the
                     fault current with DER
  reclosing          the inverter's cease-to-energise time vs the first open interval of every upstream recloser
  grounding          the winding connection between the POI and the source (ground-fault overvoltage on delta)
"""

from __future__ import annotations

import math
from typing import Any, Literal

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field

from ... import engine
from ...sessions import Session
from ...shapes import TableData, columns, dump
from ...studies import Envelope, ToolError, resolve_bus
from .._runner import Output, Services, invoke
from ..annotations import READ_ONLY
from ..sql import queries as sql_queries
from . import tcc

Check = Literal["interrupting_duty", "reach", "sympathetic_trip", "coordination", "reclosing", "grounding"]
ALL_CHECKS: list[Check] = ["interrupting_duty", "reach", "sympathetic_trip", "coordination", "reclosing", "grounding"]
PROTECTIVE_CLASSES = {"Breaker": "breaker_relay", "Recloser": "recloser", "Fuse": "fuse"}
DEFAULT_CURVE = {"breaker_relay": ("DEFAULT-RELAY-VI", None, None), "recloser": ("DEFAULT-RECL-SLOW",
                 "DEFAULT-RECL-FAST", None), "fuse": ("DEFAULT-FUSE-TC", None, "DEFAULT-FUSE-MM"),
                 "sectionalizer": (None, None, None)}
METHOD_STATUS = "pending_protection_engineer_review"


class DerRow(BaseModel):
    bus: str = Field(min_length=1, max_length=200)
    kva: float = Field(gt=0, le=100_000)
    fault_current_pu: float = Field(default=1.2, ge=1.0, le=3.0)
    phases: str | None = Field(default=None, pattern=r"^(A|B|C|AB|BC|AC|ABC|s1|s2|s12)$")


class Margins(BaseModel):
    interrupting_ratio: float = Field(default=0.9, gt=0, le=1)   # duty must stay at or below rating x this
    reach_factor: float = Field(default=1.5, ge=1, le=5)          # min zone fault current >= pickup x this
    sympathetic_ratio: float = Field(default=0.5, gt=0, le=1)     # back-feed above pickup x this is marginal
    coordination_ratio: float = Field(default=0.75, gt=0, le=1)   # downstream time <= upstream time x this
    reclose_margin_s: float = Field(default=0.5, ge=0, le=10)     # cease-to-energise must beat the open interval by this
    marginal_band: float = Field(default=0.1, ge=0, le=0.5)       # within this fraction of a limit: marginal


class CheckProtectionInput(BaseModel):
    der: list[DerRow] = Field(min_length=1, max_length=200)
    poi_bus: str = Field(min_length=1, max_length=200)
    checks: list[Check] | None = None
    margins: Margins = Field(default_factory=Margins)
    cease_to_energize_s: float = Field(default=2.0, gt=0, le=60)
    request_id: str | None = Field(default=None, max_length=128)


def _der_amps(s: Session, d: DerRow, bus: str) -> tuple[float, list[int]]:
    info = engine.bus_info(s.dss, bus)
    nodes = [n for n in info["nodes"] if n in (1, 2, 3)]
    if d.phases:
        want = {"A": 1, "B": 2, "C": 3}
        nodes = [want[p] for p in d.phases if p in want] or nodes
    kv_ll = info["kv_base_ll"]
    if len(nodes) >= 3:
        rated = d.kva / (math.sqrt(3) * kv_ll)
    elif len(nodes) == 2:
        rated = d.kva / kv_ll
    else:
        rated = d.kva / (kv_ll / math.sqrt(3))
    return d.fault_current_pu * rated, nodes


def _path(s: Session, bus: str, parents: dict[str, tuple[str, str]]) -> list[tuple[str, str, str]]:
    """(element, downstream bus, upstream bus) from the POI to the source."""
    out, b = [], bus
    while b in parents:
        el, up = parents[b]
        out.append((el, b, up))
        b = up
    return out


def _ancestors(bus: str, parents: dict[str, tuple[str, str]]) -> set[str]:
    out, b = {bus}, bus
    while b in parents:
        b = parents[b][1]
        out.add(b)
    return out


def _verdict(value: float | None, limit: float | None, band: float, higher_is_better: bool = False
             ) -> tuple[str, float | None]:
    if value is None or limit is None or limit == 0:
        return "marginal", None
    margin = (value - limit) / limit if higher_is_better else (limit - value) / limit
    if margin < 0:
        return "fail", margin
    return ("marginal" if margin < band else "ok"), margin


def execute(services: Services, s: Session, args: CheckProtectionInput) -> Output:
    m = args.margins
    checks = args.checks or ALL_CHECKS
    poi = resolve_bus(s.names, args.poi_bus)
    parents = engine.radial_parents(s.dss)
    if poi not in parents:
        raise ToolError("invalid_input", f"bus {args.poi_bus} has no path to the source in the loaded circuit")
    der = []
    for d in args.der:
        b = resolve_bus(s.names, d.bus)
        amps, nodes = _der_amps(s, d, b)
        der.append({"bus": b, "amps": amps, "nodes": nodes, "kva": d.kva, "fault_current_pu": d.fault_current_pu,
                    "ancestors": _ancestors(b, parents)})
    der_total = sum(x["amps"] for x in der)
    path = _path(s, poi, parents)

    # Devices: settings on path elements; CIM protective equipment without settings gets default curves.
    elem_mrid = {el: s.names[el.split(".", 1)[1]][0] for el, _, _ in path
                 if el.startswith("Line.") and el.split(".", 1)[1] in s.names}
    rows = services.ds.query(sql_queries.PROTECTION_DEVICES, {"mrids": list(elem_mrid.values())},
                             s.principal.region_codes) if elem_mrid else []
    by_eq: dict[Any, list[dict[str, Any]]] = {}
    for r in rows:
        by_eq.setdefault(r["equipment_mrid"], []).append(r)
    classes = {r["mrid"]: r["cim_class"] for r in services.ds.query(
        sql_queries.EQUIPMENT_CLASSES, {"mrids": list(elem_mrid.values())}, s.principal.region_codes)} \
        if elem_mrid else {}
    devices = []
    for el, down, up in path:
        mrid = elem_mrid.get(el)
        if mrid is None:
            continue
        found = by_eq.get(mrid, [])
        if not found and classes.get(mrid) in PROTECTIVE_CLASSES:
            dt = PROTECTIVE_CLASSES[classes[mrid]]
            c, f, mm = DEFAULT_CURVE[dt]
            found = [{"device_mrid": None, "equipment_mrid": mrid, "name": s.names[el.split(".", 1)[1]][1],
                      "device_type": dt, "interrupt_rating_a": None, "pickup_a": None, "curve_id": c,
                      "fast_curve_id": f, "min_melt_curve_id": mm, "reclose_intervals_s": None, "directional": False,
                      "settings_source": "default"}]
        for d in found:
            devices.append({**d, "element": el, "down": down, "up": up})
    curve_ids = sorted({d[k] for d in devices for k in ("curve_id", "fast_curve_id", "min_melt_curve_id") if d.get(k)})
    curves = {r["curve_id"]: r for r in services.ds.query(sql_queries.TCC_CURVES, {"ids": curve_ids},
                                                          s.principal.region_codes)} if curve_ids else {}
    for cid in curve_ids:
        if cid not in curves and cid in tcc.DEFAULT_CURVES:
            curves[cid] = {**tcc.DEFAULT_CURVES[cid], "curve_id": cid, "source": "default"}

    # Bolted fault currents at every bus (one fault-study solve, circuit restored).
    with services.store.sweep(s):
        engine.run(s.dss, ["Set mode=faultstudy"])
        s.dss.ActiveCircuit.Solution.Solve()
        children: dict[str, list[str]] = {}
        for b, (_, p) in parents.items():
            children.setdefault(p, []).append(b)
        isc: dict[str, tuple[float, float]] = {}
        for b in parents:
            vals = [a for n, a in engine.bus_isc(s.dss, b).items() if n in (1, 2, 3)]
            if vals:
                isc[b] = (max(vals), min(vals))
    dev_elements = {d["element"] for d in devices}

    def zone(start: str) -> list[str]:
        out, stack = [], [start]
        while stack:
            b = stack.pop()
            out.append(b)
            for c in children.get(b, []):
                if parents[c][0] not in dev_elements:
                    stack.append(c)
        return out

    def src(d: dict[str, Any], curve_key: str = "curve_id") -> str:
        if d["settings_source"] == "default":
            return "default"
        cid = d.get(curve_key)
        return "default" if cid and curves.get(cid, {}).get("source") == "default" else "utility"

    out_rows: list[dict[str, Any]] = []

    def row(d: dict[str, Any] | None, check: str, value: float | None, limit: float | None, unit: str,
            higher_is_better: bool = False, reason: str | None = None, curve_source: str | None = None,
            verdict: str | None = None) -> None:
        v, margin = _verdict(value, limit, m.marginal_band, higher_is_better)
        if verdict is not None:
            v = verdict
        if curve_source == "default" and v == "ok":
            v, reason = "marginal", (reason + "; " if reason else "") + "default curve used"
        if v == "marginal" and reason is None and (value is None or limit is None):
            reason = "could not be evaluated: setting missing"
        out_rows.append({"device": d["name"] if d else "POI", "device_mrid": str(d["device_mrid"])
                         if d and d.get("device_mrid") else None,
                         "equipment_mrid": str(d["equipment_mrid"]) if d else None,
                         "device_type": d["device_type"] if d else None, "check": check,
                         "value": round(value, 4) if value is not None else None,
                         "limit": round(limit, 4) if limit is not None else None,
                         "margin": round(margin, 4) if margin is not None else None, "unit": unit, "verdict": v,
                         "curve_source": curve_source or (src(d) if d else None), "reason": reason})

    for d in devices:
        down = d["down"]
        der_down = sum(x["amps"] for x in der if down in x["ancestors"])
        pickup = float(d["pickup_a"]) if d.get("pickup_a") is not None else None
        if "interrupting_duty" in checks:
            duty = isc[down][0] + der_total if down in isc else None
            rating = float(d["interrupt_rating_a"]) if d.get("interrupt_rating_a") is not None else None
            row(d, "interrupting_duty", duty, rating * m.interrupting_ratio if rating else None, "A",
                reason=None if rating else "no interrupting rating", curve_source="utility"
                if d["settings_source"] != "default" else "default")
        if "reach" in checks:
            z = [b for b in zone(down) if b in isc]
            i_min = min(isc[b][1] for b in z) - der_down if z else None
            row(d, "reach", i_min, pickup * m.reach_factor if pickup else None, "A", higher_is_better=True,
                reason=None if pickup else "no pickup setting")
        if "sympathetic_trip" in checks and d["device_type"] == "breaker_relay":
            if d.get("directional"):
                row(d, "sympathetic_trip", 0.0, pickup, "A", reason="directional relay", verdict="ok")
            else:
                feeder_der = sum(x["amps"] for x in der if down in x["ancestors"])
                v, margin = _verdict(feeder_der, pickup, 0.0)
                verdict = "fail" if v == "fail" else ("marginal" if pickup and feeder_der >= pickup * m.sympathetic_ratio
                                                       else ("ok" if pickup else "marginal"))
                row(d, "sympathetic_trip", feeder_der, pickup, "A", verdict=verdict,
                    reason=None if pickup else "no pickup setting")
        if "reclosing" in checks and d["device_type"] in ("recloser", "breaker_relay") and \
                any(down in x["ancestors"] for x in der):
            intervals = d.get("reclose_intervals_s") or []
            if not intervals:
                row(d, "reclosing", args.cease_to_energize_s, None, "s", reason="no reclose sequence in the settings")
            else:
                first = float(intervals[0])
                row(d, "reclosing", args.cease_to_energize_s + m.reclose_margin_s, first, "s",
                    reason=f"cease-to-energise {args.cease_to_energize_s} s + margin vs first open interval {first} s")

    if "coordination" in checks:
        for i, d_dn in enumerate(devices):
            for d_up in devices[i + 1:]:
                pair = f"{d_up['name']} -> {d_dn['name']}"
                i_f = isc.get(d_dn["down"], (None, None))[0]
                if i_f is None:
                    continue
                if d_up["device_type"] == "recloser" and d_dn["device_type"] == "fuse":
                    fast, melt = curves.get(d_up.get("fast_curve_id") or ""), curves.get(d_dn.get("min_melt_curve_id") or "")
                    i_fuse = i_f + der_total
                    t_fast = tcc.operate_time(fast, i_f, d_up.get("pickup_a") and float(d_up["pickup_a"])) if fast else None
                    t_melt = tcc.operate_time(melt, i_fuse, d_dn.get("pickup_a") and float(d_dn["pickup_a"])) if melt \
                        else None
                    cs = "default" if "default" in (src(d_up, "fast_curve_id"), src(d_dn, "min_melt_curve_id")) \
                        else "utility"
                    row(d_up, "coordination", t_fast, t_melt * m.coordination_ratio if t_melt else None, "s",
                        reason=f"fuse saving {pair}: recloser fast at {i_f:.0f} A vs fuse minimum melt at "
                               f"{i_fuse:.0f} A", curve_source=cs)
                elif d_up["device_type"] == "fuse" and d_dn["device_type"] == "fuse":
                    tc, mm = curves.get(d_dn.get("curve_id") or ""), curves.get(d_up.get("min_melt_curve_id") or "")
                    i_x = i_f + der_total
                    t_dn = tcc.operate_time(tc, i_x, d_dn.get("pickup_a") and float(d_dn["pickup_a"])) if tc else None
                    t_up = tcc.operate_time(mm, i_x, d_up.get("pickup_a") and float(d_up["pickup_a"])) if mm else None
                    cs = "default" if "default" in (src(d_dn), src(d_up, "min_melt_curve_id")) else "utility"
                    row(d_dn, "coordination", t_dn, t_up * m.coordination_ratio if t_up else None, "s",
                        reason=f"fuse-fuse {pair} at {i_x:.0f} A", curve_source=cs)

    if "grounding" in checks:
        tx = {t["dss_name"]: t for t in engine.transformers(s.dss)}
        conn, where = None, "source"
        for el, down, _ in path:
            if el.startswith("Transformer."):
                t = tx[el.split(".", 1)[1]]
                i = t["buses"].index(down) if down in t["buses"] else len(t["buses"]) - 1
                conn, where = t["conns"][i], s.names.get(t["dss_name"], (None, t["dss_name"]))[1]
                break
        if conn == "delta":
            row(None, "grounding", 1.0, 0.0, "flag", verdict="fail",
                reason=f"POI fed through the delta winding of {where}: ground-fault overvoltage risk")
        elif conn == "wye":
            row(None, "grounding", 0.0, 0.0, "flag", verdict="ok", curve_source="utility",
                reason=f"POI fed through the wye winding of {where}")
        else:
            row(None, "grounding", 0.0, 0.0, "flag", verdict="ok", curve_source="utility",
                reason="POI fed from the source without a transformer (grounded-wye source)")

    order = {"fail": 0, "marginal": 1, "ok": 2}
    counts: dict[str, int] = {}
    for r in out_rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    worst = min((r["verdict"] for r in out_rows), key=lambda v: order[v], default="ok")
    data = TableData(
        columns=columns(("device", "Device"), ("check", "Check"), ("value", "Value"), ("limit", "Limit"),
                        ("margin", "Margin"), ("unit", "Unit"), ("verdict", "Verdict"), ("curve_source", "Curves")),
        rows=out_rows,
        summary={"poi_bus": s.names[poi][1], "worst_verdict": worst, "verdicts": counts, "checks": checks,
                 "devices": [d["name"] for d in devices], "der_count": len(der),
                 "der_fault_current_a": round(der_total, 1), "margins": m.model_dump(),
                 "cease_to_energize_s": args.cease_to_energize_s,
                 "default_curves_used": any(r["curve_source"] == "default" for r in out_rows),
                 "method_status": METHOD_STATUS})
    warnings = [f"check_protection method is {METHOD_STATUS.replace('_', ' ')}"]
    if not devices:
        warnings.append("no protective device found on the path from the POI to the source")
    if data.summary["default_curves_used"]:
        warnings.append("default curves used where settings are missing: protection review required")
    return Output(dump(data), warnings, record=True)


def register(mcp, services: Services) -> None:
    @mcp.tool(name="check_protection", structured_output=True, annotations=READ_ONLY)
    async def check_protection_tool(ctx: Context, der: list[DerRow], poi_bus: str, checks: list[Check] | None = None,
                                    margins: Margins | None = None, cease_to_energize_s: float = 2.0,
                                    request_id: str | None = None) -> Envelope:
        """Protection checks with DER connected, per protective device on the path from poi_bus to the source:
        interrupting_duty, reach (desensitisation by DER infeed), sympathetic_trip (non-directional feeder relay),
        coordination (recloser fast curve vs fuse minimum melt; fuse vs fuse), reclosing (inverter cease-to-energise
        vs first open interval) and grounding (winding connection feeding the POI). der lists each DER's bus, kva and
        fault_current_pu (current-limited inverter model, contributions added conservatively). Rows: device, check,
        value, limit, margin, unit, verdict (ok | marginal | fail), curve_source (utility | default). A check that
        cannot be evaluated is marginal with the reason, never ok; default curves never yield ok. Method pending
        protection-engineer review (summary.method_status). The circuit is restored afterwards."""
        raw = {"der": [d.model_dump() if isinstance(d, BaseModel) else d for d in der], "poi_bus": poi_bus,
               "checks": checks, "cease_to_energize_s": cease_to_energize_s, "request_id": request_id}
        if margins is not None:
            raw["margins"] = margins.model_dump() if isinstance(margins, BaseModel) else margins
        return await invoke(services, ctx, "check_protection", CheckProtectionInput, raw,
                            lambda s, a: execute(services, s, a))
