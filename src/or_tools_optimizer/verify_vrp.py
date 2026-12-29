"""Replay vehicle routes from the request, including waiting and depot return."""

from __future__ import annotations

import math
from collections import Counter
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from .schemas import Verification

if TYPE_CHECKING:
    from .solvers.vrp import VRPRequest, VRPResponse


def _meters(req: VRPRequest, origin: int, destination: int) -> int:
    if origin == destination:
        return 0
    if req.distance_matrix_km is not None:
        return round(req.distance_matrix_km[origin][destination] * 1000)
    a = req.stops[origin - 1] if origin else req.depot
    b = req.stops[destination - 1] if destination else req.depot
    half_lat = math.radians(b.lat - a.lat) / 2
    half_lon = math.radians(b.lon - a.lon) / 2
    projection = math.cos(math.radians(a.lat)) * math.cos(math.radians(b.lat))
    hav = math.sin(half_lat) ** 2 + projection * math.sin(half_lon) ** 2
    arc = math.asin(min(1.0, math.sqrt(hav)))
    return round(2 * 6371.0088 * arc * req.road_factor * 1000)


def verify_vrp(
    req: VRPRequest | dict[str, Any],
    res: VRPResponse | dict[str, Any],
) -> Verification:
    if isinstance(req, dict) or isinstance(res, dict):
        from .solvers.vrp import VRPRequest, VRPResponse

        req = VRPRequest.model_validate(req)
        res = VRPResponse.model_validate(res)

    if res.status not in ("OPTIMAL", "FEASIBLE"):
        return Verification(checks={"feasible": False}, violations=[f"VRP status {res.status}"])

    vehicles = {v.id: v for v in req.vehicles}
    stops = {s.id: s for s in req.stops}
    indices = {s.id: i for i, s in enumerate(req.stops, 1)}
    indices[req.depot.id] = 0
    source = "custom_matrix" if req.distance_matrix_km is not None else f"haversine_x_{req.road_factor}"
    checks = dict.fromkeys(("routes", "time_windows", "travel", "service", "capacity", "dropped"), True)
    checks["distance"] = res.distance_source == source
    checks["travel"] = res.avg_speed_kmh == req.avg_speed_kmh
    visited = Counter()
    used = set()
    fleet_m = 0
    for route in res.routes:
        vehicle = vehicles.get(route.vehicle_id)
        if vehicle is None or vehicle.id in used or len(route.stops) < 3:
            checks["routes"] = False
            continue
        used.add(vehicle.id)
        checks["routes"] &= (
            route.visited_stop_count == len(route.stops) - 2
            and route.start_minutes == route.stops[0].departure_minutes
            and route.end_minutes == route.stops[-1].arrival_minutes
        )
        previous = 0
        departure = route.start_minutes
        load = Decimal(0)
        distance_m = 0
        for pos, visit in enumerate(route.stops):
            index = indices.get(visit.node_id)
            at_depot = pos in (0, len(route.stops) - 1)
            if index is None or (index == 0) != at_depot or visit.is_depot != at_depot:
                checks["routes"] = False
                break
            leg = _meters(req, previous, index)
            distance_m += leg
            checks["distance"] &= visit.distance_from_prev_km == leg / 1000
            travel = math.ceil(leg / 1000 / req.avg_speed_kmh * 60)
            checks["travel"] &= (
                visit.wait_minutes >= 0 and (pos > 0 or visit.wait_minutes == 0)
                and visit.arrival_minutes == departure + travel + visit.wait_minutes
            )
            if at_depot:
                window = req.depot.time_window
                demand = service = 0
            else:
                stop = stops[visit.node_id]
                visited[stop.id] += 1
                window = stop.time_window
                service = math.ceil(stop.service_minutes)
                demand = stop.demand
                load += Decimal(str(demand))
            checks["time_windows"] &= visit.arrival_minutes >= 0
            if window is not None:
                checks["time_windows"] &= window[0] <= visit.arrival_minutes <= window[1]
            departure = visit.arrival_minutes + service
            checks["service"] &= visit.service_minutes == service and visit.departure_minutes == departure
            checks["capacity"] &= visit.demand == demand and visit.cumulative_load == float(load)
            previous = index

        checks["capacity"] &= (
            load <= Decimal(str(vehicle.capacity)) and route.capacity == vehicle.capacity
            and route.total_demand == round(float(load), 6)
            and route.load_utilization_pct == round(float(load) / vehicle.capacity * 100, 2)
        )
        checks["distance"] &= (
            route.distance_km == distance_m / 1000 and route.max_distance_km == vehicle.max_distance_km
            and (vehicle.max_distance_km is None or distance_m / 1000 <= vehicle.max_distance_km)
        )
        fleet_m += distance_m

    dropped = Counter()
    for item in res.dropped_stops:
        stop = stops.get(item.stop_id)
        checks["dropped"] &= stop is not None and item.demand == stop.demand and bool(item.reason)
        dropped[item.stop_id] += 1
    checks["coverage"] = (
        bool(visited) and visited + dropped == Counter(stops.keys())
        and res.total_stops_requested == len(stops) and res.total_stops_visited == visited.total()
    )
    checks["distance"] &= res.objective_value == res.total_fleet_distance_km == fleet_m / 1000
    checks["feasible"] = True
    violations = [f"VRP check failed: {key}" for key, ok in checks.items() if not ok]
    return Verification(passed=not violations, checks=checks, violations=violations)
