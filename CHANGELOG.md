# Changelog

## 0.5.0 (prepared 2026-12-10; tag pending approval)

- Tool plug-ins: packages add MCP tools through the entry-point group `feederline_mcp.tools` without subclassing
  `create_app()`. `FEEDERLINE_MCP_TOOL_PLUGINS` selects them; `/healthz` lists those loaded. API in
  [docs/tools-contract.md](docs/tools-contract.md).
- `load_feeder` takes an optional `der_overlay`: validated rows of DER that are not in the CIM model (bus, phases, kW,
  kVA, technology, control mode, fault current ratio), added to the session circuit, listed in the compile report and
  kept when a session is restored. `compare_cases` recompiles its baseline with the same overlay.
- `fault_study` takes an optional `include_der_contribution`: per-DER and aggregate DER fault current at the faulted
  bus, and the fault current without and with DER. Inverter-based DER is a current-limited source; synchronous DER
  uses its subtransient reactance (`xdpp` in the CIM attributes, which the compiler now passes to the engine).
- Plug-ins can add envelope `meta` keys (`Output.meta`) and add DER to a session circuit temporarily
  (`PluginContext.temporary_der`). Nested sweeps (a plug-in sweep around a core tool's) snapshot to separate
  directories.
- Saved session circuits keep the engine's control-iteration limit, so a restored circuit solves the same way.
- `check_voltages` takes `mode="flicker"`: rapid voltage change at the DER service, the service transformer's
  low-voltage terminals and the worst neighbour on it, with a secondary estimate (`estimated: true`) where none is
  modelled.
- New engine tool `check_protection` (35 tools): interrupting duty, reach, sympathetic tripping, coordination,
  reclosing and grounding with DER, per protective device on the POI's path. New migration `protection`
  (`protection_device`, `tcc_curve`) and `feederline-mcp-admin load protection`; synthetic settings for IEEE 34
  and 123. The method is pending review by a utility protection engineer.
- Outputs of the existing tools are unchanged for existing inputs (`tests/golden/test_output_stability.py`).

## 0.4.0 (2026-11-29)

- `losses_by_segment` reports the right lengths and losses per km. Lengths were 1,000 times too small and losses per km
  1,000 times too high: the engine dropped the line units. Losses in kW and all other results were right and have not
  changed. A circuit loaded by an earlier version keeps the wrong lengths, even after an upgrade: **call `load_feeder`
  again.**
- `create_visualization` with `plot=voltage_profile` and `as=data` adds, per point:
  - `nominal_kv`: the bus's nominal line-to-line voltage (kV), as on its equipment.
  - `circuit_mrid`, when the feeder has two or more circuits: the circuit of the equipment that feeds the bus; null for
    substation equipment. `summary.circuits` lists them.
- Fixed slow `feeder_geometry` and `trace_downstream`, and their resources, on large feeders. Since 0.3.0, after several
  calls on small feeders, each call on a 15,000-item feeder could take 5 s longer: Postgres reused a query plan made for
  short lists.

## 0.3.0 (2026-11-29)

- `feeder_geometry`, `trace_downstream` and their `geojson` and `tree` resources add, per item:
  - `nominal_kv` (kV).
  - `equipment_kind`, on transformers: `regulator`, `service_transformer` (steps down to 1 kV or less) or
    `power_transformer`. A substation transformer with a load tap changer is a `power_transformer`.
  - `circuit_mrid`, when the result covers two or more circuits (CIM Line containers); null for substation
    equipment. `summary.circuits` lists them.
- The SMART-DS loader:
  - Makes each circuit a Line container, from the dataset's per-circuit folders. Substation equipment goes in
    VoltageLevel containers.
  - Loads lines with a `fuse_*` line code as `Fuse`, with the same mRIDs and impedances. They now count as switching
    and protective devices, for example in `isolate` and `trace_upstream`.
  - **Reload SMART-DS substations to get both.** There is no migration.
- A reload that changes equipment between a line and a switch removes its old subtype row, and the compiler ignores
  any that an older loader left. **After this version has loaded fuses, do not run a 0.2.0 loader and then a 0.2.0
  server on the same database:** the server tries to add each fuse twice, the engine rejects it, and the feeder cannot
  be loaded. A 0.2.0 server works with the model as this version loads it.
- A fuse without a position measurement is not telemetered, and no longer counts as a stale switch.

## 0.2.0 (2026-11-28)

- Every tool has MCP annotations. All are read-only except `load_feeder` and `set_control`, which change only the
  session's in-memory circuit and are marked non-destructive.
- Each MCP session is bound to the principal that opened it. Requests from any other principal get 404, including
  before the first engine tool call.
- `grid://feeder/{mrid}/tree` returns the whole tree; it was cut to the tool size budget.
- A truncated `line_loading` map, or `create_visualization` loading map (`as: "data"`), links to the full map with
  loading values: `grid://loading/{map_id}`.
- Adapters:
  - A factory can return a `SnapshotMirror` as an optional fourth part. `config.build()` now always returns four parts.
  - `LocalDataSource` accepts an existing connection pool (`pool=`).
  - A data source or mirror can add details to `/healthz` with `health()`.
  - `Auth` can read the JSON-RPC `params._meta` from `request.state.mcp_meta`. POST bodies are now read before
    authentication; one over the MCP size limit (4 MiB) gets 413.
- The IEEE feeders ship in the wheel and moved from `tests/fixtures/feeders` to `loaders/data/ieee`.
  `FEEDERLINE_FEEDER_DIR` overrides the location. Loading them no longer rewrites the solution fixtures;
  `make fixtures` does.
- On a new database, the first migration (`network_model`) creates `postgis`, `pgrouting` and `uuid-ossp`, and fails
  if PostGIS is older than 3.4. The sqitch plan is unchanged, so existing databases upgrade normally.

## 0.1.2 (2026-11-24)

- README: about Kartha Energy.

## 0.1.1 (2026-11-23)

- Server image includes the `kafka` extra, so the optional `kafka-writer` service starts.
- CLI accepts Docker Compose v2 and later (v5 was rejected).
- README: architecture and tools diagrams, Claude Desktop screenshots.

## 0.1.0 (2026-11-23)

First public release.

- CIM operational data store (Postgres + PostGIS + pgRouting) and 34 MCP tools (engine and SQL families).
- npm CLI `@kartha-energy/feederline-mcp`: `up`, `down`, `reset`, `status`, `logs`, `load`, `config`, `connect`,
  `inspect`, `doctor`.
- `feederline-mcp-admin` in the server image: `migrate`, `load`, `simulate`, `refresh-rollups`, `status`.
- Adapters discovered through the `feederline_mcp.adapters` entry-point group (`FEEDERLINE_MCP_ADAPTER`).
