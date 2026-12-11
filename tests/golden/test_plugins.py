# SPDX-License-Identifier: Apache-2.0
"""The feederline_mcp.tools plug-in point: discovery, selection, duplicate names, SQL and engine plug-in tools."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from feederline_mcp import engine
from feederline_mcp.tools import register_all
from feederline_mcp.tools.plugins import PluginContext, register_plugins
from loaders.common import mrid

PLUGINS = str(Path(__file__).parent.parent / "plugins")
H13 = str(mrid("ieee13", "breaker", "head"))


@pytest.fixture
def plugin_path():
    sys.path.insert(0, PLUGINS)
    yield
    sys.path.remove(PLUGINS)
    sys.modules.pop("feederline_dummy_plugin", None)


def server(services, spec=None):
    mcp = FastMCP("plugins")
    register_all(mcp, services)
    loaded = register_plugins(mcp, services, spec)
    return mcp, loaded


def env_of(res):
    return res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)


def test_discovery_and_selection(plugin_path, services):
    mcp, loaded = server(services)
    names = {t.name for t in mcp._tool_manager.list_tools()}
    assert loaded == {"dummy": ["dummy_equipment_count", "dummy_engine_probe"]}
    assert len(names) == 35 + 2
    for spec in ("none", "other"):
        mcp, loaded = server(services, spec)
        assert loaded == {} and len(mcp._tool_manager.list_tools()) == 35
    mcp, loaded = server(services, "dummy")
    assert list(loaded) == ["dummy"]


def test_duplicate_tool_name_refused(services):
    mcp = FastMCP("dup")
    register_all(mcp, services)
    ctx = PluginContext(mcp=mcp, services=services, plugin="bad")
    with pytest.raises(RuntimeError, match="fault_study"):
        @ctx.tool()
        async def fault_study() -> dict:  # noqa: RUF029
            return {}


def test_plugin_annotations_read_only(plugin_path, services):
    mcp, _ = server(services)
    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert tools["dummy_engine_probe"].annotations.readOnlyHint is True
    assert tools["dummy_equipment_count"].annotations.readOnlyHint is True


@pytest.mark.db
def test_sql_and_engine_plugin_tools(plugin_path, loaded, services, tmp_path):
    mcp, _ = server(services)

    async def run():
        async with create_connected_server_and_client_session(mcp._mcp_server) as client:
            listed = {t.name for t in (await client.list_tools()).tools}
            assert {"dummy_equipment_count", "dummy_engine_probe"} <= listed
            cnt = env_of(await client.call_tool("dummy_equipment_count", {"region_code": "IEEE13"}))
            assert cnt["success"] and cnt["data"]["equipment"] > 10 and cnt["model"] is None
            assert cnt["meta"]["engine"] is None
            nomodel = env_of(await client.call_tool("dummy_engine_probe", {"bus": "675"}))
            assert nomodel["errors"][0]["code"] == "no_model"
            lf = env_of(await client.call_tool("load_feeder", {"root_mrid": H13, "region_code": "IEEE13",
                                                                 "case": "planning"}))
            assert lf["success"]
            sid = lf["meta"]["session_id"]
            s = services.store.get(sid)
            before, after = tmp_path / "b", tmp_path / "a"
            before.mkdir(), after.mkdir()
            engine.save_circuit(s.dss, str(before))
            probe = env_of(await client.call_tool("dummy_engine_probe", {"bus": "675", "kw": 500}))
            assert probe["success"], probe["errors"]
            d = probe["data"]
            assert d["buses"] == lf["data"]["buses"] and d["max_fault_current_a"] > 1000
            assert d["head_kw_with_der"] < d["load_kw"] - 400  # the PV offsets about 500 kW at the head
            assert probe["meta"]["study_id"] and probe["model"]["root_name"] == "IEEE13 Head"
            engine.save_circuit(s.dss, str(after))
            for f in before.iterdir():
                assert f.read_text().splitlines()[1:] == (after / f.name).read_text().splitlines()[1:], f.name
            bad = env_of(await client.call_tool("dummy_engine_probe", {"bus": "675", "kw": -1}))
            assert bad["errors"][0]["code"] == "invalid_input"

    asyncio.run(run())


@pytest.mark.db
def test_create_app_loads_plugins(plugin_path, monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    from feederline_mcp import config

    monkeypatch.setenv("FEEDERLINE_MCP_NO_APP", "1")
    from feederline_mcp.app import create_app
    from tests.conftest import MCP_URL

    settings = config.Settings(adapter="local", database_url=MCP_URL, bearer_token="t", snapshot_dir=tmp_path)
    app = create_app(settings)
    assert app.state.plugins == {"dummy": ["dummy_equipment_count", "dummy_engine_probe"]}
    with TestClient(app) as c:
        assert c.get("/healthz").json()["plugins"] == {"dummy": 2}
    app = create_app(config.Settings(adapter="local", database_url=MCP_URL, bearer_token="t", snapshot_dir=tmp_path,
                                     tool_plugins="none"))
    assert app.state.plugins == {}


@pytest.mark.db
def test_temporary_der_and_plugin_meta(loaded, services, tmp_path):
    from feederline_mcp.adapters.base import Principal
    from feederline_mcp.tools._runner import Output, run_tool
    from feederline_mcp.tools.engine import load_feeder

    P = Principal("tester", ["*"])
    raw = {"root_mrid": H13, "region_code": "IEEE13", "case": "planning"}
    assert run_tool(services, "tmp-der", P, "load_feeder", load_feeder.LoadFeederInput, raw,
                    lambda s, a: load_feeder.execute(services, s, a), needs_model=False)["success"]
    s = services.store.get("tmp-der")
    ctx = PluginContext(mcp=None, services=services, plugin="t")
    before, after = tmp_path / "b", tmp_path / "a"
    before.mkdir(), after.mkdir()
    engine.save_circuit(s.dss, str(before))
    with ctx.temporary_der(s, [{"id": "APP", "bus": "675", "phases": "ABC", "kw": 500, "kva": 500,
                                "fault_current_pu": 1.2}]) as recs:
        assert recs[0]["dss_name"] == "tmp_der_0" and len(s.model.der_overlay) == 1
        out = ctx.call_core(s, "fault_study", {"bus": "675", "include_der_contribution": True})
        summ = out.data["summary"]["der_contribution"]
        assert summ["der_count"] == 1 and summ["aggregate_der_a"] == pytest.approx(1.2 * 500 / (3 ** 0.5 * 4.16), abs=0.1)
    assert s.model.der_overlay == []
    engine.save_circuit(s.dss, str(after))
    for f in before.iterdir():
        assert f.read_text().splitlines()[1:] == (after / f.name).read_text().splitlines()[1:], f.name

    class In(load_feeder.BaseModel):
        pass

    env = run_tool(services, "meta", P, "m", In, {}, lambda c, a: Output({"x": 1}, meta={"isa": {"v": "1"},
                                                                                         "session_id": "spoof"}),
                   needs_model=False, needs_session=False)
    assert env["meta"]["isa"] == {"v": "1"} and env["meta"]["session_id"] == "meta"
