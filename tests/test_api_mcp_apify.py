"""Tests for FastAPI REST endpoints, Streamable HTTP MCP JSON-RPC, PPE billing, and Apify metadata."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from or_tools_optimizer import apify_main
from or_tools_optimizer.app import QUICKSTART_EXAMPLES, ChargeOutcome, create_app

ROOT = Path(__file__).resolve().parent.parent


def test_actor_and_server_metadata_files() -> None:
    actor = json.loads((ROOT / ".actor" / "actor.json").read_text())
    assert actor["name"] == "or-tools-optimizer"
    assert actor["usesStandbyMode"] is True
    assert actor["dockerfile"] == "../Dockerfile"

    ppe = json.loads((ROOT / ".actor" / "pay_per_event.json").read_text())
    assert ppe["apify-actor-start"]["eventPriceUsd"] == 0.0001
    assert ppe["solve-bin-packing-3d"]["eventPriceUsd"] == 0.02
    assert ppe["solve-po-split"]["eventPriceUsd"] == 0.015
    assert ppe["solve-shift-roster"]["eventPriceUsd"] == 0.02
    assert ppe["solve-vrp"]["eventPriceUsd"] == 0.02

    server = json.loads((ROOT / "server.json").read_text())
    assert server["name"] == "io.github.jimmer-code/or-tools-optimizer"
    assert (ROOT / "assets" / "icon.png").exists()
    assert (ROOT / "LICENSE").exists()
    assert (ROOT / "Dockerfile").exists()


def test_root_healthz_and_llms_txt() -> None:
    client = TestClient(create_app())

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "application/json" in r_root.headers["content-type"]
    data = r_root.json()
    assert data["solvers"] == ["bin_packing_3d", "po_split", "shift_roster", "vrp"]
    assert set(data["quickstart_examples"].keys()) == set(QUICKSTART_EXAMPLES.keys())

    r_probe = client.get("/", headers={"x-apify-container-server-readiness-probe": "1"})
    assert r_probe.status_code == 200
    assert r_probe.json()["ready"] is True

    r_hz = client.get("/healthz")
    assert r_hz.status_code == 200
    hz = r_hz.json()
    assert hz["ok"] is True
    assert hz["solvers"] == ["bin_packing_3d", "po_split", "shift_roster", "vrp"]
    assert isinstance(hz["ortools_version"], str) and hz["ortools_version"]

    r_llms = client.get("/llms.txt")
    assert r_llms.status_code == 200
    assert "/mcp" in r_llms.text
    assert "/v1/solve/bin-packing-3d" in r_llms.text


def test_rest_endpoints_and_ppe_edge_cases() -> None:
    charged_events: list[str] = []

    async def unpriced_test_charge(event_name: str) -> ChargeOutcome:
        # CRITICAL PPE LESSON: charged_count=0 with limit_reached=False MUST succeed!
        charged_events.append(event_name)
        return ChargeOutcome(charged_count=0, limit_reached=False)

    client = TestClient(create_app(charge_fn=unpriced_test_charge))

    paths = [
        ("/v1/solve/bin-packing-3d", "bin_packing_3d", "solve-bin-packing-3d"),
        ("/v1/solve/po-split", "po_split", "solve-po-split"),
        ("/v1/solve/shift-roster", "shift_roster", "solve-shift-roster"),
        ("/v1/solve/vrp", "vrp", "solve-vrp"),
    ]
    for path, key, ev in paths:
        payload = {**QUICKSTART_EXAMPLES[key], "time_limit_seconds": 1.0}
        r = client.post(path, json=payload)
        assert r.status_code == 200, f"{path} failed: {r.text}"
        body = r.json()
        assert body["status"] in ("OPTIMAL", "FEASIBLE")
        assert body["verification"]["passed"] is True
        assert charged_events[-1] == ev

    # Invalid input must NOT charge
    prev_len = len(charged_events)
    r_bad = client.post("/v1/solve/bin-packing-3d", json={"bad": True})
    assert r_bad.status_code == 422
    assert len(charged_events) == prev_len

    # Invalid JSON returns 400
    r_json = client.post("/v1/solve/vrp", content="{not-json", headers={"content-type": "application/json"})
    assert r_json.status_code == 400

    # limit_reached=True MUST return 402
    async def exhausted_charge(_event_name: str) -> ChargeOutcome:
        return ChargeOutcome(charged_count=0, limit_reached=True)

    c_exhausted = TestClient(create_app(charge_fn=exhausted_charge))
    r_402 = c_exhausted.post("/v1/solve/po-split", json=QUICKSTART_EXAMPLES["po_split"])
    assert r_402.status_code == 402
    assert r_402.json()["error"] == "charge_limit_reached"


def test_mcp_streamable_http_protocol() -> None:
    charged: list[str] = []

    async def mock_charge(ev: str) -> ChargeOutcome:
        charged.append(ev)
        return ChargeOutcome(charged_count=0, limit_reached=False)

    client = TestClient(create_app(charge_fn=mock_charge))

    # GET /mcp returns 405
    assert client.get("/mcp").status_code == 405
    assert client.delete("/mcp").status_code == 204

    # initialize
    r_init = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
    )
    assert r_init.status_code == 200
    init_res = r_init.json()["result"]
    assert init_res["serverInfo"]["name"] == "or-tools-optimizer"
    assert "tools" in init_res["capabilities"]

    # notifications/initialized
    r_notif = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r_notif.status_code == 202

    # ping
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"}).json()["result"] == {}

    # tools/list
    r_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = r_list.json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "optimize_bin_packing_3d",
        "optimize_po_split",
        "optimize_shift_roster",
        "optimize_vrp",
    }
    for t in tools:
        assert t["inputSchema"]["type"] == "object"

    # tools/call for all 4 tools
    for tool_name, ex_key in [
        ("optimize_bin_packing_3d", "bin_packing_3d"),
        ("optimize_po_split", "po_split"),
        ("optimize_shift_roster", "shift_roster"),
        ("optimize_vrp", "vrp"),
    ]:
        r_call = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": tool_name,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": {**QUICKSTART_EXAMPLES[ex_key], "time_limit_seconds": 1.0},
                },
            },
        )
        assert r_call.status_code == 200
        res = r_call.json()["result"]
        assert res["isError"] is False
        assert res["structuredContent"]["status"] in ("OPTIMAL", "FEASIBLE")
        assert res["structuredContent"]["verification"]["passed"] is True
        assert json.loads(res["content"][1]["text"]) == res["structuredContent"]
        assert len(res["content"]) == 2

    assert charged == ["solve-bin-packing-3d", "solve-po-split", "solve-shift-roster", "solve-vrp"]

    # Error handling
    assert client.post("/mcp", content="bad", headers={"content-type": "application/json"}).json()["error"]["code"] == -32700
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "nope"}).json()["error"]["code"] == -32601
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "missing"}}).json()["error"]["code"] == -32602

    r_val_err = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "optimize_po_split", "arguments": {}}},
    )
    assert r_val_err.json()["result"]["isError"] is True

    # Limit reached on MCP returns isError=True
    async def limit_charge(_ev: str) -> ChargeOutcome:
        return ChargeOutcome(charged_count=0, limit_reached=True)

    c_lim = TestClient(create_app(charge_fn=limit_charge))
    r_lim = c_lim.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "optimize_po_split", "arguments": QUICKSTART_EXAMPLES["po_split"]},
        },
    )
    assert r_lim.json()["result"]["isError"] is True
    assert "charge limit reached" in r_lim.json()["result"]["content"][0]["text"].lower()


@dataclass
class _FakeChargeResult:
    event_charge_limit_reached: bool
    charged_count: int


def test_apify_batch_mode_and_standby_detection(monkeypatch: Any) -> None:
    monkeypatch.setenv("APIFY_META_ORIGIN", "STANDBY")
    assert apify_main.is_standby_mode() is True
    monkeypatch.delenv("APIFY_META_ORIGIN", raising=False)
    assert apify_main.is_standby_mode() is False

    # Build fake Actor context manager
    schema = json.loads((ROOT / ".actor" / "input_schema.json").read_text())
    default_input = {
        "operation": schema["properties"]["operation"]["prefill"],
        "payload": schema["properties"]["payload"]["prefill"],
    }

    def make_fake_actor(limit_on_event: str | None, input_data: dict[str, Any]):
        pushed: list[dict[str, Any]] = []
        charged: list[str] = []
        failed: list[str] = []

        class _FakeActor:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def charge(self, event_name: str, count: int = 1):
                charged.append(event_name)
                if event_name == limit_on_event:
                    return _FakeChargeResult(event_charge_limit_reached=True, charged_count=0)
                # Simulate unpriced test run: charged_count=0, limit_reached=False
                return _FakeChargeResult(event_charge_limit_reached=False, charged_count=0)

            async def get_input(self):
                return input_data

            async def push_data(self, data):
                pushed.append(data)

            async def fail(self, status_message: str = ""):
                failed.append(status_message)

        return _FakeActor(), pushed, charged, failed

    # 1. Unpriced test run MUST succeed end-to-end
    fake, pushed, charged, failed = make_fake_actor(None, default_input)
    monkeypatch.setattr(apify_main, "Actor", fake)
    asyncio.run(apify_main.run_batch_actor())
    assert charged == ["apify-actor-start", "solve-bin-packing-3d"]
    assert not failed
    assert len(pushed) == 1
    assert pushed[0]["status"] == "OPTIMAL"
    assert pushed[0]["verification"]["passed"] is True
    assert pushed[0]["operation"] == "optimize_bin_packing_3d"
    assert pushed[0]["chargedCount"] == 0

    # 2. Charge limit reached at solve event stops cleanly
    fake2, pushed2, charged2, _ = make_fake_actor("solve-bin-packing-3d", default_input)
    monkeypatch.setattr(apify_main, "Actor", fake2)
    asyncio.run(apify_main.run_batch_actor())
    assert charged2 == ["apify-actor-start", "solve-bin-packing-3d"]
    assert pushed2[0]["status"] == "CHARGE_LIMIT_REACHED"

    # 3. Charge limit reached at start event stops immediately
    fake3, pushed3, charged3, _ = make_fake_actor("apify-actor-start", default_input)
    monkeypatch.setattr(apify_main, "Actor", fake3)
    asyncio.run(apify_main.run_batch_actor())
    assert charged3 == ["apify-actor-start"]
    assert pushed3[0]["status"] == "CHARGE_LIMIT_REACHED"
