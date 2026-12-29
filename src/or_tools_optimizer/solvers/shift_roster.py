"""Solver 3: Multi-Constraint Employee Shift Rostering using OR-Tools CP-SAT."""

from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal
from typing import Any, Literal

from ortools.sat.python import cp_model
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
    from_scaled_int,
    to_scaled_int,
)
from ..verify_shift_roster import verify_shift_roster

MAX_EMPLOYEES = 100
MAX_SHIFTS = 120
MAX_EMP_SHIFT_PAIRS = 6000


class EmployeeSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    skills: list[str] = Field(..., min_length=1, max_length=50)
    max_shifts: int = Field(..., ge=0, le=MAX_SHIFTS)
    unavailable_shifts: list[str] = Field(default_factory=list, max_length=MAX_SHIFTS)
    hourly_rate: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_emp(self) -> EmployeeSpec:
        if self.hourly_rate is not None:
            ensure_finite(self.hourly_rate, "hourly_rate")
        return self


class ShiftSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    day: int | str
    start_hour: float = Field(..., ge=0, lt=24)
    end_hour: float = Field(..., gt=0, le=24)
    required_skills: dict[str, int] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_shift(self) -> ShiftSpec:
        ensure_finite(self.start_hour, "start_hour")
        ensure_finite(self.end_hour, "end_hour")
        if isinstance(self.day, int):
            if self.day < 0 or self.day > 3650:
                raise ValueError(f"Shift '{self.id}' integer day must be between 0 and 3650")
        elif isinstance(self.day, str):
            try:
                dt.date.fromisoformat(self.day)
            except ValueError as exc:
                raise ValueError(
                    f"Shift '{self.id}' string day must be ISO date YYYY-MM-DD, got '{self.day}'"
                ) from exc
        for skill, count in self.required_skills.items():
            if not skill:
                raise ValueError(f"Shift '{self.id}' contains an empty skill name")
            if count < 0:
                raise ValueError(f"Shift '{self.id}' required count for '{skill}' cannot be negative")
        if sum(self.required_skills.values()) <= 0:
            raise ValueError(f"Shift '{self.id}' must require at least 1 worker")
        return self


class ShiftRosterRequest(StrictModel):
    employees: list[EmployeeSpec] = Field(..., min_length=1, max_length=MAX_EMPLOYEES)
    shifts: list[ShiftSpec] = Field(..., min_length=1, max_length=MAX_SHIFTS)
    min_rest_hours: float = Field(default=11.0, ge=0, le=72.0)
    optimize_for: Literal["fairness", "cost"] = "fairness"
    time_limit_seconds: float = Field(
        default=DEFAULT_TIME_LIMIT_SECONDS,
        ge=MIN_TIME_LIMIT_SECONDS,
        le=MAX_TIME_LIMIT_SECONDS,
    )

    @model_validator(mode="after")
    def validate_request(self) -> ShiftRosterRequest:
        ensure_finite(self.min_rest_hours, "min_rest_hours")
        ensure_finite(self.time_limit_seconds, "time_limit_seconds")
        if len(self.employees) * len(self.shifts) > MAX_EMP_SHIFT_PAIRS:
            raise ValueError(
                f"Problem size ({len(self.employees)} employees × {len(self.shifts)} shifts) "
                f"exceeds cap ({MAX_EMP_SHIFT_PAIRS})"
            )

        emp_ids: set[str] = set()
        for e in self.employees:
            if e.id in emp_ids:
                raise ValueError(f"Duplicate employee id: {e.id}")
            emp_ids.add(e.id)
            if self.optimize_for == "cost" and e.hourly_rate is None:
                raise ValueError(
                    f"Employee '{e.id}' must define hourly_rate when optimize_for='cost'"
                )

        shift_ids: set[str] = set()
        day_types = set()
        for s in self.shifts:
            if s.id in shift_ids:
                raise ValueError(f"Duplicate shift id: {s.id}")
            shift_ids.add(s.id)
            day_types.add(type(s.day))
        if len(day_types) > 1:
            raise ValueError("All shifts must use the same day format (all integers or all YYYY-MM-DD dates)")
        return self


class ShiftAssignment(StrictModel):
    employee_id: str
    skill: str
    cost: float


class ShiftScheduleEntry(StrictModel):
    shift_id: str
    day: int | str
    start_hour: float
    end_hour: float
    duration_hours: float
    assignments: list[ShiftAssignment]


class EmployeeShiftRef(StrictModel):
    shift_id: str
    day: int | str
    start_hour: float
    end_hour: float
    skill: str


class EmployeeScheduleEntry(StrictModel):
    employee_id: str
    shift_count: int
    total_hours: float
    total_cost: float
    shifts: list[EmployeeShiftRef]


class CoverageDetail(StrictModel):
    shift_id: str
    skill: str
    required: int
    assigned: int
    met: bool


class ShiftRosterResponse(SolverBaseResponse):
    schedule_by_shift: list[ShiftScheduleEntry] = Field(default_factory=list)
    schedule_by_employee: list[EmployeeScheduleEntry] = Field(default_factory=list)
    coverage_verified: bool = False
    coverage_details: list[CoverageDetail] = Field(default_factory=list)
    total_cost: float = 0.0
    cost_complete: bool = False
    fairness_spread: int | None = None
    min_shifts_assigned: int | None = None
    max_shifts_assigned: int | None = None
    unmet_requirements: list[str] = Field(default_factory=list)


def _normalize_shift_intervals(shifts: list[ShiftSpec]) -> list[dict[str, Any]]:
    is_date = isinstance(shifts[0].day, str)
    min_date = min(dt.date.fromisoformat(s.day) for s in shifts) if is_date else None  # type: ignore[arg-type]

    normalized: list[dict[str, Any]] = []
    for s in shifts:
        day_idx = (
            (dt.date.fromisoformat(s.day) - min_date).days  # type: ignore[arg-type,operator]
            if is_date
            else int(s.day)
        )
        start_min = int((Decimal(str(day_idx)) * 24 + Decimal(str(s.start_hour))) * 60)
        end_hour_adj = s.end_hour if s.end_hour > s.start_hour else s.end_hour + 24.0
        end_min = int((Decimal(str(day_idx)) * 24 + Decimal(str(end_hour_adj))) * 60)
        dur_min = end_min - start_min
        if dur_min <= 0 or dur_min > 24 * 60:
            raise ValueError(f"Shift '{s.id}' duration ({dur_min / 60:.2f}h) must be in (0, 24]")
        normalized.append(
            {
                "spec": s,
                "id": s.id,
                "day_idx": day_idx,
                "start_min": start_min,
                "end_min": end_min,
                "dur_min": dur_min,
                "dur_hours": round(dur_min / 60.0, 4),
            }
        )
    normalized.sort(key=lambda x: (x["start_min"], x["end_min"], x["id"]))
    return normalized


def optimize_shift_roster(request: ShiftRosterRequest | dict[str, Any]) -> ShiftRosterResponse:
    """Solve multi-constraint employee shift rostering with CP-SAT."""
    start_ns = time.perf_counter_ns()
    req = (
        request
        if isinstance(request, ShiftRosterRequest)
        else ShiftRosterRequest.model_validate(request)
    )

    result = _solve(req, start_ns)
    result.verification = verify_shift_roster(req, result)
    return result


def _solve(req: ShiftRosterRequest, start_ns: int) -> ShiftRosterResponse:
    shifts = _normalize_shift_intervals(req.shifts)
    employees = sorted(req.employees, key=lambda e: e.id)
    min_rest_min = int(Decimal(str(req.min_rest_hours)) * 60)

    # Precompute cost per (emp, shift) in exact scaled integers
    cost_complete = all(e.hourly_rate is not None for e in employees)
    raw_costs = [
        float(Decimal(str(e.hourly_rate or 0.0)) * Decimal(s["dur_min"]) / Decimal(60))
        for e in employees
        for s in shifts
    ]
    cost_scale, _ = choose_exact_scale(raw_costs, min_scale=100, max_scaled_value=10_000_000_000)

    def _pair_cost_int(e_idx: int, s_idx: int) -> int:
        rate = Decimal(str(employees[e_idx].hourly_rate or 0.0))
        val = rate * Decimal(shifts[s_idx]["dur_min"]) / Decimal(60)
        return to_scaled_int(float(val), cost_scale, "exact")

    emp_skills = [set(e.skills) for e in employees]
    emp_unavail = [set(e.unavailable_shifts) for e in employees]

    # Quick diagnostic check for obviously unmet skill counts
    unmet: list[str] = []
    for s in shifts:
        sid = s["id"]
        for skill, req_cnt in s["spec"].required_skills.items():
            if req_cnt <= 0:
                continue
            avail_emps = sum(
                1
                for e_idx, e in enumerate(employees)
                if skill in emp_skills[e_idx] and sid not in emp_unavail[e_idx] and e.max_shifts > 0
            )
            if avail_emps < req_cnt:
                unmet.append(
                    f"Shift '{sid}' requires {req_cnt} '{skill}' but only {avail_emps} eligible employee(s) exist"
                )
    if unmet:
        return ShiftRosterResponse(
            status="INFEASIBLE",
            solve_time_ms=elapsed_ms(start_ns),
            cost_complete=cost_complete,
            unmet_requirements=unmet,
            message="Insufficient eligible employees to cover all required shift skills.",
        )

    model = cp_model.CpModel()
    num_emps = len(employees)
    num_shifts = len(shifts)

    x_vars: dict[tuple[int, int, str], cp_model.IntVar] = {}
    y_vars: dict[tuple[int, int], cp_model.IntVar] = {}

    for e_idx, e in enumerate(employees):
        for s_idx, s in enumerate(shifts):
            sid = s["id"]
            if sid in emp_unavail[e_idx] or e.max_shifts == 0:
                continue
            skill_vars: list[cp_model.IntVar] = []
            for skill, req_cnt in s["spec"].required_skills.items():
                if req_cnt > 0 and skill in emp_skills[e_idx]:
                    xv = model.NewBoolVar(f"x_{e_idx}_{s_idx}_{skill}")
                    x_vars[(e_idx, s_idx, skill)] = xv
                    skill_vars.append(xv)
            if skill_vars:
                yv = model.NewBoolVar(f"y_{e_idx}_{s_idx}")
                model.Add(sum(skill_vars) == yv)  # Employee works at most 1 skill role per shift
                y_vars[(e_idx, s_idx)] = yv

    # Coverage constraints
    for s_idx, s in enumerate(shifts):
        for skill, req_cnt in s["spec"].required_skills.items():
            if req_cnt <= 0:
                continue
            vars_for_role = [
                x_vars[(e_idx, s_idx, skill)]
                for e_idx in range(num_emps)
                if (e_idx, s_idx, skill) in x_vars
            ]
            model.Add(sum(vars_for_role) == req_cnt)

    # Max shifts per employee
    emp_total_shifts: list[cp_model.IntVar] = []
    for e_idx, e in enumerate(employees):
        e_y = [y_vars[(e_idx, s_idx)] for s_idx in range(num_shifts) if (e_idx, s_idx) in y_vars]
        t_var = model.NewIntVar(0, e.max_shifts, f"ts_{e_idx}")
        model.Add(t_var == sum(e_y))
        emp_total_shifts.append(t_var)

    # Overlap & minimum rest constraints (shifts are already sorted by start_min)
    conflict_pairs: list[tuple[int, int]] = []
    for i in range(num_shifts):
        si = shifts[i]
        for j in range(i + 1, num_shifts):
            sj = shifts[j]
            # Overlap if si.end_min > sj.start_min; insufficient rest if sj.start_min - si.end_min < min_rest_min
            if sj["start_min"] - si["end_min"] < min_rest_min:
                conflict_pairs.append((i, j))
            else:
                # Since shifts are sorted by start_min, no later shift can start earlier than sj
                # (Wait: an earlier-starting shift could end later than si, so break only when si.end_min <= sj.start_min - min_rest_min)
                break

    for e_idx in range(num_emps):
        for i, j in conflict_pairs:
            yi = y_vars.get((e_idx, i))
            yj = y_vars.get((e_idx, j))
            if yi is not None and yj is not None:
                model.Add(yi + yj <= 1)

    # Fairness spread variables
    max_possible_shifts = max((e.max_shifts for e in employees), default=0)
    min_assigned = model.NewIntVar(0, max_possible_shifts, "min_shifts_assigned")
    max_assigned = model.NewIntVar(0, max_possible_shifts, "max_shifts_assigned")
    spread = model.NewIntVar(0, max_possible_shifts, "fairness_spread")
    for t_var in emp_total_shifts:
        model.Add(min_assigned <= t_var)
        model.Add(max_assigned >= t_var)
    model.Add(spread == max_assigned - min_assigned)

    # Total wage cost expression
    total_cost_terms = [
        _pair_cost_int(e_idx, s_idx) * yv for (e_idx, s_idx), yv in y_vars.items()
    ]
    total_cost_expr = sum(total_cost_terms)
    max_cost_sum = sum(_pair_cost_int(e_idx, s_idx) for (e_idx, s_idx) in y_vars)

    if req.optimize_for == "fairness":
        if (max_cost_sum + 1) * (max_possible_shifts + 1) < 10**15:
            model.Minimize(spread * (max_cost_sum + 1) + total_cost_expr)
        else:
            model.Minimize(spread)
    else:
        if (max_cost_sum + 1) * (max_possible_shifts + 1) < 10**15:
            model.Minimize(total_cost_expr * (max_possible_shifts + 1) + spread)
        else:
            model.Minimize(total_cost_expr)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = req.time_limit_seconds
    solver.parameters.random_seed = 42
    solver.parameters.num_search_workers = 1

    cp_status = solver.Solve(model)
    if cp_status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        status_map = {
            cp_model.INFEASIBLE: "INFEASIBLE",
            cp_model.MODEL_INVALID: "MODEL_INVALID",
            cp_model.UNKNOWN: "UNKNOWN",
        }
        return ShiftRosterResponse(
            status=status_map.get(cp_status, "INFEASIBLE"),  # type: ignore[arg-type]
            solve_time_ms=elapsed_ms(start_ns),
            cost_complete=cost_complete,
            message="No feasible roster satisfies skill coverage, max shifts, unavailability, and min rest constraints.",
        )

    # Build schedules and independently verify coverage
    by_shift: list[ShiftScheduleEntry] = []
    by_emp_map: dict[int, list[EmployeeShiftRef]] = {i: [] for i in range(num_emps)}
    by_emp_min: dict[int, int] = {i: 0 for i in range(num_emps)}
    by_emp_cost: dict[int, Decimal] = {i: Decimal("0") for i in range(num_emps)}
    coverage_details: list[CoverageDetail] = []
    all_met = True
    total_cost_dec = Decimal("0")

    for s_idx, s in enumerate(shifts):
        spec = s["spec"]
        assigns: list[ShiftAssignment] = []
        skill_counts: dict[str, int] = {}
        for e_idx, e in enumerate(employees):
            for skill in sorted(spec.required_skills):
                xv = x_vars.get((e_idx, s_idx, skill))
                if xv is None or solver.Value(xv) == 0:
                    continue
                pair_cost_dec = (
                    Decimal(str(e.hourly_rate or 0.0)) * Decimal(s["dur_min"]) / Decimal(60)
                )
                pair_cost_f = float(pair_cost_dec.quantize(Decimal("0.0001")))
                total_cost_dec += pair_cost_dec
                by_emp_cost[e_idx] += pair_cost_dec
                by_emp_min[e_idx] += s["dur_min"]
                skill_counts[skill] = skill_counts.get(skill, 0) + 1
                assigns.append(
                    ShiftAssignment(employee_id=e.id, skill=skill, cost=pair_cost_f)
                )
                by_emp_map[e_idx].append(
                    EmployeeShiftRef(
                        shift_id=spec.id,
                        day=spec.day,
                        start_hour=spec.start_hour,
                        end_hour=spec.end_hour,
                        skill=skill,
                    )
                )

        by_shift.append(
            ShiftScheduleEntry(
                shift_id=spec.id,
                day=spec.day,
                start_hour=spec.start_hour,
                end_hour=spec.end_hour,
                duration_hours=s["dur_hours"],
                assignments=assigns,
            )
        )
        for skill, req_cnt in sorted(spec.required_skills.items()):
            if req_cnt <= 0:
                continue
            got = skill_counts.get(skill, 0)
            met = got == req_cnt
            if not met:
                all_met = False
            coverage_details.append(
                CoverageDetail(
                    shift_id=spec.id, skill=skill, required=req_cnt, assigned=got, met=met
                )
            )

    by_emp: list[EmployeeScheduleEntry] = [
        EmployeeScheduleEntry(
            employee_id=e.id,
            shift_count=len(by_emp_map[e_idx]),
            total_hours=round(by_emp_min[e_idx] / 60.0, 4),
            total_cost=float(by_emp_cost[e_idx].quantize(Decimal("0.0001"))),
            shifts=by_emp_map[e_idx],
        )
        for e_idx, e in enumerate(employees)
    ]

    counts = [entry.shift_count for entry in by_emp]
    min_cnt = min(counts) if counts else 0
    max_cnt = max(counts) if counts else 0
    spread_val = max_cnt - min_cnt
    total_cost_f = float(total_cost_dec.quantize(Decimal("0.0001")))

    obj_val = float(spread_val) if req.optimize_for == "fairness" else total_cost_f
    status_str: SolveStatus = "OPTIMAL" if cp_status == cp_model.OPTIMAL else "FEASIBLE"
    return ShiftRosterResponse(
        status=status_str,
        solve_time_ms=elapsed_ms(start_ns),
        objective_value=obj_val,
        schedule_by_shift=by_shift,
        schedule_by_employee=by_emp,
        coverage_verified=all_met,
        coverage_details=coverage_details,
        total_cost=total_cost_f,
        cost_complete=cost_complete,
        fairness_spread=spread_val,
        min_shifts_assigned=min_cnt,
        max_shifts_assigned=max_cnt,
    )
