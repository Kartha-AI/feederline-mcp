# SPDX-License-Identifier: Apache-2.0
"""Core engine tool bodies by tool name, for plug-ins that run a core study in-process on their session.

load_feeder is not listed: it replaces the session's model, which a plug-in tool must not do. set_control changes the
session circuit; a plug-in that calls it must do so inside a sweep (PluginContext.sweep) so the circuit is restored.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from .._runner import Output, Services
from . import (
    capacity,
    compare_cases,
    der,
    fault_study,
    loading,
    losses,
    phase_balance,
    power_flow,
    protection,
    regulators,
    set_control,
    timeseries,
    voltages,
)

Body = Callable[[Any, Any], Output]


def core_bodies(services: Services) -> dict[str, tuple[type[BaseModel], Body]]:
    def svc(mod: Any) -> Body:
        return lambda s, a: mod.execute(services, s, a)

    return {
        "run_power_flow": (power_flow.PowerFlowInput, power_flow.execute),
        "check_voltages": (voltages.CheckVoltagesInput, lambda s, a: voltages.execute(s, a, services)),
        "analyze_capacity": (capacity.AnalyzeCapacityInput, svc(capacity)),
        "optimize_der": (der.OptimizeDerInput, svc(der)),
        "run_timeseries": (timeseries.TimeseriesInput, svc(timeseries)),
        "compare_cases": (compare_cases.CompareCasesInput, svc(compare_cases)),
        "fault_study": (fault_study.FaultStudyInput, svc(fault_study)),
        "phase_balance": (phase_balance.PhaseBalanceInput, svc(phase_balance)),
        "losses_by_segment": (losses.LossesInput, svc(losses)),
        "line_loading": (loading.LineLoadingInput, svc(loading)),
        "regulator_status": (regulators.RegulatorStatusInput, svc(regulators)),
        "set_control": (set_control.SetControlInput, svc(set_control)),
        "check_protection": (protection.CheckProtectionInput, svc(protection)),
    }
