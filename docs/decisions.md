# Decisions

Choices made while building the changes the Interconnection StudyAgent (ISA) needs from the core. Generic: nothing
here is utility-specific.

## 0.5.0 (unreleased)

### C1. Plug-in API is a context object, not subclassing

`feederline_mcp.tools` entry points receive a `PluginContext` (server, services, the core's `invoke`, `sweep`,
`call_core`, envelope and annotation helpers). Plug-in tools therefore get the same validation, session lock,
request_id cache, study record and log line as core tools, and `tools/` keeps depending only on the adapter seam
(import-linter unchanged). A plug-in that reuses a tool name fails at start-up instead of being dropped silently, as
FastMCP would do.

### C2. Output stability is proven by a recorded fixture

`tests/golden/test_output_stability.py` calls all 34 tools through an in-memory MCP client and compares envelopes with
a fixture recorded on v0.4.0, normalising IDs, timings and timestamps. Tools whose results follow the wall clock are
compared by keys; two whose results depend on which telemetry days the database holds are only called.

### C3. DER overlay rows are compiled, never text

`der_overlay` rows are pydantic-validated, resolved against the feeder being compiled (bus exists, phases a subset of
the bus's), emitted by the compiler with the element classes it uses for CIM DER, and recorded in the model report
(omitted when empty, so existing reports are unchanged). Smart-inverter rows use IEEE 1547-2018 Category B default
curves and raise the engine's control-iteration limit to 100; `save_circuit` now writes that limit beside the
snapshot (`Options.dss`) because `Save Circuit` drops it.

### C4. DER fault contribution: analytic for inverters, solved for machines

Inverter-based DER is a current-limited source at `fault_current_pu` x rated current; contributions are added
arithmetically to the solved fault current without DER (a conservative upper bound that an engineer can check by
hand). Synchronous DER is solved by the engine with its subtransient reactance. The engine's own fault model of a
PVSystem is not used for the contribution because it is not a current-limited source.

### C5. Flicker: step with controls frozen; estimated secondary at unity power factor

`check_voltages mode="flicker"` solves with the DER at full output (controls settle), then with its output at zero and
`controlmode=off`, so regulators and capacitors have not moved, as in a rapid change. The service transformer is the
first upstream transformer whose DER-side winding is at or below 1 kV (regulators are skipped). With no secondary
modelled, the result adds the transformer's resistive drop (kW / kVA x %R, %R = %Z / sqrt(1 + (X/R)^2)) and the service
drop (P R / V^2) from caller-supplied defaults to the primary change, marked `estimated`. Reactive terms are zero at
unity power factor; a caller studying another power factor should model the secondary.

### C6. check_protection: conservative method, pending protection-engineer review

The ISA plan requires a protection engineer to review the method before it is final; that review has **not** happened.
The tool ships with `summary.method_status = "pending_protection_engineer_review"` and a warning on every result.
Choices to review: arithmetic DER current added to device duty and subtracted in full from upstream reach; reach on the
minimum bolted fault current in the device's zone (not a resistive ground fault); sympathetic trip as DER back-feed vs
pickup for non-directional feeder relays; fuse saving at the fault current at the fuse with and without DER; reclosing
against the first open interval with a 0.5 s margin; grounding from the winding connection nearest the POI. Default
curves (`tcc.DEFAULT_CURVES`) are generic shapes; a result on them is never `ok`. The public IEEE 123 model has a stiff
source, so its substation-bus fault level fails any breaker rating; the synthetic ratings are placeholders.
