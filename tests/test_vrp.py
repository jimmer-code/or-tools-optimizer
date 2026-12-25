"""Routing & time-window invariant tests for Solver 4 (CVRPTW)."""

from __future__ import annotations

import math
from decimal import Decimal

import pytest
from pydantic import ValidationError

from or_tools_optimizer.solvers.vrp import VRPRequest, VRPResponse, optimize_vrp


def assert_valid_vrp(req_dict: dict, res: VRPResponse, *, expect_all: bool = True) -> None:
    depot = req_dict["depot"]
    stops = {s["id"]: s for s in req_dict["stops"]}
    vehicles = {v["id"]: v for v in req_dict["vehicles"]}
    d_tw = depot.get("time_window")

    visited = []
    fleet_dist = Decimal("0")

    for route in res.routes:
        v = vehicles[route.vehicle_id]
        assert route.stops[0].is_depot and route.stops[0].node_id == depot["id"]
        assert route.stops[-1].is_depot and route.stops[-1].node_id == depot["id"]
        if d_tw is not None:
            assert math.ceil(d_tw[0]) <= route.start_minutes <= math.floor(d_tw[1])
            assert math.ceil(d_tw[0]) <= route.end_minutes <= math.floor(d_tw[1])

        load = Decimal("0")
        dist_sum = Decimal("0")
        prev_dep = route.stops[0].departure_minutes

        for visit in route.stops[1:]:
            dist_sum += Decimal(str(visit.distance_from_prev_km))
            assert visit.arrival_minutes >= prev_dep, "Time moved backward along route"
            if visit.is_depot:
                if d_tw is not None:
                    assert math.ceil(d_tw[0]) <= visit.arrival_minutes <= math.floor(d_tw[1])
            else:
                st = stops[visit.node_id]
                visited.append(visit.node_id)
                load += Decimal(str(st["demand"]))
                assert visit.departure_minutes == visit.arrival_minutes + math.ceil(st.get("service_minutes", 0))
                s_tw = st.get("time_window")
                if s_tw is not None:
                    assert math.ceil(s_tw[0]) <= visit.arrival_minutes <= math.floor(s_tw[1]), (
                        f"Stop {visit.node_id} window violated: {visit.arrival_minutes} not in {s_tw}"
                    )
            prev_dep = visit.departure_minutes

        assert load <= Decimal(str(v["capacity"])), f"Vehicle {v['id']} overweight: {load} > {v['capacity']}"
        assert abs(dist_sum - Decimal(str(route.distance_km))) <= Decimal("0.01")
        if v.get("max_distance_km") is not None:
            assert route.distance_km <= v["max_distance_km"] + 0.001
        fleet_dist += Decimal(str(route.distance_km))

    assert len(visited) == len(set(visited)), "Stop visited more than once"
    dropped_ids = [d.stop_id for d in res.dropped_stops]
    assert set(visited).isdisjoint(dropped_ids)
    assert set(visited) | set(dropped_ids) == set(stops)
    assert abs(fleet_dist - Decimal(str(res.total_fleet_distance_km))) <= Decimal("0.01")

    if expect_all:
        assert res.dropped_stops == []
        assert res.total_stops_visited == len(stops)


def test_haversine_cvrptw_all_stops_visited() -> None:
    payload = {
        "depot": {"id": "depot", "lat": 37.7749, "lon": -122.4194, "time_window": [480, 1080]},
        "stops": [
            {"id": "s1", "lat": 37.7849, "lon": -122.4094, "demand": 4, "service_minutes": 10, "time_window": [500, 660]},
            {"id": "s2", "lat": 37.7649, "lon": -122.4294, "demand": 6, "service_minutes": 15, "time_window": [540, 720]},
            {"id": "s3", "lat": 37.7599, "lon": -122.4044, "demand": 5, "service_minutes": 10, "time_window": [600, 840]},
            {"id": "s4", "lat": 37.7900, "lon": -122.4300, "demand": 3, "service_minutes": 10, "time_window": [500, 900]},
        ],
        "vehicles": [
            {"id": "v1", "capacity": 10},
            {"id": "v2", "capacity": 10},
        ],
        "time_limit_seconds": 1.0,
    }
    res = optimize_vrp(payload)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.distance_source == "haversine_x_1.25"
    assert_valid_vrp(payload, res, expect_all=True)


def test_custom_distance_matrix_and_time_window_order() -> None:
    # Stop s2 is farther away (10km) but has an earlier window than s1 (2km)
    payload = {
        "depot": {"id": "d0", "lat": 0.0, "lon": 0.0, "time_window": [0, 300]},
        "stops": [
            {"id": "s1", "lat": 0.0, "lon": 0.1, "demand": 2, "service_minutes": 10, "time_window": [100, 150]},
            {"id": "s2", "lat": 0.0, "lon": 0.2, "demand": 2, "service_minutes": 10, "time_window": [20, 40]},
        ],
        "vehicles": [{"id": "v1", "capacity": 10}],
        "distance_matrix_km": [
            [0.0, 2.0, 10.0],
            [2.0, 0.0, 8.0],
            [10.0, 8.0, 0.0],
        ],
        "avg_speed_kmh": 30.0,
        "time_limit_seconds": 1.0,
    }
    res = optimize_vrp(payload)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.distance_source == "custom_matrix"
    assert_valid_vrp(payload, res, expect_all=True)
    seq = [v.node_id for v in res.routes[0].stops]
    assert seq == ["d0", "s2", "s1", "d0"]
    assert res.total_fleet_distance_km == 20.0


def test_dropped_stops_and_max_distance_split() -> None:
    payload = {
        "depot": {"id": "d0", "lat": 0.0, "lon": 0.0, "time_window": [0, 300]},
        "stops": [
            {"id": "ok-1", "lat": 0.0, "lon": 0.01, "demand": 5, "service_minutes": 5},
            {"id": "too-heavy", "lat": 0.0, "lon": 0.02, "demand": 50, "service_minutes": 5},
            {"id": "too-late", "lat": 0.0, "lon": 0.03, "demand": 2, "service_minutes": 5, "time_window": [0, 1]},
        ],
        "vehicles": [{"id": "v1", "capacity": 10, "max_distance_km": 100}],
        "distance_matrix_km": [
            [0.0, 2.0, 2.0, 5.0],
            [2.0, 0.0, 2.0, 5.0],
            [2.0, 2.0, 0.0, 5.0],
            [5.0, 5.0, 5.0, 0.0],
        ],
        "time_limit_seconds": 1.0,
    }
    res = optimize_vrp(payload)
    assert res.status == "FEASIBLE"
    assert_valid_vrp(payload, res, expect_all=False)
    reasons = {d.stop_id: d.reason for d in res.dropped_stops}
    assert reasons["too-heavy"] == "exceeds_all_vehicle_capacities"
    assert reasons["too-late"] == "unreachable_before_time_window_end"

    # Max distance forces using 2 vehicles
    dist_payload = {
        "depot": {"id": "d0", "lat": 0.0, "lon": 0.0},
        "stops": [
            {"id": "a", "lat": 0.0, "lon": 0.1, "demand": 1},
            {"id": "b", "lat": 0.0, "lon": 0.2, "demand": 1},
        ],
        "vehicles": [
            {"id": "v1", "capacity": 10, "max_distance_km": 12.0},
            {"id": "v2", "capacity": 10, "max_distance_km": 12.0},
        ],
        "distance_matrix_km": [
            [0.0, 5.0, 5.0],
            [5.0, 0.0, 10.0],
            [5.0, 10.0, 0.0],
        ],
        "time_limit_seconds": 1.0,
    }
    r_dist = optimize_vrp(dist_payload)
    assert r_dist.status in ("OPTIMAL", "FEASIBLE")
    assert len(r_dist.routes) == 2
    assert_valid_vrp(dist_payload, r_dist, expect_all=True)


def test_all_stops_infeasible_returns_infeasible() -> None:
    payload = {
        "depot": {"id": "d0", "lat": 0.0, "lon": 0.0},
        "stops": [{"id": "giant", "lat": 0.0, "lon": 0.1, "demand": 999}],
        "vehicles": [{"id": "v1", "capacity": 10}],
        "time_limit_seconds": 0.5,
    }
    res = optimize_vrp(payload)
    assert res.status == "INFEASIBLE"
    assert res.total_stops_visited == 0
    assert len(res.dropped_stops) == 1


def test_validation_errors() -> None:
    with pytest.raises(ValidationError):
        VRPRequest.model_validate(
            {
                "depot": {"id": "d0", "lat": 0.0, "lon": 0.0},
                "stops": [{"id": "s1", "lat": 0.0, "lon": 0.1, "demand": 1}],
                "vehicles": [{"id": "v1", "capacity": 5}],
                "distance_matrix_km": [[0.0, 1.0]],  # wrong shape
            }
        )
    with pytest.raises(ValidationError):
        VRPRequest.model_validate(
            {
                "depot": {"id": "d0", "lat": 0.0, "lon": 0.0, "time_window": [100, 50]},
                "stops": [{"id": "s1", "lat": 0.0, "lon": 0.1, "demand": 1}],
                "vehicles": [{"id": "v1", "capacity": 5}],
            }
        )
