# SPDX-License-Identifier: Apache-2.0
"""Time-current curves: operating time (s) of a protective device at a current (A).

Curves are points (log-log interpolation, x in amps or in multiples of pickup) or inverse-time equations: IEEE C37.112
t = TD * (A / (M^p - 1) + B) and IEC 60255 t = TD * k / (M^a - 1), with M = I / pickup. Below pickup (or the first
point) the device does not operate: None. DEFAULT_CURVES are generic shapes used only where a device has no curve;
results computed on them are flagged curve_source = "default".
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_CURVES: dict[str, dict[str, Any]] = {
    # Generic T-link shapes in multiples of the link rating (minimum melt and total clear).
    "DEFAULT-FUSE-MM": {"kind": "points", "axis": "multiple",
                        "points": [[2.0, 300], [2.3, 100], [3.1, 20], [4.6, 4], [7.7, 0.9], [15.4, 0.15], [30.8, 0.04],
                                   [77, 0.012]]},
    "DEFAULT-FUSE-TC": {"kind": "points", "axis": "multiple",
                        "points": [[2.3, 300], [2.7, 100], [3.7, 20], [5.4, 4], [9.2, 0.9], [18.5, 0.2], [38.5, 0.05],
                                   [92, 0.016]]},
    "DEFAULT-RECL-FAST": {"kind": "ieee", "params": {"A": 0.0515, "B": 0.114, "p": 0.02, "TD": 0.1}},
    "DEFAULT-RECL-SLOW": {"kind": "ieee", "params": {"A": 19.61, "B": 0.491, "p": 2.0, "TD": 2.0}},
    "DEFAULT-RELAY-VI": {"kind": "ieee", "params": {"A": 19.61, "B": 0.491, "p": 2.0, "TD": 3.0}},
}


def operate_time(curve: dict[str, Any], amps: float, pickup_a: float | None) -> float | None:
    kind = curve["kind"]
    if kind == "points":
        pts = sorted((float(x), float(t)) for x, t in curve["points"])
        if curve.get("axis", "multiple") == "multiple":
            if not pickup_a:
                return None
            x = amps / pickup_a
        else:
            x = amps
        if x < pts[0][0]:
            return None
        if x >= pts[-1][0]:
            return pts[-1][1]
        for (x0, t0), (x1, t1) in zip(pts, pts[1:], strict=False):
            if x0 <= x <= x1:
                f = (math.log(x) - math.log(x0)) / (math.log(x1) - math.log(x0))
                return math.exp(math.log(t0) + f * (math.log(t1) - math.log(t0)))
        return None
    if not pickup_a:
        return None
    m = amps / pickup_a
    p = curve["params"]
    if m <= 1.0:
        return None
    if kind == "ieee":
        return float(p["TD"]) * (float(p["A"]) / (m ** float(p["p"]) - 1) + float(p["B"]))
    if kind == "iec":
        return float(p["TD"]) * float(p["k"]) / (m ** float(p["a"]) - 1)
    raise ValueError(f"unknown curve kind {kind!r}")
