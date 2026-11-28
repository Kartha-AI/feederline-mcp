# SPDX-License-Identifier: Apache-2.0
"""MCP tool annotations: clients use these hints to decide when to ask the user for confirmation.

A tool that writes to the CIM or operates equipment must set destructiveHint=True; none does today.
"""

from mcp.types import ToolAnnotations

# Changes neither the database model nor the session's choice of circuit. Sweeps restore the circuit they change.
READ_ONLY = ToolAnnotations(readOnlyHint=True)
# load_feeder: replaces the circuit in this session's memory; the database model is unchanged.
REPLACES_SESSION_MODEL = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
# set_control: sets devices in the in-memory circuit to absolute values, so repeating a call changes nothing more.
CHANGES_SESSION_CIRCUIT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True)
