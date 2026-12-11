# Protection settings (synthetic)

**SYNTHETIC - not real utility data.** Invented protection settings for the public IEEE 34 and IEEE 123 test feeders,
for `check_protection` tests and demos: a feeder breaker relay, a recloser and lateral fuses per feeder, and
time-current curves shaped like common device families. They are placeholders; do not use them for any real study.

- `curves.json`: time-current curves (`points` in amps, or `ieee` inverse-time parameters).
- `ieee34.csv`, `ieee123.csv`: one row per device, located on a switch or line segment by name.

Load with `feederline-mcp-admin load protection --region IEEE123` (after `load ieee`).
