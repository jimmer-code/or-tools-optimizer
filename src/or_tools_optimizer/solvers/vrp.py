"""Solver 4: Capacitated Vehicle Routing Problem with Time Windows (CVRPTW) via OR-Tools."""

from __future__ import annotations

import math
import time
from decimal import Decimal
from typing import Any

from ortools.constraint_solver import pywrapcp, routing_enums_pb2
from pydantic import Field, model_validator

from ..schemas import (
    DEFAULT_TIME_LIMIT_SECONDS,
    MAX_TIME_LIMIT_SECONDS,
    MIN_TIME_LIMIT_SECONDS,
    SolveStatus,
    SolverBaseResponse,
    StrictModel,
    choose_exact_scale,
    elapsed_ms,
    ensure_finite,
    to_scaled_int,
)
from ..verify_vrp import verify_vrp

MAX_STOPS = 100
MAX_VEHICLES = 30
EARTH_RADIUS_KM = 6371.0088
DEFAULT_ROAD_FACTOR = 1.25
DEFAULT_AVG_SPEED_KMH = 30.0

_ROUTING_STATUS_NAMES = {
    v.number: k for k, v in routing_enums_pb2.RoutingSearchStatus.DESCRIPTOR.enum_values_by_name.items()
}
_ROUTING_OPTIMAL = routing_enums_pb2.RoutingSearchStatus.ROUTING_OPTIMAL
_ROUTING_SUCCESS = routing_enums_pb2.RoutingSearchStatus.ROUTING_SUCCESS
_ROUTING_PARTIAL = (
    routing_enums_pb2.RoutingSearchStatus.ROUTING_PARTIAL_SUCCESS_LOCAL_OPTIMUM_NOT_REACHED
)
_ROUTING_INVALID = routing_enums_pb2.RoutingSearchStatus.ROUTING_INVALID


class DepotSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    time_window: tuple[float, float] | None = None

    @model_validator(mode="after")
    def validate_depot(self) -> DepotSpec:
        ensure_finite(self.lat, "depot.lat")
        ensure_finite(self.lon, "depot.lon")
        if self.time_window is not None:
            s, e = self.time_window
            ensure_finite(s, "depot.time_window[0]")
            ensure_finite(e, "depot.time_window[1]")
            if s < 0 or e < s:
                raise ValueError(f"Depot time_window [{s}, {e}] must satisfy 0 <= start <= end")
        return self


class StopSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    demand: float = Field(..., ge=0)
    service_minutes: float = Field(default=0.0, ge=0, le=1440)
    time_window: tuple[float, float] | None = None

    @model_validator(mode="after")
    def validate_stop(self) -> StopSpec:
        ensure_finite(self.lat, f"stop[{self.id}].lat")
        ensure_finite(self.lon, f"stop[{self.id}].lon")
        ensure_finite(self.demand, f"stop[{self.id}].demand")
        ensure_finite(self.service_minutes, f"stop[{self.id}].service_minutes")
        if self.time_window is not None:
            s, e = self.time_window
            ensure_finite(s, f"stop[{self.id}].time_window[0]")
            ensure_finite(e, f"stop[{self.id}].time_window[1]")
            if s < 0 or e < s:
                raise ValueError(f"Stop '{self.id}' time_window [{s}, {e}] must satisfy 0 <= start <= end")
        return self


class VehicleSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    capacity: float = Field(..., gt=0)
    max_distance_km: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_vehicle(self) -> VehicleSpec:
        ensure_finite(self.capacity, f"vehicle[{self.id}].capacity")
        if self.max_distance_km is not None:
            ensure_finite(self.max_distance_km, f"vehicle[{self.id}].max_distance_km")
        return self


class VRPRequest(StrictModel):
    depot: DepotSpec
    stops: list[StopSpec] = Field(..., min_length=1, max_length=MAX_STOPS)
    vehicles: list[VehicleSpec] = Field(..., min_length=1, max_length=MAX_VEHICLES)
    distance_matrix_km: list[list[float]] | None = None
    avg_speed_kmh: float = Field(default=DEFAULT_AVG_SPEED_KMH, gt=0, le=150)
    road_factor: float = Field(default=DEFAULT_ROAD_FACTOR, ge=1.0, le=3.0)
    time_limit_seconds: float = Field(
        default=DEFAULT_TIME_LIMIT_SECONDS,
        ge=MIN_TIME_LIMIT_SECONDS,
        le=MAX_TIME_LIMIT_SECONDS,
    )

    @model_validator(mode="after")
    def validate_request(self) -> VRPRequest:
        ensure_finite(self.avg_speed_kmh, "avg_speed_kmh")
        ensure_finite(self.road_factor, "road_factor")
        ensure_finite(self.time_limit_seconds, "time_limit_seconds")

        seen_nodes: set[str] = {self.depot.id}
        for st in self.stops:
            if st.id in seen_nodes:
                raise ValueError(f"Duplicate node id (depot or stop): {st.id}")
            seen_nodes.add(st.id)

        seen_vehicles: set[str] = set()
        for v in self.vehicles:
            if v.id in seen_vehicles:
                raise ValueError(f"Duplicate vehicle id: {v.id}")
            seen_vehicles.add(v.id)

        expected_n = 1 + len(self.stops)
        if self.distance_matrix_km is not None:
            if len(self.distance_matrix_km) != expected_n:
                raise ValueError(
                    f"distance_matrix_km must have {expected_n} rows (1 depot + {len(self.stops)} stops), "
                    f"got {len(self.distance_matrix_km)}"
                )
            for r_idx, row in enumerate(self.distance_matrix_km):
                if len(row) != expected_n:
                    raise ValueError(
                        f"distance_matrix_km row {r_idx} must have length {expected_n}, got {len(row)}"
                    )
                for c_idx, val in enumerate(row):
                    ensure_finite(val, f"distance_matrix_km[{r_idx}][{c_idx}]")
                    if val < 0:
                        raise ValueError(
                            f"distance_matrix_km[{r_idx}][{c_idx}] cannot be negative ({val})"
                        )
        return self


class RouteStopVisit(StrictModel):
    node_id: str
    is_depot: bool
    arrival_minutes: int
    departure_minutes: int
    wait_minutes: int = 0
    service_minutes: int = 0
    demand: float = 0.0
    cumulative_load: float = 0.0
    distance_from_prev_km: float = 0.0


class VehicleRoute(StrictModel):
    vehicle_id: str
    stops: list[RouteStopVisit]
    visited_stop_count: int
    total_demand: float
    capacity: float
    load_utilization_pct: float
    distance_km: float
    max_distance_km: float | None = None
    start_minutes: int
    end_minutes: int


class DroppedStop(StrictModel):
    stop_id: str
    demand: float
    reason: str


class VRPResponse(SolverBaseResponse):
    routes: list[VehicleRoute] = Field(default_factory=list)
    total_fleet_distance_km: float = 0.0
    total_stops_visited: int = 0
    total_stops_requested: int = 0
    dropped_stops: list[DroppedStop] = Field(default_factory=list)
    distance_source: str = "haversine_x_1.25"
    avg_speed_kmh: float = DEFAULT_AVG_SPEED_KMH


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _diagnose_dropped_stop(
    node: int,
    stop: StopSpec,
    vehicles: list[VehicleSpec],
    dist_m: list[list[int]],
    travel_min: list[list[int]],
    service_min: list[int],
    tw_windows: list[tuple[int, int]],
    depot_start: int,
    depot_end: int,
) -> str:
    if all(stop.demand > v.capacity for v in vehicles):
        return "exceeds_all_vehicle_capacities"
    round_trip_m = dist_m[0][node] + dist_m[node][0]
    eligible_dist = [
        v for v in vehicles if v.max_distance_km is None or round_trip_m <= v.max_distance_km * 1000
    ]
    if not eligible_dist:
        return "exceeds_vehicle_max_distance"
    s_tw_start, s_tw_end = tw_windows[node]
    earliest_arr = depot_start + travel_min[0][node]
    if earliest_arr > s_tw_end:
        return "unreachable_before_time_window_end"
    earliest_return = max(earliest_arr, s_tw_start) + service_min[node] + travel_min[node][0]
    if earliest_return > depot_end:
        return "cannot_return_before_depot_close"
    return "capacity_or_time_window_conflict"


def optimize_vrp(request: VRPRequest | dict[str, Any]) -> VRPResponse:
    """Solve CVRPTW with OR-Tools RoutingModel (pywrapcp + routing_enums_pb2)."""
    start_ns = time.perf_counter_ns()
    req = request if isinstance(request, VRPRequest) else VRPRequest.model_validate(request)

    result = _solve(req, start_ns)
    result.verification = verify_vrp(req, result)
    return result


def _solve(req: VRPRequest, start_ns: int) -> VRPResponse:
    nodes: list[tuple[float, float]] = [(req.depot.lat, req.depot.lon)] + [
        (s.lat, s.lon) for s in req.stops
    ]
    num_nodes = len(nodes)
    num_vehicles = len(req.vehicles)

    # Distance matrix in integer meters
    if req.distance_matrix_km is not None:
        dist_km = req.distance_matrix_km
        dist_source = "custom_matrix"
    else:
        dist_km = [
            [
                0.0
                if i == j
                else _haversine_km(nodes[i][0], nodes[i][1], nodes[j][0], nodes[j][1])
                * req.road_factor
                for j in range(num_nodes)
            ]
            for i in range(num_nodes)
        ]
        dist_source = f"haversine_x_{req.road_factor}"

    dist_m = [
        [0 if i == j else max(0, int(round(dist_km[i][j] * 1000.0))) for j in range(num_nodes)]
        for i in range(num_nodes)
    ]
    travel_min = [
        [
            0
            if i == j or dist_m[i][j] == 0
            else max(1, int(math.ceil((dist_m[i][j] / 1000.0) / req.avg_speed_kmh * 60.0)))
            for j in range(num_nodes)
        ]
        for i in range(num_nodes)
    ]
    service_min = [0] + [int(math.ceil(s.service_minutes)) for s in req.stops]

    # Exact demand/capacity integer scaling (ceil demands, floor capacities)
    qty_vals = [s.demand for s in req.stops] + [v.capacity for v in req.vehicles]
    cap_scale, cap_exact = choose_exact_scale(qty_vals, min_scale=1, max_scaled_value=10_000_000)
    demands_int = [0] + [
        to_scaled_int(s.demand, cap_scale, "exact" if cap_exact else "ceil") for s in req.stops
    ]
    vehicle_caps_int = [
        to_scaled_int(v.capacity, cap_scale, "exact" if cap_exact else "floor") for v in req.vehicles
    ]

    # Time windows (integer minutes, strictly inside provided float windows)
    max_stop_tw = max((s.time_window[1] for s in req.stops if s.time_window is not None), default=0.0)
    max_travel_bound = sum(max(row) for row in travel_min) + sum(service_min)
    default_horizon = int(math.ceil(max(1440.0, max_stop_tw + max_travel_bound + 120.0)))

    if req.depot.time_window is not None:
        depot_start = int(math.ceil(req.depot.time_window[0]))
        depot_end = int(math.floor(req.depot.time_window[1]))
        if depot_start > depot_end:
            raise ValueError("Depot time_window collapsed after integer minute rounding")
    else:
        depot_start = 0
        depot_end = default_horizon

    tw_windows: list[tuple[int, int]] = [(depot_start, depot_end)]
    for s in req.stops:
        if s.time_window is not None:
            ws = int(math.ceil(s.time_window[0]))
            we = int(math.floor(s.time_window[1]))
            if ws > we:
                raise ValueError(f"Stop '{s.id}' time_window collapsed after integer minute rounding")
            tw_windows.append((ws, we))
        else:
            tw_windows.append((depot_start, depot_end))

    # Build OR-Tools RoutingModel
    manager = pywrapcp.RoutingIndexManager(num_nodes, num_vehicles, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distance_callback(from_index: int, to_index: int) -> int:
        return dist_m[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    transit_cb_idx = routing.RegisterTransitCallback(distance_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_cb_idx)

    # Capacity dimension
    def demand_callback(from_index: int) -> int:
        return demands_int[manager.IndexToNode(from_index)]

    demand_cb_idx = routing.RegisterUnaryTransitCallback(demand_callback)
    routing.AddDimensionWithVehicleCapacity(
        demand_cb_idx,
        0,
        vehicle_caps_int,
        True,
        "Capacity",
    )

    # Distance dimension if any vehicle has max_distance_km
    has_max_dist = any(v.max_distance_km is not None for v in req.vehicles)
    sum_row_max_m = sum(max(row) for row in dist_m)
    if has_max_dist:
        unlimited_bound = max(1_000_000, sum_row_max_m * 2 + 10_000)
        vehicle_max_dist_m = [
            int(math.floor(v.max_distance_km * 1000.0))
            if v.max_distance_km is not None
            else unlimited_bound
            for v in req.vehicles
        ]
        routing.AddDimensionWithVehicleCapacity(
            transit_cb_idx,
            0,
            vehicle_max_dist_m,
            True,
            "Distance",
        )

    # Time dimension (service time at origin + travel time)
    def time_callback(from_index: int, to_index: int) -> int:
        fn = manager.IndexToNode(from_index)
        tn = manager.IndexToNode(to_index)
        return service_min[fn] + travel_min[fn][tn]

    time_cb_idx = routing.RegisterTransitCallback(time_callback)
    horizon_span = max(depot_end, max(w[1] for w in tw_windows), 1)
    routing.AddDimension(
        time_cb_idx,
        horizon_span,  # allow waiting at stops
        horizon_span,
        False,  # allow departure within depot window
        "Time",
    )
    time_dim = routing.GetDimensionOrDie("Time")

    for node in range(1, num_nodes):
        idx = manager.NodeToIndex(node)
        ws, we = tw_windows[node]
        # Clamp strictly to feasible range; if outside depot horizon it will be dropped cleanly via disjunction
        if ws > depot_end or we < depot_start:
            # Force impossible window by keeping its exact range
            time_dim.CumulVar(idx).SetRange(ws, we)
        else:
            time_dim.CumulVar(idx).SetRange(ws, we)

    for v_idx in range(num_vehicles):
        start_idx = routing.Start(v_idx)
        end_idx = routing.End(v_idx)
        time_dim.CumulVar(start_idx).SetRange(depot_start, depot_end)
        time_dim.CumulVar(end_idx).SetRange(depot_start, depot_end)
        routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(start_idx))
        routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(end_idx))

    # Disjunctions to allow dropping infeasible stops cleanly with a huge penalty
    max_safe_penalty = 10**14 // max(len(req.stops), 1)
    drop_penalty = min(max_safe_penalty, max(10_000_000, sum_row_max_m * 10 + 1))
    for node in range(1, num_nodes):
        routing.AddDisjunction([manager.NodeToIndex(node)], drop_penalty)

    search_params = pywrapcp.DefaultRoutingSearchParameters()
    search_params.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )
    search_params.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    search_params.time_limit.FromMilliseconds(max(100, int(req.time_limit_seconds * 1000)))

    solution = routing.SolveWithParameters(search_params)
    r_status = routing.status()

    if r_status == _ROUTING_INVALID:
        return VRPResponse(
            status="MODEL_INVALID",
            solve_time_ms=elapsed_ms(start_ns),
            total_stops_requested=len(req.stops),
            distance_source=dist_source,
            avg_speed_kmh=req.avg_speed_kmh,
            message="OR-Tools reported ROUTING_INVALID",
        )

    if solution is None:
        dropped = [
            DroppedStop(
                stop_id=st.id,
                demand=st.demand,
                reason=_diagnose_dropped_stop(
                    idx + 1, st, req.vehicles, dist_m, travel_min, service_min, tw_windows, depot_start, depot_end
                ),
            )
            for idx, st in enumerate(req.stops)
        ]
        return VRPResponse(
            status="INFEASIBLE",
            solve_time_ms=elapsed_ms(start_ns),
            total_stops_requested=len(req.stops),
            dropped_stops=dropped,
            distance_source=dist_source,
            avg_speed_kmh=req.avg_speed_kmh,
            message=f"No feasible routes found (status={_ROUTING_STATUS_NAMES.get(r_status, r_status)}).",
        )

    visited_nodes: set[int] = set()
    routes: list[VehicleRoute] = []
    total_fleet_m = 0

    for v_idx, v in enumerate(req.vehicles):
        idx = routing.Start(v_idx)
        route_nodes: list[int] = []
        route_indices: list[int] = []
        while not routing.IsEnd(idx):
            route_nodes.append(manager.IndexToNode(idx))
            route_indices.append(idx)
            idx = solution.Value(routing.NextVar(idx))
        route_nodes.append(manager.IndexToNode(idx))
        route_indices.append(idx)

        # Skip unused vehicles
        if len(route_nodes) <= 2:
            continue

        visits: list[RouteStopVisit] = []
        cum_load = Decimal("0")
        route_dist_m = 0
        prev_dep = int(solution.Min(time_dim.CumulVar(route_indices[0])))
        prev_node = 0

        for pos, (node, r_idx) in enumerate(zip(route_nodes, route_indices)):
            if pos == 0:
                start_min = int(solution.Min(time_dim.CumulVar(r_idx)))
                visits.append(
                    RouteStopVisit(
                        node_id=req.depot.id,
                        is_depot=True,
                        arrival_minutes=start_min,
                        departure_minutes=start_min,
                        wait_minutes=0,
                        service_minutes=0,
                        demand=0.0,
                        cumulative_load=0.0,
                        distance_from_prev_km=0.0,
                    )
                )
                prev_dep = start_min
                prev_node = node
                continue

            leg_m = dist_m[prev_node][node]
            route_dist_m += leg_m
            physical_arr = prev_dep + travel_min[prev_node][node]
            sched_arr = int(solution.Min(time_dim.CumulVar(r_idx)))
            wait_m = max(0, sched_arr - physical_arr)
            svc_m = service_min[node]
            dep_min = sched_arr + svc_m

            if node == 0:
                visits.append(
                    RouteStopVisit(
                        node_id=req.depot.id,
                        is_depot=True,
                        arrival_minutes=sched_arr,
                        departure_minutes=sched_arr,
                        wait_minutes=wait_m,
                        service_minutes=0,
                        demand=0.0,
                        cumulative_load=float(cum_load),
                        distance_from_prev_km=round(leg_m / 1000.0, 3),
                    )
                )
            else:
                stop_spec = req.stops[node - 1]
                visited_nodes.add(node)
                cum_load += Decimal(str(stop_spec.demand))
                visits.append(
                    RouteStopVisit(
                        node_id=stop_spec.id,
                        is_depot=False,
                        arrival_minutes=sched_arr,
                        departure_minutes=dep_min,
                        wait_minutes=wait_m,
                        service_minutes=svc_m,
                        demand=stop_spec.demand,
                        cumulative_load=float(cum_load),
                        distance_from_prev_km=round(leg_m / 1000.0, 3),
                    )
                )

            prev_dep = dep_min
            prev_node = node

        total_fleet_m += route_dist_m
        load_f = float(cum_load)
        routes.append(
            VehicleRoute(
                vehicle_id=v.id,
                stops=visits,
                visited_stop_count=len(route_nodes) - 2,
                total_demand=round(load_f, 6),
                capacity=v.capacity,
                load_utilization_pct=round((load_f / v.capacity) * 100.0, 2),
                distance_km=round(route_dist_m / 1000.0, 3),
                max_distance_km=v.max_distance_km,
                start_minutes=visits[0].departure_minutes,
                end_minutes=visits[-1].arrival_minutes,
            )
        )

    dropped_stops: list[DroppedStop] = []
    for s_idx, st in enumerate(req.stops):
        node = s_idx + 1
        if node not in visited_nodes:
            dropped_stops.append(
                DroppedStop(
                    stop_id=st.id,
                    demand=st.demand,
                    reason=_diagnose_dropped_stop(
                        node, st, req.vehicles, dist_m, travel_min, service_min, tw_windows, depot_start, depot_end
                    ),
                )
            )

    total_fleet_km = round(total_fleet_m / 1000.0, 3)
    if len(visited_nodes) == 0 and len(req.stops) > 0:
        status_str: SolveStatus = "INFEASIBLE"
        msg: str | None = "All stops were dropped because no vehicle could feasibly serve them."
    elif r_status == _ROUTING_OPTIMAL and not dropped_stops:
        status_str = "OPTIMAL"
        msg = None
    elif r_status in (_ROUTING_SUCCESS, _ROUTING_PARTIAL, _ROUTING_OPTIMAL):
        status_str = "FEASIBLE"
        msg = (
            f"{len(dropped_stops)} stop(s) could not be served within fleet constraints."
            if dropped_stops
            else None
        )
    else:
        status_str = "INFEASIBLE"
        msg = f"Unexpected solver status: {_ROUTING_STATUS_NAMES.get(r_status, r_status)}"

    return VRPResponse(
        status=status_str,
        solve_time_ms=elapsed_ms(start_ns),
        objective_value=total_fleet_km if routes else None,
        routes=routes,
        total_fleet_distance_km=total_fleet_km,
        total_stops_visited=len(visited_nodes),
        total_stops_requested=len(req.stops),
        dropped_stops=dropped_stops,
        distance_source=dist_source,
        avg_speed_kmh=req.avg_speed_kmh,
        message=msg,
    )
