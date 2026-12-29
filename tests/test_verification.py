"""Exercise public verification and re-audit modified plans without re-solving."""

import pytest

from or_tools_optimizer.solvers.po_split import optimize_po_split
from or_tools_optimizer.solvers.shift_roster import optimize_shift_roster
from or_tools_optimizer.solvers.vrp import optimize_vrp
from or_tools_optimizer.verify_po_split import verify_po_split
from or_tools_optimizer.verify_shift_roster import verify_shift_roster
from or_tools_optimizer.verify_vrp import verify_vrp


def _order(price=30, rate=0.1):
    return {
        "demands": [{"sku": "item", "quantity": 2}],
        "suppliers": [{
            "id": "source", "lead_time_days": 3, "fixed_shipping_cost": 8,
            "free_shipping_threshold": 60,
            "offers": [{"sku": "item", "unit_price": price, "moq": 2, "max_qty": 2}],
        }],
        "max_lead_time_days": 3,
        "customs_parcel_cap_usd": 50,
        "over_cap_duty_rate": rate,
        "parcel_shipping_cost": 10,
    }


@pytest.mark.parametrize("price, rate, over, duty", [
    (0, 0.25, False, 0), (25, 0, False, 0), (30, 0, True, 0), (30, 0.1, True, 6),
])
def test_customs_threshold_and_gifts(price, rate, over, duty):
    req = _order(price, rate)
    result = optimize_po_split(req)
    assert result.verification.passed
    assert verify_po_split(req, result.model_dump()).passed
    parcel, = result.allocations[0].parcels
    assert parcel.exceeds_cap is over
    assert parcel.duty_cost == duty
    parcel.exceeds_cap = not over
    assert not verify_po_split(req, result).checks["customs_cap"]


def test_po_tampering():
    req = _order()
    result = optimize_po_split(req)
    allocation, = result.allocations
    allocation.items[0].quantity = 1
    allocation.lead_time_days = 0
    allocation.free_shipping_applied = False
    allocation.parcels[0].items[0].sku = "unknown"
    allocation.parcels[0].duty_cost = 0
    result.total_cost = 0
    audit = verify_po_split(req, result)
    assert not audit.passed and audit.violations
    for key in ("moq", "lead_time", "demand", "parcels", "shipping", "duty", "cost"):
        assert not audit.checks[key]
    allocation.items[0].quantity = 3
    assert not verify_po_split(req, result).checks["max_qty"]


def _roster():
    return {
        "employees": [{"id": "n", "skills": ["rn"], "max_shifts": 2, "hourly_rate": 10}],
        "shifts": [
            {"id": "night", "day": "2026-12-31", "start_hour": 22, "end_hour": 6,
             "required_skills": {"rn": 1}},
            {"id": "evening", "day": "2027-01-01", "start_hour": 17, "end_hour": 20,
             "required_skills": {"rn": 1}},
        ],
        "optimize_for": "cost",
    }


def test_overnight_default_rest_and_employee_constraints():
    req = _roster()
    result = optimize_shift_roster(req)
    assert result.verification.passed and result.total_cost == 110
    assert verify_shift_roster(req, result.model_dump()).passed
    req["shifts"][1]["start_hour"] = 16.5
    req["employees"][0].update(skills=["other"], unavailable_shifts=["night"], max_shifts=1)
    audit = verify_shift_roster(req, result)
    assert not audit.passed and audit.violations
    for key in ("rest", "skills", "availability", "max_shifts", "cost"):
        assert not audit.checks[key]


def test_roster_views_and_coverage_tampering():
    req = _roster()
    result = optimize_shift_roster(req)
    result.schedule_by_employee[0].shifts.clear()
    assert not verify_shift_roster(req, result).checks["schedules"]
    result.schedule_by_shift[0].assignments[0].cost = 0
    result.coverage_details[0].assigned = 2
    audit = verify_shift_roster(req, result)
    assert not audit.checks["coverage"] and not audit.checks["cost"]


def _routing():
    return {
        "depot": {"id": "d", "lat": 0, "lon": 0, "time_window": [0, 100]},
        "stops": [
            {"id": "a", "lat": 0, "lon": 0.01, "demand": 1.5,
             "time_window": [10, 10], "service_minutes": 1.1},
            {"id": "b", "lat": 0, "lon": 0.02, "demand": 2},
        ],
        "vehicles": [{"id": "v", "capacity": 1.5, "max_distance_km": 5}],
        "avg_speed_kmh": 60,
        "time_limit_seconds": 0.1,
    }


@pytest.mark.parametrize("matrix", [True, False])
def test_route_replay_and_partial_coverage(matrix):
    req = _routing()
    if matrix:
        req["distance_matrix_km"] = [[0, 2, 3], [3, 0, 1], [3, 1, 0]]
    result = optimize_vrp(req)
    assert result.verification.passed and verify_vrp(req, result.model_dump()).passed
    route, = result.routes
    visit = route.stops[1]
    assert visit.wait_minutes > 0 and visit.service_minutes == 2
    visit.wait_minutes = 0
    assert not verify_vrp(req, result).checks["travel"]
    visit.arrival_minutes += 1
    visit.distance_from_prev_km = 0
    visit.service_minutes = 1
    visit.cumulative_load = 0
    result.dropped_stops[0].stop_id = visit.node_id
    audit = verify_vrp(req, result)
    assert not audit.passed and audit.violations
    for key in ("time_windows", "distance", "service", "capacity", "coverage"):
        assert not audit.checks[key]


def test_infeasible_results_never_pass():
    order = _order()
    order["max_lead_time_days"] = 2
    roster = _roster()
    roster["min_rest_hours"] = 12
    routing = _routing()
    routing["vehicles"][0]["capacity"] = 1
    for result in (optimize_po_split(order), optimize_shift_roster(roster), optimize_vrp(routing)):
        assert result.status == "INFEASIBLE"
        assert not result.verification.passed and result.verification.violations
