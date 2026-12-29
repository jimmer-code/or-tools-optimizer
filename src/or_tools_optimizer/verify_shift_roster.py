"""Cross-check both roster views against the requested shifts and employees."""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from .schemas import Verification

if TYPE_CHECKING:
    from .solvers.shift_roster import ShiftRosterRequest, ShiftRosterResponse, ShiftSpec


def _interval(shift: ShiftSpec) -> tuple[int, int]:
    day = shift.day if isinstance(shift.day, int) else date.fromisoformat(shift.day).toordinal()
    end = shift.end_hour if shift.end_hour > shift.start_hour else shift.end_hour + 24
    start_min = day * 1440 + int(Decimal(str(shift.start_hour)) * 60)
    end_min = day * 1440 + int(Decimal(str(end)) * 60)
    return start_min, end_min


def verify_shift_roster(
    req: ShiftRosterRequest | dict[str, Any],
    res: ShiftRosterResponse | dict[str, Any],
) -> Verification:
    if isinstance(req, dict) or isinstance(res, dict):
        from .solvers.shift_roster import ShiftRosterRequest, ShiftRosterResponse

        req = ShiftRosterRequest.model_validate(req)
        res = ShiftRosterResponse.model_validate(res)

    if res.status not in ("OPTIMAL", "FEASIBLE"):
        return Verification(checks={"feasible": False}, violations=[f"Roster status {res.status}"])

    employees = {e.id: e for e in req.employees}
    shifts = {s.id: s for s in req.shifts}
    intervals = {s.id: _interval(s) for s in req.shifts}
    required = {
        (s.id, skill): count for s in req.shifts
        for skill, count in s.required_skills.items() if count
    }
    checks = dict.fromkeys(("skills", "availability", "max_shifts", "rest", "cost"), True)
    checks["schedules"] = (
        Counter(row.shift_id for row in res.schedule_by_shift) == Counter(shifts.keys())
        and Counter(row.employee_id for row in res.schedule_by_employee) == Counter(employees.keys())
    )
    assigned = Counter()
    roles = {eid: Counter() for eid in employees}
    wages = dict.fromkeys(employees, Decimal(0))
    for row in res.schedule_by_shift:
        shift = shifts.get(row.shift_id)
        if shift is None:
            continue
        start, end = intervals[shift.id]
        checks["schedules"] &= (
            (row.day, row.start_hour, row.end_hour) == (shift.day, shift.start_hour, shift.end_hour)
            and row.duration_hours == round((end - start) / 60, 4)
        )
        seen = set()
        for assignment in row.assignments:
            employee = employees.get(assignment.employee_id)
            if employee is None or employee.id in seen:
                checks["skills"] = False
                continue
            seen.add(employee.id)
            checks["skills"] &= assignment.skill in employee.skills
            checks["availability"] &= shift.id not in employee.unavailable_shifts
            assigned[shift.id, assignment.skill] += 1
            roles[employee.id][shift.id, assignment.skill] += 1
            cost = Decimal(str(employee.hourly_rate or 0)) * (end - start) / 60
            checks["cost"] &= assignment.cost == float(round(cost, 4))
            wages[employee.id] += cost

    details = Counter((d.shift_id, d.skill, d.required, d.assigned, d.met) for d in res.coverage_details)
    checks["coverage"] = (
        dict(assigned) == required and res.coverage_verified and not res.unmet_requirements
        and details == Counter((sid, skill, n, n, True) for (sid, skill), n in required.items())
    )
    rest = int(Decimal(str(req.min_rest_hours)) * 60)
    for row in res.schedule_by_employee:
        employee = employees.get(row.employee_id)
        if employee is None:
            continue
        expected = roles[employee.id]
        checks["schedules"] &= Counter((r.shift_id, r.skill) for r in row.shifts) == expected
        for ref in row.shifts:
            shift = shifts.get(ref.shift_id)
            checks["schedules"] &= shift is not None and (
                ref.day, ref.start_hour, ref.end_hour
            ) == (shift.day, shift.start_hour, shift.end_hour)
        worked = sorted(intervals[sid] for sid, _ in expected.elements())
        minutes = sum(end - start for start, end in worked)
        checks["schedules"] &= row.shift_count == len(worked) and row.total_hours == round(minutes / 60, 4)
        checks["max_shifts"] &= len(worked) <= employee.max_shifts
        checks["rest"] &= all(b[0] - a[1] >= rest for a, b in pairwise(worked))
        checks["cost"] &= row.total_cost == float(round(wages[employee.id], 4))

    counts = [entries.total() for entries in roles.values()]
    spread = max(counts) - min(counts)
    checks["fairness"] = (
        res.min_shifts_assigned == min(counts) and res.max_shifts_assigned == max(counts)
        and res.fairness_spread == spread
    )
    total = float(round(sum(wages.values()), 4))
    checks["cost"] &= (
        res.total_cost == total
        and res.cost_complete == all(e.hourly_rate is not None for e in req.employees)
    )
    checks["objective"] = res.objective_value == (total if req.optimize_for == "cost" else spread)
    checks["feasible"] = True
    violations = [f"Roster check failed: {key}" for key, ok in checks.items() if not ok]
    return Verification(passed=not violations, checks=checks, violations=violations)
