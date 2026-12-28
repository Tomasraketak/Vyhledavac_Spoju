"""Testy MCP serveru (JSON-RPC 2.0, nástroje, zdroje, prompty, stdio i Streamable HTTP)."""

from __future__ import annotations

import datetime as dt
import io
import json
import threading
import urllib.error
import urllib.request
from decimal import Decimal

import pytest

from tests.conftest import at, make_journey
from vyhledavac import calendar_scan, mcp
from vyhledavac.engine import SearchEngine
from vyhledavac.models import ProviderResult, SearchResult
from vyhledavac.web import server as web


# ---- protokolový základ -----------------------------------------------------
@pytest.mark.asyncio
async def test_initialize_ping_and_errors():
    srv = mcp.McpServer()

    init = await srv.handle_message({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude"}},
    })
    assert init["id"] == 1
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["serverInfo"]["name"] == "vyhledavac-spoju"
    assert "tools" in init["result"]["capabilities"]

    # Notifikace nevrací žádnou odpověď
    notif = await srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif is None

    ping = await srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping == {"jsonrpc": "2.0", "id": 2, "result": {}}

    unknown = await srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "nope/method"})
    assert unknown["error"]["code"] == -32601

    bad = await srv.handle_message("not-an-object")
    assert bad["error"]["code"] == -32600


@pytest.mark.asyncio
async def test_tools_resources_and_prompts_listing():
    srv = mcp.McpServer()

    tools_resp = await srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert tool_names == {
        "search_connections",
        "search_timetable",
        "search_stations",
        "price_calendar",
        "list_providers",
        "european_discounts",
    }

    res_resp = await srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
    uris = {r["uri"] for r in res_resp["result"]["resources"]}
    assert {"vyhledavac://providers", "vyhledavac://hacks", "vyhledavac://discount-cards"} <= uris

    read_resp = await srv.handle_message({
        "jsonrpc": "2.0", "id": 3, "method": "resources/read",
        "params": {"uri": "vyhledavac://providers"},
    })
    data = json.loads(read_resp["result"]["contents"][0]["text"])
    assert any(p["name"] == "RegioJet" for p in data["providers"])

    prompts_resp = await srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"})
    assert prompts_resp["result"]["prompts"][0]["name"] == "plan_trip"

    prompt_get = await srv.handle_message({
        "jsonrpc": "2.0", "id": 5, "method": "prompts/get",
        "params": {"name": "plan_trip", "arguments": {"origin": "Praha", "destination": "Brno", "connections_only": "true"}},
    })
    assert "search_timetable" in prompt_get["result"]["messages"][0]["content"]["text"]


# ---- volání nástrojů --------------------------------------------------------
@pytest.mark.asyncio
async def test_tool_list_providers_and_search_stations():
    srv = mcp.McpServer()

    r1 = await srv.handle_message({
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "list_providers", "arguments": {}},
    })
    assert r1["result"]["isError"] is False
    payload = json.loads(r1["result"]["content"][0]["text"])
    assert "IDS" in payload["timetable_sources"]
    assert "isic" in payload["discount_cards"]

    r2 = await srv.handle_message({
        "jsonrpc": "2.0", "id": 11, "method": "tools/call",
        "params": {"name": "search_stations", "arguments": {"query": "brno hl", "limit": 5}},
    })
    assert r2["result"]["isError"] is False
    st = json.loads(r2["result"]["content"][0]["text"])
    assert any(p["name"] == "Brno hl. n." for p in st["places"])

    r_err = await srv.handle_message({
        "jsonrpc": "2.0", "id": 12, "method": "tools/call",
        "params": {"name": "search_stations", "arguments": {"query": ""}},
    })
    assert r_err["result"]["isError"] is True

    r_unknown = await srv.handle_message({
        "jsonrpc": "2.0", "id": 13, "method": "tools/call",
        "params": {"name": "neexistuje", "arguments": {}},
    })
    assert r_unknown["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_tool_search_timetable_and_search_connections(monkeypatch):
    seen_calls: list[dict] = []

    class _FakeEngine:
        def __init__(self, providers, hacks):
            self.providers = providers
            self.hacks = hacks

        async def search(self, query, *, sort_by="departure", enable_hacks=True, fresh=False, budget=None):
            seen_calls.append({
                "query": query,
                "providers": list(self.providers),
                "hacks": list(self.hacks),
                "sort_by": sort_by,
                "enable_hacks": enable_hacks,
            })
            j = make_journey(
                provider="IDS" if query.connections_only else "RegioJet",
                origin=query.origin,
                destination=query.destination,
                dep=query.departure,
                arr=query.departure + dt.timedelta(hours=2, minutes=30),
                price=None if query.connections_only else 249,
                stops=["Praha hl.n.", "Pardubice hl.n.", "Brno hl.n."],
            )
            return SearchResult(
                query=query,
                journeys=[j],
                provider_results=[ProviderResult(provider=j.provider, journeys=[j], elapsed=0.4)],
            )

        async def aclose(self):
            pass

    def fake_build(provider_names, *, filter_spec=(), hack_names=(), **kw):
        return _FakeEngine(provider_names, hack_names)

    monkeypatch.setattr(SearchEngine, "build", classmethod(lambda cls, *a, **kw: fake_build(*a, **kw)))

    srv = mcp.McpServer()

    # 1. Rychlý nástroj search_timetable (vždy bez cen a bez hacků)
    r_tt = await srv.handle_message({
        "jsonrpc": "2.0", "id": 20, "method": "tools/call",
        "params": {
            "name": "search_timetable",
            "arguments": {"origin": "Praha", "destination": "Brno", "date": "2026-10-01", "time": "08:00"},
        },
    })
    assert r_tt["result"]["isError"] is False
    tt = json.loads(r_tt["result"]["content"][0]["text"])
    assert tt["query"]["connections_only"] is True
    assert tt["summary"]["connections_only"] is True
    assert "cheapest" not in tt["summary"]
    assert len(tt["journeys"]) == 1
    assert "price_czk" not in tt["journeys"][0]
    assert "stops" not in tt["journeys"][0]["legs"][0]
    assert seen_calls[-1]["enable_hacks"] is False
    assert seen_calls[-1]["hacks"] == []

    # 2. Plný search_connections včetně cen, slev a zastávek
    r_full = await srv.handle_message({
        "jsonrpc": "2.0", "id": 21, "method": "tools/call",
        "params": {
            "name": "search_connections",
            "arguments": {
                "origin": "Praha",
                "destination": "Brno",
                "date": "2026-10-01",
                "time": "08:00",
                "age": 22,
                "isic": True,
                "include_stops": True,
                "sort_by": "price",
            },
        },
    })
    assert r_full["result"]["isError"] is False
    full = json.loads(r_full["result"]["content"][0]["text"])
    assert full["query"]["connections_only"] is False
    assert full["summary"]["cheapest"]["price_czk"] == 249.0
    assert full["journeys"][0]["price_czk"] == 249.0
    assert len(full["journeys"][0]["legs"][0]["stops"]) == 3
    assert seen_calls[-1]["enable_hacks"] is True
    assert seen_calls[-1]["query"].lead.is_student is True


@pytest.mark.asyncio
async def test_tool_price_calendar(monkeypatch):
    async def fake_scan(query, providers, *, days=7, on_day=None):
        return [
            calendar_scan.DayPrice(date=dt.date(2026, 10, 1), status="ok", min_price=Decimal(320),
                                   provider="RegioJet", departure=at(8), duration_minutes=150),
            calendar_scan.DayPrice(date=dt.date(2026, 10, 2), status="ok", min_price=Decimal(199),
                                   provider="RegioJet", departure=at(8), duration_minutes=150),
        ]

    monkeypatch.setattr(calendar_scan, "scan_calendar", fake_scan)
    srv = mcp.McpServer()
    resp = await srv.handle_message({
        "jsonrpc": "2.0", "id": 30, "method": "tools/call",
        "params": {"name": "price_calendar", "arguments": {"origin": "Praha", "destination": "Brno", "date": "2026-10-01"}},
    })
    assert resp["result"]["isError"] is False
    data = json.loads(resp["result"]["content"][0]["text"])
    assert data["cheapest_day"]["date"] == "2026-10-02"
    assert data["savings_vs_selected_czk"] == 121.0


# ---- stdio transport --------------------------------------------------------
@pytest.mark.asyncio
async def test_stdio_transport_roundtrip():
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "not valid json",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
    ]
    stdin = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    stdout = io.BytesIO()

    await mcp.serve_stdio(stdin=stdin, stdout=stdout)
    out_lines = [json.loads(line) for line in stdout.getvalue().decode("utf-8").splitlines() if line.strip()]
    assert len(out_lines) == 3  # initialize + parse error + ping (notifikace nevypíše nic)
    by_id = {m.get("id"): m for m in out_lines}
    assert by_id[1]["result"]["serverInfo"]["name"] == "vyhledavac-spoju"
    assert by_id[None]["error"]["code"] == -32700
    assert by_id[2]["result"] == {}


# ---- Streamable HTTP transport ----------------------------------------------
def test_streamable_http_transport():
    httpd, runner = mcp.make_http_server(host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # /health
        with urllib.request.urlopen(f"{base}/health", timeout=5) as r:
            health = json.loads(r.read())
            assert r.status == 200 and health["ok"] is True

        # POST /mcp initialize -> dostane Mcp-Session-Id
        req = urllib.request.Request(
            f"{base}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2025-03-26"}}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            sid = r.headers.get("Mcp-Session-Id")
            body = json.loads(r.read())
            assert r.status == 200 and sid and body["result"]["serverInfo"]["name"] == "vyhledavac-spoju"

        # Notifikace -> 202 Accepted bez těla
        notif_req = urllib.request.Request(
            f"{base}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Mcp-Session-Id": sid},
        )
        with urllib.request.urlopen(notif_req, timeout=5) as r:
            assert r.status == 202

        # GET /mcp -> 405 Method Not Allowed
        with pytest.raises(urllib.error.HTTPError) as exc_get:
            urllib.request.urlopen(f"{base}/mcp", timeout=5)
        assert exc_get.value.code == 405

        # Cizí Origin -> 403 Forbidden
        bad_origin = urllib.request.Request(
            f"{base}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_origin:
            urllib.request.urlopen(bad_origin, timeout=5)
        assert exc_origin.value.code == 403

        # DELETE /mcp -> 200
        del_req = urllib.request.Request(f"{base}/mcp", method="DELETE", headers={"Mcp-Session-Id": sid})
        with urllib.request.urlopen(del_req, timeout=5) as r:
            assert r.status == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        runner.stop()


# ---- konfigurace pro klienty & web endpoint ---------------------------------
def test_client_config_and_web_endpoint(monkeypatch, capsys):
    monkeypatch.setattr(mcp.sys, "executable", r"C:\Users\u\Vyhledavac\.venv\Scripts\pythonw.exe")
    cfg = mcp.build_client_configs(port=8766)
    entry = cfg["stdio"]["mcpServers"]["vyhledavac-spoju"]
    assert entry["command"].endswith("python.exe")
    assert entry["args"] == ["-m", "vyhledavac.mcp"]
    assert "http://127.0.0.1:8766/mcp" == cfg["http"]["mcpServers"]["vyhledavac-spoju"]["serverUrl"]

    assert mcp.main(["--print-config", "antigravity"]) == 0
    printed = capsys.readouterr().out
    assert "vyhledavac-spoju" in printed and "Antigravity" in printed

    # Web endpoint /api/mcp-config
    class _MiniApp(web.WebApp):
        def __init__(self):  # noqa: D107
            self.sessions = {}
            self.lock = threading.Lock()
            self.last_seen = 0.0

    srv = web.make_server(_MiniApp(), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/mcp-config", timeout=5) as r:
            data = json.loads(r.read())
            assert r.status == 200 and "mcpServers" in data["stdio"]
    finally:
        srv.shutdown()
        srv.server_close()
