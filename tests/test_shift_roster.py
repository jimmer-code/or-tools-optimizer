"""Constraint & optimization tests for Solver 3 (Employee Shift Rostering)."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

import pytest
from pydantic import ValidationError

from or_tools_optimizer.solvers.shift_roster import (
    ShiftRosterRequest,
    ShiftRosterResponse,
    optimize_shift_roster,
)


def _shift_interval_min(shift: dict, min_date: dt.date | None) -> tuple[int, int]:
    day = shift["day"]
    day_idx = (dt.date.fromisoformat(day) - min_date).days if min_date is not None else int(day)
    start_m = int((Decimal(str(day_idx)) * 24 + Decimal(str(shift["start_hour"]))) * 60)
    end_h = shift["end_hour"] if shift["end_hour"] > shift["start_hour"] else shift["end_hour"] + 24
    end_m = int((Decimal(str(day_idx)) * 24 + Decimal(str(end_h))) * 60)
    return start_m, end_m


def assert_valid_roster(req_dict: dict, res: ShiftRosterResponse) -> None:
    emps = {e["id"]: e for e in req_dict["employees"]}
    shifts = {s["id"]: s for s in req_dict["shifts"]}
    min_rest_m = int(Decimal(str(req_dict.get("min_rest_hours", 11.0))) * 60)
    is_date = isinstance(req_dict["shifts"][0]["day"], str)
    min_date = min(dt.date.fromisoformat(s["day"]) for s in req_dict["shifts"]) if is_date else None

    assert res.coverage_verified is True

    emp_shifts: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    total_cost = Decimal("0")

    for s_entry in res.schedule_by_shift:
        spec = shifts[s_entry.shift_id]
        st_m, en_m = _shift_interval_min(spec, min_date)
        seen_in_shift = set()
        skill_counts: dict[str, int] = defaultdict(int)
        for a in s_entry.assignments:
            assert a.employee_id not in seen_in_shift, f"Double-booked {a.employee_id} on {s_entry.shift_id}"
            seen_in_shift.add(a.employee_id)
            e = emps[a.employee_id]
            assert a.skill in e["skills"]
            assert s_entry.shift_id not in e.get("unavailable_shifts", [])
            skill_counts[a.skill] += 1
            emp_shifts[a.employee_id].append((st_m, en_m, s_entry.shift_id))
            rate = Decimal(str(e.get("hourly_rate") or 0))
            total_cost += rate * Decimal(en_m - st_m) / Decimal(60)

        for sk, req_cnt in spec["required_skills"].items():
            assert skill_counts[sk] == req_cnt

    for eid, e in emps.items():
        assigned = sorted(emp_shifts[eid])
        assert len(assigned) <= e["max_shifts"]
        for i in range(len(assigned) - 1):
            s1, e1, id1 = assigned[i]
            s2, e2, id2 = assigned[i + 1]
            assert e1 <= s2, f"Overlap for {eid}: {id1} and {id2}"
            assert s2 - e1 >= min_rest_m, f"Rest violation for {eid}: {id1} -> {id2} ({(s2-e1)/60}h)"

    counts = [len(emp_shifts[eid]) for eid in emps]
    assert res.fairness_spread == (max(counts) - min(counts))
    assert abs(Decimal(str(res.total_cost)) - total_cost) <= Decimal("0.01")


def test_fairness_mode_minimizes_spread() -> None:
    payload = {
        "employees": [
            {"id": "e1", "skills": ["nurse", "lead"], "max_shifts": 4, "hourly_rate": 45},
            {"id": "e2", "skills": ["nurse"], "max_shifts": 4, "hourly_rate": 38},
            {"id": "e3", "skills": ["nurse", "lead"], "max_shifts": 4, "hourly_rate": 42},
            {"id": "e4", "skills": ["nurse"], "max_shifts": 4, "hourly_rate": 40},
        ],
        "shifts": [
            {"id": "d0-am", "day": 0, "start_hour": 7, "end_hour": 15, "required_skills": {"nurse": 1, "lead": 1}},
            {"id": "d0-pm", "day": 0, "start_hour": 15, "end_hour": 23, "required_skills": {"nurse": 1}},
            {"id": "d1-am", "day": 1, "start_hour": 7, "end_hour": 15, "required_skills": {"nurse": 1, "lead": 1}},
            {"id": "d1-pm", "day": 1, "start_hour": 15, "end_hour": 23, "required_skills": {"nurse": 1}},
        ],
        "min_rest_hours": 11,
        "optimize_for": "fairness",
    }
    res = optimize_shift_roster(payload)
    assert res.status == "OPTIMAL"
    assert res.fairness_spread <= 1
    assert_valid_roster(payload, res)


def test_cost_mode_prefers_cheaper_staff() -> None:
    payload = {
        "employees": [
            {"id": "cheap", "skills": ["cashier"], "max_shifts": 2, "hourly_rate": 15},
            {"id": "mid", "skills": ["cashier"], "max_shifts": 2, "hourly_rate": 25},
            {"id": "expensive", "skills": ["cashier"], "max_shifts": 2, "hourly_rate": 50},
        ],
        "shifts": [
            {"id": "s1", "day": "2026-12-26", "start_hour": 8.5, "end_hour": 16.5, "required_skills": {"cashier": 1}},
            {"id": "s2", "day": "2026-12-27", "start_hour": 8.5, "end_hour": 16.5, "required_skills": {"cashier": 1}},
        ],
        "min_rest_hours": 11,
        "optimize_for": "cost",
    }
    res = optimize_shift_roster(payload)
    assert res.status == "OPTIMAL"
    # cheap works both 8h shifts at $15/h = $240
    assert res.total_cost == 240.0
    assert_valid_roster(payload, res)


def test_overnight_rest_constraint_and_unavailability() -> None:
    payload = {
        "employees": [
            {"id": "a", "skills": ["ops"], "max_shifts": 3, "unavailable_shifts": ["d1-am"]},
            {"id": "b", "skills": ["ops"], "max_shifts": 3},
        ],
        "shifts": [
            {"id": "d0-night", "day": 0, "start_hour": 22, "end_hour": 6, "required_skills": {"ops": 1}},
            {"id": "d1-am", "day": 1, "start_hour": 7, "end_hour": 15, "required_skills": {"ops": 1}},
        ],
        "min_rest_hours": 11,
        "optimize_for": "fairness",
    }
    res = optimize_shift_roster(payload)
    assert res.status == "OPTIMAL"
    # a cannot work d1-am, and whoever works d0-night (ends day 1 06:00) can't work d1-am (1h gap < 11h)
    # so a MUST work d0-night and b MUST work d1-am!
    by_shift = {s.shift_id: [x.employee_id for x in s.assignments] for s in res.schedule_by_shift}
    assert by_shift["d0-night"] == ["a"]
    assert by_shift["d1-am"] == ["b"]
    assert_valid_roster(payload, res)


def test_infeasible_skill_shortage_and_rest_conflict() -> None:
    shortage = {
        "employees": [{"id": "a", "skills": ["cook"], "max_shifts": 2}],
        "shifts": [{"id": "s1", "day": 0, "start_hour": 9, "end_hour": 17, "required_skills": {"chef": 1}}],
    }
    r1 = optimize_shift_roster(shortage)
    assert r1.status == "INFEASIBLE"
    assert len(r1.unmet_requirements) == 1

    rest_conflict = {
        "employees": [{"id": "a", "skills": ["ops"], "max_shifts": 2}],
        "shifts": [
            {"id": "s1", "day": 0, "start_hour": 22, "end_hour": 6, "required_skills": {"ops": 1}},
            {"id": "s2", "day": 1, "start_hour": 10, "end_hour": 14, "required_skills": {"ops": 1}},
        ],
        "min_rest_hours": 11,
    }
    r2 = optimize_shift_roster(rest_conflict)
    assert r2.status == "INFEASIBLE"


def test_validation_errors() -> None:
    with pytest.raises(ValidationError):
        ShiftRosterRequest.model_validate(
            {
                "employees": [{"id": "a", "skills": ["ops"], "max_shifts": 1}],
                "shifts": [{"id": "s1", "day": 0, "start_hour": 8, "end_hour": 16, "required_skills": {"ops": 1}}],
                "optimize_for": "cost",
            }
        )
    with pytest.raises(ValidationError):
        ShiftRosterRequest.model_validate(
            {
                "employees": [{"id": "a", "skills": ["ops"], "max_shifts": 1}],
                "shifts": [
                    {"id": "s1", "day": 0, "start_hour": 8, "end_hour": 16, "required_skills": {"ops": 1}},
                    {"id": "s2", "day": "2026-12-26", "start_hour": 8, "end_hour": 16, "required_skills": {"ops": 1}},
                ],
            }
        )
