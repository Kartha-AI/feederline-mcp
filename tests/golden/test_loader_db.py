# SPDX-License-Identifier: Apache-2.0
import psycopg
import pytest

from feederline_mcp import engine
from feederline_mcp.adapters.base import Principal
from feederline_mcp.compiler import compile_feeder
from loaders import ieee
from loaders.common import mrid, write_rows
from tests import smartds_mini
from tests.conftest import LOADER_URL, MCP_URL

pytestmark = pytest.mark.db

COUNTS = """
SELECT (SELECT count(*) FROM conducting_equipment) AS ce, (SELECT count(*) FROM terminal) AS t,
       (SELECT count(*) FROM connectivity_node) AS cn, (SELECT count(*) FROM measurement) AS m,
       (SELECT count(*) FROM network_edges) AS e
"""
ORPHANS = """
SELECT count(*) AS n FROM terminal t LEFT JOIN connectivity_node cn ON cn.mrid = t.connectivity_node_mrid
WHERE cn.mrid IS NULL
"""


def test_loader_is_idempotent(loaded, ds):
    before = ds.query(COUNTS, {}, ["*"])[0]
    ieee.load(13, LOADER_URL)
    assert ds.query(COUNTS, {}, ["*"])[0] == before


def test_reloading_lines_as_fuses_leaves_no_line_rows_and_back(tmp_path):
    """A 0.2.0 compiler emits equipment that is both a line and a switch twice, and the engine rejects it. Rolled
    back at the end."""
    source = smartds_mini.write(tmp_path)
    count = """
    SELECT count(*) FILTER (WHERE seg.mrid IS NOT NULL), count(*) FILTER (WHERE sw.mrid IS NOT NULL)
    FROM conducting_equipment ce LEFT JOIN ac_line_segment seg ON seg.mrid = ce.mrid
    LEFT JOIN switch sw ON sw.mrid = ce.mrid WHERE ce.region_code = 'MINI' AND ce.name LIKE 'FUSE(%%'
    """
    with psycopg.connect(LOADER_URL) as conn:
        for fuses, want in ((False, (2, 0)), (True, (0, 2)), (False, (2, 0))):
            write_rows(conn, smartds_mini.build(source, fuses))
            assert conn.execute(count, {}).fetchone() == want
        conn.rollback()


def test_the_compiler_ignores_subtype_rows_from_another_class(loaded, ds):
    """Left by an older loader: a line with a switch row, and a switch with a line row."""
    line, switch = mrid("ieee13", "line", "632633"), mrid("ieee13", "switch", "671692")
    with psycopg.connect(LOADER_URL, autocommit=True) as conn:
        kinds = conn.execute("SELECT cim_class FROM conducting_equipment WHERE mrid = ANY(%s) ORDER BY 1",
                             ([line, switch],)).fetchall()
        assert kinds == [("ACLineSegment",), ("LoadBreakSwitch",)]
        try:
            conn.execute("INSERT INTO switch (mrid) VALUES (%s)", (line,))
            conn.execute("INSERT INTO ac_line_segment (mrid, length, r, x) VALUES (%s, 1, 1, 1)", (switch,))
            cf = compile_feeder(ds, Principal("test", ["*"]), mrid("ieee13", "breaker", "head"), "planning", "IEEE13")
        finally:
            conn.execute("DELETE FROM switch WHERE mrid = %s", (line,))
            conn.execute("DELETE FROM ac_line_segment WHERE mrid = %s", (switch,))
    ctx = engine.new_context()
    engine.run(ctx, cf.commands)  # raises on a duplicate element
    assert engine.solve(ctx).converged


def test_network_edges_built_and_no_orphans(loaded, ds):
    edges = ds.query("SELECT region_code, count(*) AS n FROM network_edges GROUP BY 1 ORDER BY 1", {}, ["*"])
    counts = {r["region_code"]: r["n"] for r in edges}
    assert {k: counts.get(k) for k in ("IEEE123", "IEEE13", "IEEE34")} == {"IEEE123": 135, "IEEE13": 18, "IEEE34": 41}
    assert ds.query(ORPHANS, {}, ["*"])[0]["n"] == 0


def test_loading_leaves_the_solution_fixtures_alone(monkeypatch):
    from loaders import ieee

    monkeypatch.setattr(ieee, "write_fixture", lambda *a: pytest.fail("load() wrote a solution fixture"))
    assert ieee.load(13, LOADER_URL).counts["network_edges"] > 0


def test_injected_pool_returns_dict_rows():
    from psycopg_pool import ConnectionPool

    from feederline_mcp.adapters.local import LocalDataSource, PostgresStudySink
    from loaders.common import mrid

    ds = LocalDataSource(pool=ConnectionPool(MCP_URL, min_size=1, max_size=1, open=True))  # tuple rows by default
    try:
        assert ds.query("SELECT 1 AS one", {}, ["*"]) == [{"one": 1}]
        assert all(isinstance(r, dict) for r in PostgresStudySink(ds).recent(mrid("ieee13", "breaker", "head")))
    finally:
        ds.close()
