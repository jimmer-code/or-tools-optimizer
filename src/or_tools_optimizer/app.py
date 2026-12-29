"""FastAPI Standby REST + Streamable HTTP JSON-RPC 2.0 MCP Server."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import anyio
import ortools
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from . import __version__
from .solvers import (
    BinPacking3DRequest,
    POSplitRequest,
    ShiftRosterRequest,
    VRPRequest,
    optimize_bin_packing_3d,
    optimize_po_split,
    optimize_shift_roster,
    optimize_vrp,
)

logger = logging.getLogger("or_tools_optimizer")

MCP_PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_SOLVERS = ["bin_packing_3d", "po_split", "shift_roster", "vrp"]


@dataclass(frozen=True)
class ChargeOutcome:
    """Normalized PPE charge result.

    CRITICAL: Only `limit_reached=True` means budget exhaustion.
    `charged_count=0` with `limit_reached=False` occurs in unpriced local/test runs
    and MUST proceed normally.
    """

    charged_count: int = 0
    limit_reached: bool = False


ChargeFn = Callable[[str], Awaitable[ChargeOutcome]]


async def _noop_charge(_event_name: str) -> ChargeOutcome:
    return ChargeOutcome(charged_count=0, limit_reached=False)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    event_name: str
    price_usd: float
    rest_path: str
    title: str
    description: str
    request_model: type[BaseModel]
    solver_fn: Callable[[Any], BaseModel]


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="optimize_bin_packing_3d",
        event_name="solve-bin-packing-3d",
        price_usd=0.02,
        rest_path="/v1/solve/bin-packing-3d",
        title="3D Bin / Carton Packing Optimizer",
        description=(
            "Exact 3D carton and container packing via Google OR-Tools CP-SAT. "
            "Guarantees non-overlapping placement inside container bounds, optional 6-axis orthogonal "
            "rotations, weight capacity limits, and exact integer scaling. Minimizes total container cost."
        ),
        request_model=BinPacking3DRequest,
        solver_fn=optimize_bin_packing_3d,
    ),
    ToolSpec(
        name="optimize_po_split",
        event_name="solve-po-split",
        price_usd=0.015,
        rest_path="/v1/solve/po-split",
        title="Multi-Supplier PO Split & Customs Optimizer",
        description=(
            "Optimizes multi-supplier purchase orders via Google OR-Tools CP-SAT. "
            "Handles MOQs, supplier capacity caps, lead-time limits, fixed shipping & free-shipping "
            "thresholds, and customs de minimis parcel splitting (e.g. $50 Remessa Conforme cap)."
        ),
        request_model=POSplitRequest,
        solver_fn=optimize_po_split,
    ),
    ToolSpec(
        name="optimize_shift_roster",
        event_name="solve-shift-roster",
        price_usd=0.02,
        rest_path="/v1/solve/shift-roster",
        title="Multi-Constraint Shift Rostering Optimizer",
        description=(
            "Generates provably compliant employee shift rosters via Google OR-Tools CP-SAT. "
            "Enforces skill coverage per shift, unavailability, max shifts, no overlapping shifts, "
            "and minimum rest hours while minimizing fairness spread or total wage cost."
        ),
        request_model=ShiftRosterRequest,
        solver_fn=optimize_shift_roster,
    ),
    ToolSpec(
        name="optimize_vrp",
        event_name="solve-vrp",
        price_usd=0.02,
        rest_path="/v1/solve/vrp",
        title="Vehicle Routing with Time Windows (CVRPTW)",
        description=(
            "Solves Capacitated Vehicle Routing Problems with Time Windows using Google OR-Tools "
            "pywrapcp RoutingModel. Supports custom distance matrices or Haversine x 1.25 road factor, "
            "vehicle capacities, max distance limits, service times, and dropped-stop reporting."
        ),
        request_model=VRPRequest,
        solver_fn=optimize_vrp,
    ),
]

TOOL_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}

QUICKSTART_EXAMPLES: dict[str, dict[str, Any]] = {
    "bin_packing_3d": {
        "containers": [
            {"id": "box-s", "length": 30, "width": 20, "height": 15, "max_weight": 8, "cost": 2.5, "max_count": 5},
            {"id": "box-m", "length": 40, "width": 30, "height": 25, "max_weight": 15, "cost": 4.2, "max_count": 5},
        ],
        "items": [
            {"sku": "SKU-A", "length": 18, "width": 14, "height": 10, "weight": 2.1, "quantity": 2, "allow_rotation": True},
            {"sku": "SKU-B", "length": 12, "width": 10, "height": 8, "weight": 1.4, "quantity": 3, "allow_rotation": True},
        ],
        "time_limit_seconds": 5.0,
    },
    "po_split": {
        "demands": [{"sku": "WIDGET", "quantity": 6}, {"sku": "GADGET", "quantity": 2}],
        "suppliers": [
            {
                "id": "sup-a",
                "lead_time_days": 5,
                "fixed_shipping_cost": 12,
                "free_shipping_threshold": 60,
                "offers": [
                    {"sku": "WIDGET", "unit_price": 9.5, "moq": 2, "max_qty": 10},
                    {"sku": "GADGET", "unit_price": 24, "moq": 1, "max_qty": 5},
                ],
            },
            {
                "id": "sup-b",
                "lead_time_days": 3,
                "fixed_shipping_cost": 6,
                "offers": [
                    {"sku": "WIDGET", "unit_price": 10.5, "moq": 1, "max_qty": 4},
                    {"sku": "GADGET", "unit_price": 21, "moq": 1, "max_qty": 5},
                ],
            },
        ],
        "max_lead_time_days": 7,
        "customs_parcel_cap_usd": 50,
        "parcel_shipping_cost": 4.5,
        "over_cap_duty_rate": 0.6,
    },
    "shift_roster": {
        "employees": [
            {"id": "emp-1", "skills": ["nurse", "lead"], "max_shifts": 3, "hourly_rate": 45},
            {"id": "emp-2", "skills": ["nurse"], "max_shifts": 3, "hourly_rate": 38},
            {"id": "emp-3", "skills": ["nurse", "lead"], "max_shifts": 3, "hourly_rate": 42},
        ],
        "shifts": [
            {"id": "d1-am", "day": 0, "start_hour": 7, "end_hour": 15, "required_skills": {"nurse": 1, "lead": 1}},
            {"id": "d1-pm", "day": 0, "start_hour": 15, "end_hour": 23, "required_skills": {"nurse": 1}},
            {"id": "d2-am", "day": 1, "start_hour": 7, "end_hour": 15, "required_skills": {"nurse": 1, "lead": 1}},
        ],
        "min_rest_hours": 11,
        "optimize_for": "fairness",
    },
    "vrp": {
        "depot": {"id": "depot", "lat": 37.7749, "lon": -122.4194, "time_window": [480, 1080]},
        "stops": [
            {"id": "stop-1", "lat": 37.7849, "lon": -122.4094, "demand": 4, "service_minutes": 10, "time_window": [500, 660]},
            {"id": "stop-2", "lat": 37.7649, "lon": -122.4294, "demand": 6, "service_minutes": 15, "time_window": [540, 720]},
            {"id": "stop-3", "lat": 37.7599, "lon": -122.4044, "demand": 5, "service_minutes": 10, "time_window": [600, 840]},
        ],
        "vehicles": [
            {"id": "van-1", "capacity": 10, "max_distance_km": 40},
            {"id": "van-2", "capacity": 10, "max_distance_km": 40},
        ],
    },
}


def _summarize_result(tool_name: str, data: dict[str, Any]) -> str:
    status = data.get("status", "UNKNOWN")
    ms = data.get("solve_time_ms", 0)
    if tool_name == "optimize_bin_packing_3d":
        return (
            f"3D Bin Packing [{status}] in {ms} ms: packed {data.get('total_items_packed')}/"
            f"{data.get('total_items_requested')} items into {data.get('total_containers_used')} "
            f"container(s), total_cost={data.get('total_cost')}, "
            f"volume_utilization={data.get('overall_volume_utilization_pct')}%."
        )
    if tool_name == "optimize_po_split":
        return (
            f"PO Split [{status}] in {ms} ms: total_cost={data.get('total_cost')} "
            f"(goods={data.get('total_goods_cost')}, shipping={data.get('total_shipping_cost')}, "
            f"duty={data.get('total_duty_cost')}), suppliers={len(data.get('allocations', []))}, "
            f"savings_vs_single_supplier={data.get('savings_vs_single_supplier_usd')}."
        )
    if tool_name == "optimize_shift_roster":
        return (
            f"Shift Roster [{status}] in {ms} ms: coverage_verified={data.get('coverage_verified')}, "
            f"fairness_spread={data.get('fairness_spread')}, total_cost={data.get('total_cost')}."
        )
    if tool_name == "optimize_vrp":
        return (
            f"CVRPTW [{status}] in {ms} ms: visited {data.get('total_stops_visited')}/"
            f"{data.get('total_stops_requested')} stops across {len(data.get('routes', []))} "
            f"route(s), total_distance_km={data.get('total_fleet_distance_km')}, "
            f"dropped={len(data.get('dropped_stops', []))}."
        )
    return f"{tool_name} [{status}] in {ms} ms."


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _build_llms_txt() -> str:
    lines = [
        "# OR-Tools Optimizer",
        "",
        "Deterministic combinatorial optimization REST API & Streamable HTTP MCP Server powered by Google OR-Tools.",
        "Zero scraping, zero proxies, zero hallucinated arithmetic.",
        "",
        "## Endpoints",
        "- GET / — Service metadata, tool catalog, pricing, and quickstart JSON examples",
        "- GET /healthz — Liveness & solver readiness probe",
        "- POST /mcp — Streamable HTTP JSON-RPC 2.0 MCP endpoint",
    ]
    for t in TOOLS:
        lines.append(f"- POST {t.rest_path} — {t.title} (PPE event `{t.event_name}`, ${t.price_usd:.4g}/solve)")
    lines.extend(
        [
            "",
            "## MCP Tools",
            *[f"- {t.name}: {t.description}" for t in TOOLS],
            "",
            "## Limits",
            "- Default time_limit_seconds: 5.0 (min 0.1, max 15.0)",
            "- Strict schema validation (extra fields rejected)",
            "- Hard size caps enforced on every solver to guarantee bounded runtime",
        ]
    )
    return "\n".join(lines) + "\n"


def create_app(charge_fn: ChargeFn | None = None) -> FastAPI:
    """Create the FastAPI application with an optional Apify PPE charging hook."""
    active_charge: ChargeFn = charge_fn or _noop_charge

    app = FastAPI(
        title="OR-Tools Optimizer",
        version=__version__,
        description=(
            "Deterministic mathematical optimization API & Streamable HTTP MCP Server "
            "powered by Google OR-Tools (3D Bin Packing, PO Split, Shift Rostering, CVRPTW)."
        ),
        docs_url=None,
        redoc_url=None,
    )

    assets = Path(__file__).with_name("playground")
    app.mount("/playground/assets", StaticFiles(directory=assets), name="playground-assets")

    @app.get("/playground", response_class=HTMLResponse)
    def playground() -> str:
        # Browsing presets must never initiate a paid Standby solve.
        page = (assets / "index.html").read_text(encoding="utf-8")
        return page.replace("__AUTO_SOLVE__", "true" if charge_fn is None else "false")

    @app.get("/")
    async def root(request: Request) -> JSONResponse:
        is_probe = request.headers.get("x-apify-container-server-readiness-probe") is not None
        if is_probe:
            return JSONResponse({"ok": True, "service": "or-tools-optimizer", "ready": True})
        return JSONResponse(
            {
                "name": "or-tools-optimizer",
                "version": __version__,
                "ortools_version": ortools.__version__,
                "description": (
                    "Deterministic mathematical optimization Apify Pay-Per-Event (PPE) Actor "
                    "and Standby Streamable HTTP MCP Server powered by Google OR-Tools "
                    "(CP-SAT + RoutingModel)."
                ),
                "solvers": SUPPORTED_SOLVERS,
                "endpoints": {
                    "overview": "GET /",
                    "playground": "GET /playground",
                    "healthz": "GET /healthz",
                    "llms_txt": "GET /llms.txt",
                    "mcp": "POST /mcp",
                    "rest": {t.name: f"POST {t.rest_path}" for t in TOOLS},
                },
                "pricing_usd": {
                    "apify-actor-start": 0.0001,
                    **{t.event_name: t.price_usd for t in TOOLS},
                },
                "quickstart_examples": QUICKSTART_EXAMPLES,
            }
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "ok": True,
            "solvers": SUPPORTED_SOLVERS,
            "ortools_version": ortools.__version__,
        }

    @app.get("/llms.txt", response_class=PlainTextResponse)
    async def llms_txt() -> str:
        return _build_llms_txt()

    def _register_rest_route(spec: ToolSpec) -> None:
        async def _endpoint(request: Request) -> JSONResponse:
            try:
                body = await request.json()
            except Exception:
                return JSONResponse(
                    status_code=400,
                    content={"error": "invalid_json", "message": "Request body must be valid JSON."},
                )
            try:
                parsed = spec.request_model.model_validate(body)
            except ValidationError as exc:
                return JSONResponse(
                    status_code=422,
                    content={"error": "validation_error", "details": json.loads(exc.json())},
                )

            outcome = await active_charge(spec.event_name)
            if outcome.limit_reached is True:
                return JSONResponse(
                    status_code=402,
                    content={
                        "error": "charge_limit_reached",
                        "event": spec.event_name,
                        "message": f"Pay-per-event charge limit reached for '{spec.event_name}'.",
                    },
                )

            try:
                result = await anyio.to_thread.run_sync(spec.solver_fn, parsed)
            except ValueError as exc:
                return JSONResponse(
                    status_code=422,
                    content={"error": "solver_input_error", "message": str(exc)},
                )
            except Exception:
                logger.exception("Solver %s failed unexpectedly", spec.name)
                return JSONResponse(
                    status_code=500,
                    content={"error": "solver_error", "message": "Internal solver error."},
                )

            return JSONResponse(content=result.model_dump())

        app.add_api_route(spec.rest_path, _endpoint, methods=["POST"], name=spec.name)

    for tool_spec in TOOLS:
        _register_rest_route(tool_spec)

    @app.get("/mcp")
    async def mcp_get() -> JSONResponse:
        return JSONResponse(
            status_code=405,
            content={"error": "method_not_allowed", "message": "Use POST /mcp for stateless Streamable HTTP JSON-RPC 2.0 requests."},
            headers={"Allow": "POST, DELETE"},
        )

    @app.delete("/mcp")
    async def mcp_delete() -> Response:
        return Response(status_code=204)

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content=_jsonrpc_error(None, -32700, "Parse error: invalid JSON"),
            )

        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            req_id = payload.get("id") if isinstance(payload, dict) else None
            return JSONResponse(
                status_code=400,
                content=_jsonrpc_error(req_id, -32600, "Invalid Request: expected JSON-RPC 2.0 object"),
            )

        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params") or {}

        if not isinstance(method, str):
            return JSONResponse(
                status_code=400,
                content=_jsonrpc_error(req_id, -32600, "Invalid Request: missing method"),
            )

        # Notifications have no id
        if method == "notifications/initialized" or (req_id is None and method.startswith("notifications/")):
            return Response(status_code=202)

        if method == "ping":
            return JSONResponse(content=_jsonrpc_result(req_id, {}))

        if method == "initialize":
            client_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = client_proto if isinstance(client_proto, str) and client_proto else MCP_PROTOCOL_VERSION
            return JSONResponse(
                content=_jsonrpc_result(
                    req_id,
                    {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": "or-tools-optimizer",
                            "version": __version__,
                        },
                        "instructions": (
                            "Deterministic mathematical optimization powered by Google OR-Tools "
                            "(3D bin packing, multi-supplier PO split, shift rostering, CVRPTW). "
                            "Call tools/list for exact schemas."
                        ),
                    },
                )
            )

        if method == "tools/list":
            tools_out = [
                {
                    "name": t.name,
                    "title": t.title,
                    "description": t.description,
                    "inputSchema": t.request_model.model_json_schema(),
                }
                for t in TOOLS
            ]
            return JSONResponse(content=_jsonrpc_result(req_id, {"tools": tools_out}))

        if method == "tools/call":
            if not isinstance(params, dict):
                return JSONResponse(
                    content=_jsonrpc_error(req_id, -32602, "Invalid params: expected object")
                )
            tool_name = params.get("name")
            arguments = params.get("arguments")
            if not isinstance(tool_name, str) or tool_name not in TOOL_BY_NAME:
                return JSONResponse(
                    content=_jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
                )
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return JSONResponse(
                    content=_jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")
                )

            spec = TOOL_BY_NAME[tool_name]
            try:
                parsed = spec.request_model.model_validate(arguments)
            except ValidationError as exc:
                return JSONResponse(
                    content=_jsonrpc_result(
                        req_id,
                        {
                            "isError": True,
                            "content": [
                                {
                                    "type": "text",
                                    "text": f"Validation error for {tool_name}: {json.dumps(exc.errors(), default=str)}",
                                }
                            ],
                        },
                    )
                )

            outcome = await active_charge(spec.event_name)
            if outcome.limit_reached is True:
                return JSONResponse(
                    content=_jsonrpc_result(
                        req_id,
                        {
                            "isError": True,
                            "content": [
                                {
                                    "type": "text",
                                    "text": f"Pay-per-event charge limit reached for '{spec.event_name}'.",
                                }
                            ],
                        },
                    )
                )

            try:
                result = await anyio.to_thread.run_sync(spec.solver_fn, parsed)
                data = result.model_dump()
            except ValueError as exc:
                return JSONResponse(
                    content=_jsonrpc_result(
                        req_id,
                        {
                            "isError": True,
                            "content": [{"type": "text", "text": f"Input error: {exc}"}],
                        },
                    )
                )
            except Exception:
                logger.exception("MCP tool %s failed unexpectedly", spec.name)
                return JSONResponse(
                    content=_jsonrpc_error(req_id, -32603, "Internal solver error")
                )

            summary = _summarize_result(spec.name, data)
            return JSONResponse(
                content=_jsonrpc_result(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": summary},
                            {"type": "text", "text": json.dumps(data)},
                        ],
                        "structuredContent": data,
                        "isError": False,
                    },
                )
            )

        return JSONResponse(
            content=_jsonrpc_error(req_id, -32601, f"Method not found: {method}")
        )

    return app


app = create_app()
