# Changelog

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
