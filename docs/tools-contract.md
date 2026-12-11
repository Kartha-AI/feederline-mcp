# Tools contract

What a client can rely on from feederline-mcp's tools. Each tool's MCP description (its docstring) states its inputs,
outputs and units; this page states what is common to all of them, what changed in each release, and the plug-in API
for packages that add tools.

## Envelope

Every tool returns one JSON object:

| Field | Meaning |
| --- | --- |
| `success` | `true` when `data` holds a result |
| `data` | The result; `null` on failure. Most results name their shape in `data.viz` (`map`, `tree`, `path`, `timeseries`, `table`, `profile`) |
| `model` | Engine tools: the session's loaded feeder (`root_mrid`, `root_name`, `case_kind`, `buses`, `loads`, `modified`, ...); SQL tools: `null` |
| `warnings` | Strings; a result with warnings is still a result |
| `errors` | On failure: `[{code, message, ...}]`, codes such as `invalid_input`, `not_found`, `no_model`, `busy`, `capacity`, `not_converged`, `internal` |
| `meta` | `session_id`, `study_id` (engine studies recorded in the `studies` schema), `engine`, `duration_ms`, `source`; plug-in tools may add their own keys |

A failure carries no numbers. A repeated `request_id` on the same session returns the first envelope.

## Compatibility

A release never changes an existing tool's inputs, outputs or envelope for existing inputs except to fix a bug the
changelog names. New inputs are optional and default to the old behaviour; new output fields appear only when a new
input asks for them. `tests/golden/test_output_stability.py` calls the 34 tools of 0.4.0 and compares their envelopes with the
ones recorded before a change.

## Additions (unreleased, target 0.5.0)

### `load_feeder`: `der_overlay`

An optional list of DER rows that are not in the CIM model (queued or proposed applications), added to the session
circuit. A client sends rows, never engine text.

| Field | Type | Rule |
| --- | --- | --- |
| `id` | string, optional | `[A-Za-z0-9_.:-]{1,64}`, unique in the list; echoed in the model record |
| `bus` | string | Connectivity node mRID, name or DSS bus name on the feeder being loaded |
| `phases` | string | `A`, `B`, `C`, `AB`, `BC`, `AC`, `ABC`, `s1`, `s2`, `s12`; a subset of the bus's phases |
| `kw` | number | AC output studied (full export), 0 to 100,000 |
| `kva` | number | Inverter rating, at least `kw` |
| `technology` | `pv` \| `storage` \| `pv_storage` | `pv_storage` is studied as one inverter at its combined AC output; `storage` discharges at `kw` (idle when `kw` is 0) |
| `control_mode` | `unity_pf` \| `fixed_pf` \| `volt_var` \| `volt_watt` \| `volt_var_volt_watt` | Smart-inverter curves are IEEE 1547-2018 Category B defaults |
| `pf` | number | `fixed_pf` only, \|pf\| from 0.8 to 1 (negative absorbs reactive power) |
| `fault_current_pu` | number, optional | Fault current as a multiple of rated current, 1.0 to 3.0; default 1.2, flagged in the warnings |

At most 500 rows. A bad row fails the call with `invalid_input` naming the row. The compile report (`data`) gains
`der_overlay`: the resolved rows (`dss_name`, `mrid`, `bus`, `bus_mrid`, inputs, `fault_current_pu_defaulted`). Without
an overlay the report is unchanged. The overlay is part of the session's snapshot, so a restored session keeps it, and
`compare_cases` recompiles its baseline with the same overlay.

### `fault_study`: `include_der_contribution`

`include_der_contribution: true` adds, for the same bus, fault type and impedance:

- rows of kind `der_contribution`, one per DER and faulted phase: inverter-based DER as a current-limited source at
  `fault_current_pu` times rated current (`kva / (sqrt(3) kV)` for three-phase, `kva / kV` otherwise); synchronous
  DER as one row per phase, solved with the machine's subtransient reactance (`xdpp` in the CIM attributes, 0.20 pu
  when absent, flagged);
- rows of kind `fault_current_without_der` and `fault_current_with_der` per faulted phase;
- `summary.der_contribution`: `der_count`, `per_phase {der_a, without_der_a, with_der_a}`, `aggregate_der_a`,
  `max_fault_current_without_der_a`, `max_fault_current_with_der_a`, `defaulted[]`, `basis`.

The fault current with DER adds the inverter contributions arithmetically to the solved fault current without DER,
which is a conservative upper bound. Without the flag the result is unchanged.

### `check_voltages`: `mode="flicker"`

With `mode="flicker"`, `der_bus` and `der_kw` (optional `der_kva`, `der_phases`, `secondary_defaults`), the tool steps
a DER from full output to zero with load held (second solution with controls frozen) and returns `dv_pct_poi`,
`dv_pct_transformer_lv`, `dv_pct_worst_neighbour`, `worst_neighbour`, `transformer`, `v_pu_at_max_export`,
`estimated` and `basis`. The service transformer is the first upstream transformer whose DER-side winding is at or
below 1 kV. Where none is modelled, the secondary part is estimated at unity power factor from `secondary_defaults`
(`transformer_kva` 50, `transformer_pct_z` 2.0, `transformer_x_over_r` 2.0, `service_drop_r_ohm` 0.025,
`service_drop_x_ohm` 0.01, `secondary_kv` 0.24) and `estimated` is true. `mode="steady"` (default) is unchanged.

### `check_protection` (new engine tool)

Inputs: `der [{bus, kva, fault_current_pu = 1.2, phases?}]`, `poi_bus`, `checks?` (`interrupting_duty`, `reach`,
`sympathetic_trip`, `coordination`, `reclosing`, `grounding`), `margins?` (`interrupting_ratio` 0.9, `reach_factor` 1.5,
`sympathetic_ratio` 0.5, `coordination_ratio` 0.75, `reclose_margin_s` 0.5, `marginal_band` 0.1),
`cease_to_energize_s` (2.0). Rows per device on the POI's path to the source and check: `device`, `device_mrid`,
`equipment_mrid`, `device_type`, `check`, `value`, `limit`, `margin`, `unit`, `verdict` (`ok` | `marginal` | `fail`),
`curve_source` (`utility` | `default`), `reason`. A check that cannot be evaluated is `marginal` with the reason; a
default curve never yields `ok`. `summary.method_status` is `pending_protection_engineer_review` until a utility
protection engineer has reviewed the method.

Protection data: tables `protection_device` (on any conducting equipment; device type, interrupting rating, pickup,
ground pickup, curves, reclose open intervals, CT/PT ratios, directional, settings source, region with row-level
security) and `tcc_curve` (points in amps or multiples of pickup, or IEEE / IEC inverse-time parameters), migration
`protection`. `feederline-mcp-admin load protection --region R [--devices CSV --curves JSON --source utility]`; the
bundled data for IEEE 34 and 123 is synthetic.

## Tool plug-ins

A package adds tools through the entry-point group `feederline_mcp.tools`:

```toml
[project.entry-points."feederline_mcp.tools"]
mytools = "my_package.tools:register"   # register(ctx: PluginContext) -> None
```

`create_app()` calls every installed plug-in's `register` after the core tools (`FEEDERLINE_MCP_TOOL_PLUGINS`: unset or
`*` for all, `none`, or a comma-separated list of entry-point names). `/healthz` lists the plug-ins loaded and their
tool counts. `PluginContext` (`feederline_mcp/tools/plugins.py`) gives a plug-in:

| Member | Use |
| --- | --- |
| `tool(name=None, **kw)` | Decorator like FastMCP's `mcp.tool`; refuses a name already registered |
| `invoke(ctx, tool, InputModel, raw, body, needs_model=True, needs_session=True)` | Runs `body` with the core's validation, envelope, session lock, request_id cache, study record and log line. SQL tools pass `needs_session=False` and get a `Call` (`ds`, `sink`, `principal`) |
| `sweep(session)` | Context manager: snapshot the session circuit, restore it afterwards, always |
| `call_core(session, tool, raw)` | Run a core engine tool's body (`fault_study`, `run_power_flow`, `check_voltages`, `analyze_capacity`, ...) in-process on the same session; returns its `Output` |
| `sql_call(session)` | The SQL family's `Call` for the session's principal |
| `temporary_der(session, rows)` | Context manager: add `der_overlay`-style rows to the session circuit inside a sweep (recorded so `fault_study` sees their fault current), yield their records, restore everything afterwards |
| `Output(..., meta={...})` | Extra envelope `meta` keys (for example `meta.isa`); the core's own keys always win |
| `Output`, `ToolError`, `Envelope`, `READ_ONLY`, `shapes`, `engine`, `resolve_bus` | The core's result type, errors, envelope model, annotation, result shapes, engine helpers and bus lookup |

A plug-in tool must return the core envelope (use `invoke`), set `readOnlyHint` unless it changes the session's
circuit, and leave the circuit as it found it. Plug-in tools sit outside the 34-tool stability test; their package
owns their contract.
