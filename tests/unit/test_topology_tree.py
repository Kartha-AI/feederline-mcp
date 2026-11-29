# SPDX-License-Identifier: Apache-2.0
"""The tree tool keeps to its size budget; the tree resource returns every node."""

import json
from types import SimpleNamespace
from uuid import UUID

from feederline_mcp.shapes import BUDGET_BYTES
from feederline_mcp.tools import resources
from feederline_mcp.tools.sql.common import EquipmentFields
from feederline_mcp.tools.sql.topology import Item, Tree, tree_data

N = 2000
ROOT = UUID(int=1)


def big_tree():
    anchor = SimpleNamespace(mrid=ROOT, name="Head", cim_class="Breaker")
    items = {}
    for i in range(N):
        m = UUID(int=i + 2)
        items[m] = Item(m, f"L{i}", "ACLineSegment", None, 1, i / 1000, [0, i + 1], "edge")
    return Tree(anchor, "operational", None, items, {}, {}, list(items))


def test_tool_tree_is_cut_to_the_budget():
    d = tree_data(big_tree(), "full", 10**9, "grid://rest")
    assert d.truncated and d.resource == "grid://rest" and 0 < len(d.nodes) < N


def test_tree_resource_returns_every_node(monkeypatch):
    monkeypatch.setattr(resources, "_call", lambda services, ctx: None)
    monkeypatch.setattr(resources, "_region_of", lambda c, mrid: "R")
    monkeypatch.setattr(resources, "sql_anchor", lambda c, mrid, region, case: None)
    monkeypatch.setattr(resources, "build_tree", lambda c, a, case: big_tree())
    monkeypatch.setattr(resources, "equipment_fields", lambda c, mrids: EquipmentFields({}, []))
    body = resources.feeder_tree_resource(None, None, str(ROOT), {})
    tree = json.loads(body)
    assert len(body) > BUDGET_BYTES and tree["truncated"] is False
    assert len(tree["nodes"]) == len(tree["edges"]) == N
