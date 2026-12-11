# SPDX-License-Identifier: Apache-2.0
"""Load protection settings (devices and time-current curves) for a region from a CSV and a curves JSON file.

The bundled data in loaders/data/protection is SYNTHETIC (IEEE 34 and IEEE 123). Other sources map their export onto
the same two files. Devices are located on a conducting equipment by name within the region; device mRIDs are stable
(uuid5 of region and device name). Reloading a region replaces its devices.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .common import database_url, mrid

DATA = Path(__file__).parent / "data" / "protection"


def read_devices(path: Path) -> list[dict[str, str]]:
    lines = [ln for ln in path.read_text().splitlines() if not ln.startswith("#")]
    return list(csv.DictReader(io.StringIO("\n".join(lines))))


def load(region: str, url: str | None = None, devices: Path | None = None, curves: Path | None = None,
         source: str = "synthetic") -> dict[str, int]:
    devices = devices or DATA / f"{region.lower()}.csv"
    curves = curves or DATA / "curves.json"
    cv = json.loads(curves.read_text())["curves"]
    rows = read_devices(devices)
    with psycopg.connect(url or database_url()) as conn, conn.transaction():
        for c in cv:
            conn.execute(
                "INSERT INTO tcc_curve (curve_id, kind, axis, points, params, description, source) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (curve_id) DO UPDATE SET kind = EXCLUDED.kind, "
                "axis = EXCLUDED.axis, points = EXCLUDED.points, params = EXCLUDED.params, "
                "description = EXCLUDED.description, source = EXCLUDED.source",
                (c["curve_id"], c["kind"], c.get("axis", "multiple"), Jsonb(c.get("points")) if c.get("points") else None,
                 Jsonb(c.get("params")) if c.get("params") else None, c.get("description"), source))
        conn.execute("DELETE FROM protection_device WHERE region_code = %s", (region,))
        for r in rows:
            eq = conn.execute("SELECT mrid FROM conducting_equipment WHERE name = %s AND region_code = %s "
                              "AND valid_to IS NULL", (r["equipment"], region)).fetchone()
            if eq is None:
                raise ValueError(f"{devices.name}: equipment {r['equipment']!r} not found in {region}")

            def num(k: str, r: dict[str, str] = r) -> float | None:
                return float(r[k]) if r.get(k) else None

            intervals = [float(x) for x in r["reclose_intervals_s"].split(";")] if r.get("reclose_intervals_s") else None
            conn.execute(
                "INSERT INTO protection_device (device_mrid, equipment_mrid, name, device_type, interrupt_rating_a, "
                "pickup_a, ground_pickup_a, curve_id, fast_curve_id, min_melt_curve_id, reclose_intervals_s, "
                "settings_source, region_code) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (mrid(region.lower(), "protection", r["name"]), eq[0], r["name"], r["device_type"],
                 num("interrupt_rating_a"), num("pickup_a"), num("ground_pickup_a"), r.get("curve_id") or None,
                 r.get("fast_curve_id") or None, r.get("min_melt_curve_id") or None,
                 Jsonb(intervals) if intervals else None, source, region))
    return {"curves": len(cv), "devices": len(rows)}
