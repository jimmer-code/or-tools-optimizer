# OR-Tools Optimizer — Deterministic Math, 3D Bin Packing, PO Split, Shift Rostering & VRP (Apify PPE + MCP Server)

Deterministic combinatorial optimization powered by **Google OR-Tools** (Apache 2.0: CP-SAT + `pywrapcp` RoutingModel). Built for AI agents, supply chain teams, 3PL warehouses, cross-border procurement, workforce ops, and last-mile dispatch.

- **Zero web scraping. Zero proxies. Zero brittle selectors.**
- **Zero LLM arithmetic hallucinations.** Every returned placement, allocation, roster, and route is mathematically verified against hard constraints.
- **Dual-Mode Apify Actor:** Runs as a **Batch Actor** (pushing structured JSON to the default dataset) and a **Standby Streamable HTTP MCP + REST Server** (`POST /mcp`, `POST /v1/solve/*`).
- **Pay-Per-Event (PPE) Pricing:** Pay only per executed optimization solve.

---

## Why OR-Tools Instead of Asking an LLM?

LLMs routinely invent overlapping 3D carton coordinates, violate supplier MOQs, forget 11-hour rest rules between overnight shifts, or breach delivery time windows. **OR-Tools Optimizer** exposes Google's industrial constraint-programming and routing engines directly over MCP and REST with strict schema validation, exact integer scaling, and bounded runtimes (default `5.0s`, max `15.0s`).

---

## Included Solvers & Pricing

| Solver | MCP Tool | REST Endpoint | PPE Event | Price (USD) | Engine |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **3D Bin / Carton Packing** | `optimize_bin_packing_3d` | `POST /v1/solve/bin-packing-3d` | `solve-bin-packing-3d` | `$0.02` | CP-SAT |
| **Multi-Supplier PO Split & Customs Cap** | `optimize_po_split` | `POST /v1/solve/po-split` | `solve-po-split` | `$0.015` | CP-SAT |
| **Multi-Constraint Shift Rostering** | `optimize_shift_roster` | `POST /v1/solve/shift-roster` | `solve-shift-roster` | `$0.02` | CP-SAT |
| **Vehicle Routing with Time Windows (CVRPTW)** | `optimize_vrp` | `POST /v1/solve/vrp` | `solve-vrp` | `$0.02` | `pywrapcp` |
| **Batch Actor Startup** | — | — | `apify-actor-start` | `$0.0001` | Apify |

All solvers return a consistent envelope:

```json
{
  "status": "OPTIMAL | FEASIBLE | INFEASIBLE | MODEL_INVALID",
  "solve_time_ms": 18.42,
  "objective_value": 4.1
}
```

---

## Solver Details & Quickstart Payloads

### 1. 3D Bin / Carton Packing (`optimize_bin_packing_3d`)

Packs rectangular SKUs into available container types while strictly enforcing:
- Exact non-overlapping 3D placement via `Decimal`-backed integer scaling (no float overlap bugs)
- Strictly inside `[0, length] x [0, width] x [0, height]`
- Optional 6-axis orthogonal rotations (`allow_rotation`)
- Container `max_weight` capacity
- Minimizes total container cost (tie-breaking by container count and total volume)
- Returns `unpacked_items` with diagnostic reasons and best partial packing when infeasible

```json
{
  "containers": [
    { "id": "carton-s", "length": 30, "width": 20, "height": 15, "max_weight": 8, "cost": 2.4, "max_count": 4 },
    { "id": "carton-m", "length": 45, "width": 30, "height": 25, "max_weight": 18, "cost": 4.1, "max_count": 4 }
  ],
  "items": [
    { "sku": "ESPRESSO-CUP", "length": 18, "width": 14, "height": 12, "weight": 1.8, "quantity": 3, "allow_rotation": true },
    { "sku": "FILTER-PACK", "length": 15, "width": 12, "height": 8, "weight": 0.9, "quantity": 4, "allow_rotation": true }
  ],
  "time_limit_seconds": 5.0
}
```

**Hard size caps:** `<= 20` container types, `<= 30` total container instances, `<= 100` SKUs, `<= 80` total expanded item units, `containers x items <= 1600`.

### 2. Multi-Supplier PO Split & Customs Parcel Cap (`optimize_po_split`)

Minimizes total landed procurement cost (goods + fixed shipping + parcel shipping + over-cap duties) across suppliers:
- Enforces SKU demand fulfillment, per-offer `moq` and `max_qty`, and `max_lead_time_days`
- Handles supplier `fixed_shipping_cost` and `free_shipping_threshold`
- Optional **de minimis / customs parcel splitting** (`customs_parcel_cap_usd`, `parcel_shipping_cost`, `over_cap_duty_rate` — e.g. `$50` Remessa Conforme cap)
- Benchmarks savings against both **cheapest-unit** and **single-supplier** baselines

```json
{
  "demands": [{ "sku": "WIDGET", "quantity": 6 }, { "sku": "GADGET", "quantity": 2 }],
  "suppliers": [
    {
      "id": "sup-a",
      "lead_time_days": 5,
      "fixed_shipping_cost": 12,
      "free_shipping_threshold": 60,
      "offers": [
        { "sku": "WIDGET", "unit_price": 9.5, "moq": 2, "max_qty": 10 },
        { "sku": "GADGET", "unit_price": 24, "moq": 1, "max_qty": 5 }
      ]
    },
    {
      "id": "sup-b",
      "lead_time_days": 3,
      "fixed_shipping_cost": 6,
      "offers": [
        { "sku": "WIDGET", "unit_price": 10.5, "moq": 1, "max_qty": 4 },
        { "sku": "GADGET", "unit_price": 21, "moq": 1, "max_qty": 5 }
      ]
    }
  ],
  "max_lead_time_days": 7,
  "customs_parcel_cap_usd": 50,
  "parcel_shipping_cost": 4.5,
  "over_cap_duty_rate": 0.6
}
```

**Hard size caps:** `<= 100` demand SKUs, `<= 50` suppliers, `<= 1000` offers, `<= 1,000,000` total demand units. Exact discrete parcel slots up to 20 parcels per supplier; larger orders switch transparently to capacity-bound optimization with verified FFD parcel packing (`parcels_mode: "capacity_bound_packed"`).

### 3. Multi-Constraint Employee Shift Rostering (`optimize_shift_roster`)

Schedules qualified staff across day and overnight shifts (`end_hour <= start_hour` wraps cleanly to the next day):
- Guarantees exact required headcount per skill on every shift (max 1 role per employee per shift)
- Respects `unavailable_shifts` and `max_shifts`
- Prevents overlapping shifts and enforces `min_rest_hours` (default `11`) between consecutive shifts
- Optimizes for **`fairness`** (minimizes `max - min` shift spread, tie-breaking by wage cost) or **`cost`** (minimizes total wage cost, tie-breaking by fairness spread)
- Independently verifies coverage and returns schedules both by shift and by employee

```json
{
  "employees": [
    { "id": "emp-1", "skills": ["nurse", "lead"], "max_shifts": 3, "hourly_rate": 45 },
    { "id": "emp-2", "skills": ["nurse"], "max_shifts": 3, "hourly_rate": 38 },
    { "id": "emp-3", "skills": ["nurse", "lead"], "max_shifts": 3, "hourly_rate": 42 }
  ],
  "shifts": [
    { "id": "d1-am", "day": 0, "start_hour": 7, "end_hour": 15, "required_skills": { "nurse": 1, "lead": 1 } },
    { "id": "d1-pm", "day": 0, "start_hour": 15, "end_hour": 23, "required_skills": { "nurse": 1 } },
    { "id": "d2-am", "day": 1, "start_hour": 7, "end_hour": 15, "required_skills": { "nurse": 1, "lead": 1 } }
  ],
  "min_rest_hours": 11,
  "optimize_for": "fairness"
}
```

**Hard size caps:** `<= 100` employees, `<= 120` shifts, `employees x shifts <= 6000`.

### 4. Vehicle Routing with Time Windows / CVRPTW (`optimize_vrp`)

Builds fleet routes using OR-Tools `pywrapcp` (`PATH_CHEAPEST_ARC` + `GUIDED_LOCAL_SEARCH`):
- Accepts a custom `distance_matrix_km` or computes **Haversine x 1.25** road factor automatically
- Enforces vehicle `capacity`, optional `max_distance_km`, depot/stop `time_window` (`[start_min, end_min]`), and `service_minutes`
- Returns ordered route stops with `arrival_minutes`, `departure_minutes`, `wait_minutes`, cumulative load, utilization %, fleet distance km, and `dropped_stops` with diagnostic reasons

```json
{
  "depot": { "id": "depot", "lat": 37.7749, "lon": -122.4194, "time_window": [480, 1080] },
  "stops": [
    { "id": "stop-1", "lat": 37.7849, "lon": -122.4094, "demand": 4, "service_minutes": 10, "time_window": [500, 660] },
    { "id": "stop-2", "lat": 37.7649, "lon": -122.4294, "demand": 6, "service_minutes": 15, "time_window": [540, 720] }
  ],
  "vehicles": [
    { "id": "van-1", "capacity": 10, "max_distance_km": 40 }
  ]
}
```

**Hard size caps:** `<= 100` stops, `<= 30` vehicles.

---

## Connecting via MCP (Streamable HTTP)

Point any MCP client (Claude Desktop, Cursor, Cline, OpenAI Agents SDK, custom agents) to:

```text
POST https://jimmer-intel--or-tools-optimizer.apify.actor/mcp
Authorization: Bearer <APIFY_API_TOKEN>
```

Supports JSON-RPC 2.0 `initialize`, `notifications/initialized`, `ping`, `tools/list`, and `tools/call`.

Other HTTP endpoints:
- `GET /` — Pure JSON service metadata, tool catalog, pricing, and quickstart payloads
- `GET /healthz` — Liveness probe returning supported solvers and installed OR-Tools version
- `GET /llms.txt` — Concise plain-text AI agent discovery spec

---

## Local Development

```bash
uv sync --python 3.12 --extra dev
uv run pytest -q
```

Run the Standby HTTP + MCP server locally:

```bash
uv run uvicorn or_tools_optimizer.app:app --host 127.0.0.1 --port 8080
```

Run Docker locally:

```bash
docker build -t or-tools-optimizer .
docker run --rm -p 8080:8080 -e APIFY_META_ORIGIN=STANDBY or-tools-optimizer
```

---

## License

Apache-2.0 — see [LICENSE](LICENSE). Powered by Google OR-Tools (Apache-2.0).
