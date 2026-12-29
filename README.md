# OR-Tools Optimizer — 3D Packing, PO Split, Shifts & VRP MCP

> **Deterministic mathematical optimization powered by Google OR-Tools (Apache 2.0: CP-SAT + `pywrapcp` RoutingModel). Built for AI agents, 3PL warehouses, cross-border procurement, workforce ops, and last-mile fleet dispatch.**

- **Zero web scraping. Zero proxies. Zero LLM math hallucinations.** Every placement, PO allocation, shift roster, and vehicle route is mathematically verified against hard constraints.
- **Dual-Mode Apify Actor:** Run as a **Batch Actor** (structured JSON pushed to dataset) or a **Standby Streamable HTTP MCP + REST Server**.
- **Standby MCP Endpoint:** `https://jimmer-intel--or-tools-optimizer.apify.actor/mcp`

---

## Why OR-Tools Instead of Asking an LLM?

LLMs routinely invent overlapping 3D carton coordinates, violate supplier MOQs, forget 11-hour rest rules between overnight shifts, or breach delivery time windows. **OR-Tools Optimizer** exposes Google's industrial constraint-programming and routing solvers directly over MCP and REST with strict schema validation, exact integer scaling, and bounded solve runtimes (default `5.0s`, max `15.0s`).

---

## Included Solvers & Pay-Per-Event Pricing

Apify Store automatically applies plan-level discounts (**Bronze -10%**, **Silver -20%**, **Gold -30%**). The Store sidebar *"from $14.00 / 1,000"* reflects the **Gold-tier (-30%)** rate for the primary event (`solve-bin-packing-3d`); standard Free/Starter accounts are billed at the 100% list price below.

| Solver | MCP Tool | REST Endpoint | PPE Event | Free / Starter (100%) | Per 1,000 (List) | Gold Tier (-30% / 1,000) | Engine |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | :--- |
| **3D Bin / Carton Packing** *(primary)* | `optimize_bin_packing_3d` | `POST /v1/solve/bin-packing-3d` | `solve-bin-packing-3d` | `$0.02` | `$20.00` | `$14.00` | CP-SAT |
| **Multi-Supplier PO Split & Customs Cap** | `optimize_po_split` | `POST /v1/solve/po-split` | `solve-po-split` | `$0.015` | `$15.00` | `$10.50` | CP-SAT |
| **Multi-Constraint Shift Rostering** | `optimize_shift_roster` | `POST /v1/solve/shift-roster` | `solve-shift-roster` | `$0.02` | `$20.00` | `$14.00` | CP-SAT |
| **Vehicle Routing (CVRPTW)** | `optimize_vrp` | `POST /v1/solve/vrp` | `solve-vrp` | `$0.02` | `$20.00` | `$14.00` | `pywrapcp` |
| **Batch Actor Startup** *(platform)* | — | — | `apify-actor-start` | `$0.00005` / GB | — | `$0.00005` / GB | Apify |

---

## Complete End-to-End Example (`optimize_bin_packing_3d`)

### Input

```json
{
  "solver": "bin_packing_3d",
  "payload": {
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
}
```

### Real Verified Solver Output

```json
{
  "status": "OPTIMAL",
  "solve_time_ms": 58.94,
  "objective_value": 4.1,
  "message": null,
  "selected_containers": [
    {
      "container_id": "carton-m",
      "instance_index": 0,
      "length": 45.0,
      "width": 30.0,
      "height": 25.0,
      "max_weight": 18.0,
      "cost": 4.1,
      "volume_utilization_pct": 43.95,
      "weight_utilization_pct": 50.0,
      "total_weight": 9.0,
      "placements": [
        { "sku": "FILTER-PACK",  "x": 0.0,  "y": 0.0,  "z": 0.0,  "dx": 15.0, "dy": 8.0,  "dz": 12.0, "weight": 0.9 },
        { "sku": "ESPRESSO-CUP", "x": 18.0, "y": 0.0,  "z": 0.0,  "dx": 18.0, "dy": 12.0, "dz": 14.0, "weight": 1.8 },
        { "sku": "ESPRESSO-CUP", "x": 0.0,  "y": 14.0, "z": 0.0,  "dx": 18.0, "dy": 14.0, "dz": 12.0, "weight": 1.8 },
        { "sku": "FILTER-PACK",  "x": 18.0, "y": 22.0, "z": 0.0,  "dx": 12.0, "dy": 8.0,  "dz": 15.0, "weight": 0.9 },
        { "sku": "ESPRESSO-CUP", "x": 0.0,  "y": 0.0,  "z": 12.0, "dx": 18.0, "dy": 14.0, "dz": 12.0, "weight": 1.8 },
        { "sku": "FILTER-PACK",  "x": 0.0,  "y": 14.0, "z": 12.0, "dx": 15.0, "dy": 8.0,  "dz": 12.0, "weight": 0.9 },
        { "sku": "FILTER-PACK",  "x": 18.0, "y": 0.0,  "z": 14.0, "dx": 15.0, "dy": 12.0, "dz": 8.0,  "weight": 0.9 }
      ]
    }
  ],
  "total_cost": 4.1,
  "total_containers_used": 1,
  "total_items_packed": 7,
  "total_items_requested": 7,
  "overall_volume_utilization_pct": 43.95,
  "unpacked_items": [],
  "dimension_scale_factor": 1
}
```

---

## Solver Capabilities & Limits

### Interactive playground

Run `uv run uvicorn or_tools_optimizer.app:app` and open [the local playground](http://127.0.0.1:8000/playground). The page calls the four REST endpoints directly. Local scenarios run on selection. In Standby, **Run solver** initiates one billable solve. The editor, charts and 3D canvas use packaged browser assets with no build step or CDN.

Drag the carton or use the arrow keys to rotate it. Select an item to inspect its coordinates, or use the loading slider to step through placements in ascending Z, Y and X order. The vehicle map connects the supplied coordinates in visit order. Travel times use the matrix or road factor from the request.

Every solver returns a `verification` object with `passed`, named boolean `checks` and `violations`. Independent checks replay the reported solution against the request. They certify feasibility only. Partial packing and other non-feasible statuses always have `passed: false`. A feasible VRP can include explicitly accounted-for dropped stops. A parcel above the customs threshold can pass when its duty is correct.

Run `uv sync --extra dev` and `uv run pytest` for the solver and service tests. With the local server running, use `uv run --with playwright playwright install chromium` and `uv run --with playwright python tests/playground_e2e.py` to reproduce the [desktop and mobile screenshots](docs/screenshots/playground-v1/).

### 1. 3D Bin / Carton Packing (`optimize_bin_packing_3d`)
- Exact non-overlapping 3D placement via `Decimal`-backed integer scaling (zero floating-point overlap bugs), optional 6-axis rotations (`allow_rotation`), and `max_weight` capacity.
- Optional item flags default to `false`. `upright_only` permits only a length/width swap when rotation is enabled. `fragile` keeps the full column above the item clear. `require_support` requires the whole footprint to rest on the floor or on coplanar tops in the same container, including multiple supporting items. Set `require_support` at the request level to enforce this for every item. Support requires exact integer scaling, so reduce decimal precision if validation rejects the dimensions.
- Minimizes total container cost (tie-breaking by container count and total volume); returns `unpacked_items` diagnostics when infeasible.
- **Limits:** `<= 20` container types, `<= 30` total container instances, `<= 100` SKUs, `<= 80` expanded units, `containers × items <= 1,600`.

### 2. Multi-Supplier PO Split & Customs Parcel Cap (`optimize_po_split`)
- Minimizes total landed procurement cost (goods + fixed shipping + parcel shipping + over-cap duties) across suppliers with MOQ, `max_qty`, `max_lead_time_days`, and `free_shipping_threshold`.
- Supports **de minimis / customs parcel splitting** (`customs_parcel_cap_usd`, `parcel_shipping_cost`, `over_cap_duty_rate`, e.g. `$50` Remessa Conforme cap) and benchmarks savings against cheapest-unit and single-supplier baselines.
- **Limits:** `<= 100` demand SKUs, `<= 50` suppliers, `<= 1,000` offers, `<= 1,000,000` demand units.

```json
{
  "demands": [{ "sku": "WIDGET", "quantity": 6 }, { "sku": "GADGET", "quantity": 2 }],
  "suppliers": [
    {
      "id": "sup-a", "lead_time_days": 5, "fixed_shipping_cost": 12, "free_shipping_threshold": 60,
      "offers": [
        { "sku": "WIDGET", "unit_price": 9.5, "moq": 2, "max_qty": 10 },
        { "sku": "GADGET", "unit_price": 24, "moq": 1, "max_qty": 5 }
      ]
    },
    {
      "id": "sup-b", "lead_time_days": 3, "fixed_shipping_cost": 6,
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

### 3. Multi-Constraint Employee Shift Rostering (`optimize_shift_roster`)
- Guarantees exact required headcount per skill across day & overnight shifts (`end_hour <= start_hour` wraps cleanly to next day), respects `unavailable_shifts`, `max_shifts`, and `min_rest_hours` (default `11`), and optimizes for `fairness` or `cost`.
- **Limits:** `<= 100` employees, `<= 120` shifts, `employees × shifts <= 6,000`.

### 4. Vehicle Routing with Time Windows / CVRPTW (`optimize_vrp`)
- Uses OR-Tools `pywrapcp` (`PATH_CHEAPEST_ARC` + `GUIDED_LOCAL_SEARCH`), accepts custom `distance_matrix_km` or auto-computes Haversine × 1.25 road distances, and enforces `capacity`, `max_distance_km`, `time_window`, and `service_minutes`.
- **Limits:** `<= 100` stops, `<= 30` vehicles.

---

## Connecting via MCP (Streamable HTTP)

```json
{
  "mcpServers": {
    "or-tools-optimizer": {
      "url": "https://jimmer-intel--or-tools-optimizer.apify.actor/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_APIFY_API_TOKEN"
      }
    }
  }
}
```

**Standby HTTP Routes:**
- `GET /playground` — Interactive solver workbench with editable JSON and copyable MCP and cURL examples
- `POST /mcp` — JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`)
- `POST /v1/solve/<bin-packing-3d|po-split|shift-roster|vrp>` — Direct REST JSON solver endpoints
- `GET /healthz` & `GET /llms.txt` — Liveness probe and agent discovery spec

### Try & Inspect on Glama

[![OR-Tools Optimizer MCP server](https://glama.ai/mcp/servers/jimmer-code/or-tools-optimizer/badges/score.svg)](https://glama.ai/mcp/servers/jimmer-code/or-tools-optimizer)

Explore the server on [Glama MCP](https://glama.ai/mcp/servers/jimmer-code/or-tools-optimizer) to browse its tool schemas, check its quality score, or test calls interactively with [MCP Inspector](https://glama.ai/mcp/inspector).

---

## Related AI Agent & MCP Tools

| Product | What It Solves | Live Links |
| :--- | :--- | :--- |
| **Brazil Trade Intel** | 2026 Brazil cross-border landed cost (Lei 15.502 Remessa Conforme vs. formal import), 27-UF ICMS/DIFAL, marketplace fee cliffs, CEP routing, MDIC Comex Stat & ANVISA checks | [Web & Docs](https://br.acity.me) · [Glama Router](https://glama.ai/router/sellers/brazil-trade-intel) · [Apify](https://apify.com/jimmer_intel/brazil-trade-intel) · [GitHub](https://github.com/jimmer-code/brazil-trade-intel) |
| **Global Macro Brief Intel** | 4×/day structured global macro & geopolitics briefs, 28 IMF PortWatch maritime chokepoints, live economic/earnings calendars & market pulse | [Apify](https://apify.com/jimmer_intel/global-macro-brief-intel) · [Glama Connector](https://glama.ai/mcp/connectors/io.github.jimmer-code/world-intel-actor) · [GitHub](https://github.com/jimmer-code/world-intel-actor) |
| **OR-Tools Optimizer** *(this project)* | Deterministic Google OR-Tools solvers (CP-SAT & RoutingModel) for 3D Bin Packing, multi-supplier PO split, shift rostering & CVRPTW vehicle routing | [Apify](https://apify.com/jimmer_intel/or-tools-optimizer) · [Glama MCP](https://glama.ai/mcp/servers/jimmer-code/or-tools-optimizer) · [GitHub](https://github.com/jimmer-code/or-tools-optimizer) |

---

## License

Apache-2.0. Powered by Google OR-Tools (Apache-2.0).
