"""Solver 1: Exact 3D Bin / Carton Packing using Google OR-Tools CP-SAT."""

from __future__ import annotations

import itertools
import math
import time
from decimal import Decimal
from typing import Any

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
from ..verify_packing import verify_bin_packing_3d

MAX_CONTAINER_TYPES = 20
MAX_CONTAINER_INSTANCES = 30
MAX_ITEM_SKUS = 100
MAX_TOTAL_ITEMS = 80
MAX_ASSIGNMENT_PAIRS = 1600


class ContainerSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    length: float = Field(..., gt=0)
    width: float = Field(..., gt=0)
    height: float = Field(..., gt=0)
    max_weight: float = Field(..., gt=0)
    cost: float = Field(..., gt=0)
    max_count: int = Field(default=10, ge=1, le=MAX_CONTAINER_INSTANCES)

    @model_validator(mode="after")
    def validate_finite(self) -> ContainerSpec:
        for attr in ("length", "width", "height", "max_weight", "cost"):
            ensure_finite(getattr(self, attr), attr)
        return self


class ItemSpec(StrictModel):
    sku: str = Field(..., min_length=1, max_length=64)
    length: float = Field(..., gt=0)
    width: float = Field(..., gt=0)
    height: float = Field(..., gt=0)
    weight: float = Field(..., ge=0)
    quantity: int = Field(default=1, ge=1, le=MAX_TOTAL_ITEMS)
    allow_rotation: bool = True
    upright_only: bool = False
    fragile: bool = False
    require_support: bool = False

    @model_validator(mode="after")
    def validate_finite(self) -> ItemSpec:
        for attr in ("length", "width", "height", "weight"):
            ensure_finite(getattr(self, attr), attr)
        return self


class BinPacking3DRequest(StrictModel):
    require_support: bool = False
    containers: list[ContainerSpec] = Field(..., min_length=1, max_length=MAX_CONTAINER_TYPES)
    items: list[ItemSpec] = Field(..., min_length=1, max_length=MAX_ITEM_SKUS)
    time_limit_seconds: float = Field(
        default=DEFAULT_TIME_LIMIT_SECONDS,
        ge=MIN_TIME_LIMIT_SECONDS,
        le=MAX_TIME_LIMIT_SECONDS,
    )

    def dimension_scale(self) -> tuple[int, bool]:
        dimensions = [
            value for spec in [*self.containers, *self.items]
            for value in (spec.length, spec.width, spec.height)
        ]
        if self.require_support or any(item.require_support for item in self.items):
            # The sum of all pairwise contact area domains must fit in int64.
            count = sum(item.quantity for item in self.items)
            limit = math.isqrt(2**61 // (count * count))
            return choose_exact_scale(dimensions, max_scaled_value=limit)
        return choose_exact_scale(dimensions, max_scaled_value=10_000_000)

    @model_validator(mode="after")
    def validate_caps(self) -> BinPacking3DRequest:
        ensure_finite(self.time_limit_seconds, "time_limit_seconds")
        seen_ids: set[str] = set()
        for c in self.containers:
            if c.id in seen_ids:
                raise ValueError(f"Duplicate container id: {c.id}")
            seen_ids.add(c.id)

        total_containers = sum(c.max_count for c in self.containers)
        if total_containers > MAX_CONTAINER_INSTANCES:
            raise ValueError(
                f"Total container instances ({total_containers}) exceeds cap ({MAX_CONTAINER_INSTANCES})"
            )

        total_items = sum(it.quantity for it in self.items)
        if total_items > MAX_TOTAL_ITEMS:
            raise ValueError(
                f"Total expanded item quantity ({total_items}) exceeds cap ({MAX_TOTAL_ITEMS})"
            )

        if total_containers * total_items > MAX_ASSIGNMENT_PAIRS:
            raise ValueError(
                f"Problem size ({total_containers} containers × {total_items} items = "
                f"{total_containers * total_items}) exceeds cap ({MAX_ASSIGNMENT_PAIRS}). "
                "Reduce max_count or quantity."
            )
        if self.require_support or any(item.require_support for item in self.items):
            _, exact = self.dimension_scale()
            if not exact:
                raise ValueError("Support requires exact dimensions. Reduce the number of decimal places.")
        return self


class Placement(StrictModel):
    sku: str
    x: float
    y: float
    z: float
    dx: float
    dy: float
    dz: float
    weight: float


class PackedContainer(StrictModel):
    container_id: str
    instance_index: int
    length: float
    width: float
    height: float
    max_weight: float
    cost: float
    volume_utilization_pct: float
    weight_utilization_pct: float
    total_weight: float
    placements: list[Placement]


class UnpackedItem(StrictModel):
    sku: str
    quantity: int
    reason: str


class BinPacking3DResponse(SolverBaseResponse):
    selected_containers: list[PackedContainer] = Field(default_factory=list)
    total_cost: float = 0.0
    total_containers_used: int = 0
    total_items_packed: int = 0
    total_items_requested: int = 0
    overall_volume_utilization_pct: float = 0.0
    unpacked_items: list[UnpackedItem] = Field(default_factory=list)
    dimension_scale_factor: int = 1


def _unique_orientations(
    dims: tuple[int, int, int], allow_rotation: bool, upright_only: bool = False
) -> list[tuple[int, int, int]]:
    if not allow_rotation:
        return [dims]
    if upright_only:
        length, width, height = dims
        return [dims] if length == width else [dims, (width, length, height)]
    seen: set[tuple[int, int, int]] = set()
    result: list[tuple[int, int, int]] = []
    for perm in itertools.permutations(dims):
        if perm not in seen:
            seen.add(perm)
            result.append(perm)
    return result


def _safe_volume_cut_divisor(max_bin_vol: int, num_bins: int) -> int:
    """Ensure bin_vol * num_bins stays well below int64 limits for redundant cuts."""
    target = 10**14
    if max_bin_vol * max(num_bins, 1) <= target:
        return 1
    return (max_bin_vol * max(num_bins, 1) + target - 1) // target


def _extract_packing(
    solver: cp_model.CpSolver,
    assign: dict[tuple[int, int], cp_model.IntVar],
    used: list[cp_model.IntVar],
    x_vars: list[cp_model.IntVar],
    y_vars: list[cp_model.IntVar],
    z_vars: list[cp_model.IntVar],
    dx_exprs: list[Any],
    dy_exprs: list[Any],
    dz_exprs: list[Any],
    bins: list[dict[str, Any]],
    items: list[dict[str, Any]],
    dim_scale: int,
    weight_scale: int,
) -> tuple[list[PackedContainer], list[UnpackedItem], float, int]:
    selected: list[PackedContainer] = []
    packed_item_indices: set[int] = set()
    total_cost = Decimal("0")
    used_bin_vol_sum = 0
    packed_item_vol_sum = 0

    for b_idx, b in enumerate(bins):
        if solver.Value(used[b_idx]) == 0:
            continue
        placements: list[Placement] = []
        item_vol_sum = 0
        item_weight_sum = 0
        for i_idx, it in enumerate(items):
            var = assign.get((i_idx, b_idx))
            if var is None or solver.Value(var) == 0:
                continue
            packed_item_indices.add(i_idx)
            px = int(solver.Value(x_vars[i_idx]))
            py = int(solver.Value(y_vars[i_idx]))
            pz = int(solver.Value(z_vars[i_idx]))
            pdx = int(solver.Value(dx_exprs[i_idx]))
            pdy = int(solver.Value(dy_exprs[i_idx]))
            pdz = int(solver.Value(dz_exprs[i_idx]))
            item_vol_sum += pdx * pdy * pdz
            item_weight_sum += it["weight_int"]
            placements.append(
                Placement(
                    sku=it["sku"],
                    x=from_scaled_int(px, dim_scale),
                    y=from_scaled_int(py, dim_scale),
                    z=from_scaled_int(pz, dim_scale),
                    dx=from_scaled_int(pdx, dim_scale),
                    dy=from_scaled_int(pdy, dim_scale),
                    dz=from_scaled_int(pdz, dim_scale),
                    weight=it["weight_raw"],
                )
            )
        if not placements:
            continue

        # Sort placements deterministically: z, y, x, sku
        placements.sort(key=lambda p: (p.z, p.y, p.x, p.sku))
        bin_vol = b["L"] * b["W"] * b["H"]
        vol_pct = round((item_vol_sum / bin_vol) * 100.0, 2) if bin_vol > 0 else 0.0
        max_w_raw = b["max_weight_raw"]
        total_w_raw = round(float(sum(Decimal(str(p.weight)) for p in placements)), 6)
        weight_pct = round((total_w_raw / max_w_raw) * 100.0, 2) if max_w_raw > 0 else 0.0

        used_bin_vol_sum += bin_vol
        packed_item_vol_sum += item_vol_sum
        total_cost += Decimal(str(b["cost_raw"]))

        selected.append(
            PackedContainer(
                container_id=b["id"],
                instance_index=b["instance_index"],
                length=b["length_raw"],
                width=b["width_raw"],
                height=b["height_raw"],
                max_weight=max_w_raw,
                cost=b["cost_raw"],
                volume_utilization_pct=vol_pct,
                weight_utilization_pct=weight_pct,
                total_weight=total_w_raw,
                placements=placements,
            )
        )

    unpacked_counts: dict[tuple[str, str], int] = {}
    for i_idx, it in enumerate(items):
        if i_idx in packed_item_indices:
            continue
        reason = it["infeasible_reason"] or "insufficient_container_capacity"
        key = (it["sku"], reason)
        unpacked_counts[key] = unpacked_counts.get(key, 0) + 1

    unpacked = [
        UnpackedItem(sku=sku, quantity=qty, reason=reason)
        for (sku, reason), qty in sorted(unpacked_counts.items())
    ]

    overall_vol_pct = (
        round((packed_item_vol_sum / used_bin_vol_sum) * 100.0, 2) if used_bin_vol_sum > 0 else 0.0
    )
    return selected, unpacked, float(total_cost), overall_vol_pct


def _build_and_solve(
    bins: list[dict[str, Any]],
    items: list[dict[str, Any]],
    allowed_orients: dict[tuple[int, int], list[int]],
    dim_scale: int,
    weight_scale: int,
    time_limit_seconds: float,
    *,
    require_all: bool,
) -> tuple[int, cp_model.CpSolver | None, dict[str, Any]]:
    model = cp_model.CpModel()
    num_bins = len(bins)
    num_items = len(items)

    max_L = max(b["L"] for b in bins)
    max_W = max(b["W"] for b in bins)
    max_H = max(b["H"] for b in bins)

    used = [model.NewBoolVar(f"used_{b}") for b in range(num_bins)]

    # Symmetry breaking across identical container instances
    for b in range(num_bins - 1):
        if bins[b]["id"] == bins[b + 1]["id"]:
            model.Add(used[b] >= used[b + 1])

    assign: dict[tuple[int, int], cp_model.IntVar] = {}
    for i in range(num_items):
        for b in range(num_bins):
            if allowed_orients.get((i, b)):
                assign[(i, b)] = model.NewBoolVar(f"a_{i}_{b}")

    placed_vars: list[cp_model.LinearExpr | int] = []
    for i in range(num_items):
        i_assigns = [assign[(i, b)] for b in range(num_bins) if (i, b) in assign]
        if not i_assigns:
            if require_all:
                return cp_model.INFEASIBLE, None, {}
            placed_vars.append(0)
            continue
        if require_all:
            model.Add(sum(i_assigns) == 1)
            placed_vars.append(1)
        else:
            model.Add(sum(i_assigns) <= 1)
            placed_vars.append(sum(i_assigns))

    for b in range(num_bins):
        b_assigns = [assign[(i, b)] for i in range(num_items) if (i, b) in assign]
        if not b_assigns:
            model.Add(used[b] == 0)
            continue
        for v in b_assigns:
            model.Add(v <= used[b])
        model.Add(used[b] <= sum(b_assigns))

    # Orientations and dimensions per item
    rot_vars: dict[tuple[int, int], cp_model.IntVar] = {}
    dx_exprs: list[Any] = []
    dy_exprs: list[Any] = []
    dz_exprs: list[Any] = []
    x_vars: list[cp_model.IntVar] = []
    y_vars: list[cp_model.IntVar] = []
    z_vars: list[cp_model.IntVar] = []

    for i, it in enumerate(items):
        orients = it["orientations"]
        i_assigns = [assign[(i, b)] for b in range(num_bins) if (i, b) in assign]
        if not i_assigns:
            x_vars.append(model.NewIntVar(0, 0, f"x_{i}"))
            y_vars.append(model.NewIntVar(0, 0, f"y_{i}"))
            z_vars.append(model.NewIntVar(0, 0, f"z_{i}"))
            dx_exprs.append(orients[0][0])
            dy_exprs.append(orients[0][1])
            dz_exprs.append(orients[0][2])
            continue

        if len(orients) == 1:
            dx_exprs.append(orients[0][0])
            dy_exprs.append(orients[0][1])
            dz_exprs.append(orients[0][2])
        else:
            r_list = []
            for o_idx in range(len(orients)):
                rv = model.NewBoolVar(f"rot_{i}_{o_idx}")
                rot_vars[(i, o_idx)] = rv
                r_list.append(rv)
            if require_all:
                model.Add(sum(r_list) == 1)
            else:
                model.Add(sum(r_list) == sum(i_assigns))
            dx_exprs.append(sum(rot_vars[(i, o)] * orients[o][0] for o in range(len(orients))))
            dy_exprs.append(sum(rot_vars[(i, o)] * orients[o][1] for o in range(len(orients))))
            dz_exprs.append(sum(rot_vars[(i, o)] * orients[o][2] for o in range(len(orients))))

            for b in range(num_bins):
                if (i, b) in assign:
                    ok_orients = allowed_orients[(i, b)]
                    if len(ok_orients) < len(orients):
                        model.Add(
                            sum(rot_vars[(i, o)] for o in ok_orients) >= assign[(i, b)]
                        )

        x_i = model.NewIntVar(0, max_L, f"x_{i}")
        y_i = model.NewIntVar(0, max_W, f"y_{i}")
        z_i = model.NewIntVar(0, max_H, f"z_{i}")
        x_vars.append(x_i)
        y_vars.append(y_i)
        z_vars.append(z_i)

        for b in range(num_bins):
            if (i, b) in assign:
                a_ib = assign[(i, b)]
                model.Add(x_i + dx_exprs[i] <= bins[b]["L"]).OnlyEnforceIf(a_ib)
                model.Add(y_i + dy_exprs[i] <= bins[b]["W"]).OnlyEnforceIf(a_ib)
                model.Add(z_i + dz_exprs[i] <= bins[b]["H"]).OnlyEnforceIf(a_ib)

    # Weight & volume capacity cuts per bin
    max_bin_vol = max(b["L"] * b["W"] * b["H"] for b in bins)
    vol_div = _safe_volume_cut_divisor(max_bin_vol, num_bins)
    for b in range(num_bins):
        b_items = [i for i in range(num_items) if (i, b) in assign]
        if not b_items:
            continue
        model.Add(
            sum(items[i]["weight_int"] * assign[(i, b)] for i in b_items)
            <= bins[b]["max_weight_int"] * used[b]
        )
        # Valid redundant volume cut: floor for items, ceil for bin
        bin_vol_cut = ((bins[b]["L"] * bins[b]["W"] * bins[b]["H"]) + vol_div - 1) // vol_div
        model.Add(
            sum((items[i]["vol_int"] // vol_div) * assign[(i, b)] for i in b_items)
            <= bin_vol_cut * used[b]
        )

    # Global volume / weight lower bounds when packing all items
    if require_all:
        total_item_vol_cut = sum(it["vol_int"] // vol_div for it in items)
        model.Add(
            sum(
                (((b["L"] * b["W"] * b["H"]) + vol_div - 1) // vol_div) * used[b_idx]
                for b_idx, b in enumerate(bins)
            )
            >= total_item_vol_cut
        )
        total_item_w = sum(it["weight_int"] for it in items)
        model.Add(sum(b["max_weight_int"] * used[b_idx] for b_idx, b in enumerate(bins)) >= total_item_w)

    # Zero denotes an unpacked item. Positive indices identify individual bins.
    bin_of = [
        sum((b + 1) * assign[i, b] for b in range(num_bins) if (i, b) in assign)
        for i in range(num_items)
    ]
    bases: list[list[int]] = [[] for _ in items]
    min_height = {
        (i, b): min(items[i]["orientations"][o][2] for o in orientations)
        for (i, b), orientations in allowed_orients.items()
    }

    # Pairwise 3D non-overlap constraints
    for i in range(num_items):
        for j in range(i + 1, num_items):
            shared_bins = [b for b in range(num_bins) if (i, b) in assign and (j, b) in assign]
            if not shared_bins:
                continue
            s0 = model.NewBoolVar(f"sep_{i}_{j}_0")
            s1 = model.NewBoolVar(f"sep_{i}_{j}_1")
            s2 = model.NewBoolVar(f"sep_{i}_{j}_2")
            s3 = model.NewBoolVar(f"sep_{i}_{j}_3")
            model.Add(x_vars[i] + dx_exprs[i] <= x_vars[j]).OnlyEnforceIf(s0)
            model.Add(x_vars[j] + dx_exprs[j] <= x_vars[i]).OnlyEnforceIf(s1)
            model.Add(y_vars[i] + dy_exprs[i] <= y_vars[j]).OnlyEnforceIf(s2)
            model.Add(y_vars[j] + dy_exprs[j] <= y_vars[i]).OnlyEnforceIf(s3)
            # A fragile item's entire vertical column must stay clear, even
            # when support is optional and the other item could float.
            separation = [s0, s1, s2, s3]
            if any(min_height[i, b] + min_height[j, b] <= bins[b]["H"] for b in shared_bins):
                for lower, upper in ((i, j), (j, i)):
                    if items[lower]["fragile"]:
                        continue
                    below = model.NewBoolVar(f"below_{lower}_{upper}")
                    model.Add(z_vars[lower] + dz_exprs[lower] <= z_vars[upper]).OnlyEnforceIf(below)
                    separation.append(below)
                    if items[upper]["support"]:
                        bases[upper].append(lower)
            for b in shared_bins:
                model.AddBoolOr([*separation, assign[i, b].Not(), assign[j, b].Not()])

    for i, item in enumerate(items):
        if not item["support"]:
            continue
        if not bases[i]:
            model.Add(z_vars[i] == 0)
            continue
        elevated = model.NewBoolVar(f"elevated_{i}")
        model.Add(z_vars[i] == 0).OnlyEnforceIf(elevated.Not())
        model.Add(z_vars[i] > 0).OnlyEnforceIf(elevated)
        model.Add(placed_vars[i] == 1).OnlyEnforceIf(elevated)
        areas = []
        for j in bases[i]:
            contact = model.NewBoolVar(f"contact_{i}_{j}")
            model.AddImplication(contact, elevated)
            model.Add(bin_of[i] == bin_of[j]).OnlyEnforceIf(contact)
            model.Add(z_vars[j] + dz_exprs[j] == z_vars[i]).OnlyEnforceIf(contact)

            # Each span is bounded by the intersection of two intervals.
            # Coplanar bases have disjoint interiors by non-overlap, so the
            # sum can reach the footprint iff every point is covered.
            spans = []
            for axis, starts, sizes, limit in (
                ("x", x_vars, dx_exprs, max_L), ("y", y_vars, dy_exprs, max_W)
            ):
                span = model.NewIntVar(0, limit, f"span_{axis}_{i}_{j}")
                model.Add(span == 0).OnlyEnforceIf(contact.Not())
                model.Add(span > 0).OnlyEnforceIf(contact)
                model.Add(span <= sizes[i])
                model.Add(span <= sizes[j])
                model.Add(span <= starts[i] + sizes[i] - starts[j]).OnlyEnforceIf(contact)
                model.Add(span <= starts[j] + sizes[j] - starts[i]).OnlyEnforceIf(contact)
                spans.append(span)
            area = model.NewIntVar(0, max_L * max_W, f"area_{i}_{j}")
            model.AddMultiplicationEquality(area, spans)
            areas.append(area)

        footprints = [dx * dy for dx, dy, _ in item["orientations"]]
        footprint = footprints[0]
        if len(footprints) > 1 and (i, 0) in rot_vars:
            footprint = sum(area * rot_vars[i, o] for o, area in enumerate(footprints))
        model.Add(sum(areas) == footprint).OnlyEnforceIf(elevated)

    # Symmetry breaking across identical items (sound only when require_all=True)
    if require_all:
        for i in range(num_items - 1):
            if items[i]["sig"] == items[i + 1]["sig"]:
                model.Add(bin_of[i] <= bin_of[i + 1])
                shared = [b for b in range(num_bins) if (i, b) in assign and (i + 1, b) in assign]
                for b in shared:
                    model.Add(x_vars[i] <= x_vars[i + 1]).OnlyEnforceIf(
                        [assign[(i, b)], assign[(i + 1, b)]]
                    )

    # Objective
    total_cost_expr = sum(bins[b]["cost_int"] * used[b] for b in range(num_bins))
    total_count_expr = sum(used)
    max_cost_sum = sum(b["cost_int"] for b in bins)

    # Exact volume tie-break normalized by GCD of container volumes
    raw_vols = [b["L"] * b["W"] * b["H"] for b in bins]
    vol_gcd = math.gcd(*raw_vols) if raw_vols else 1
    tie_vols = [v // vol_gcd for v in raw_vols]
    sum_tie_vols = sum(tie_vols)

    if require_all:
        if max_cost_sum * (num_bins + 1) * (sum_tie_vols + 1) < 10**15:
            w_count = sum_tie_vols + 1
            w_cost = (num_bins + 1) * w_count
            model.Minimize(
                total_cost_expr * w_cost
                + total_count_expr * w_count
                + sum(tie_vols[b] * used[b] for b in range(num_bins))
            )
        elif max_cost_sum * (num_bins + 1) < 10**15:
            model.Minimize(total_cost_expr * (num_bins + 1) + total_count_expr)
        else:
            model.Minimize(total_cost_expr)
    else:
        # Partial packing fallback (when strictly infeasible): maximize packed items, then minimize cost
        total_packed = sum(placed_vars)
        if (num_items + 1) * (max_cost_sum + 1) < 10**15:
            model.Maximize(total_packed * (max_cost_sum + 1) - total_cost_expr)
        else:
            model.Maximize(total_packed)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.05, time_limit_seconds)
    solver.parameters.random_seed = 42
    solver.parameters.num_search_workers = 1

    status = solver.Solve(model)
    ctx = {
        "assign": assign,
        "used": used,
        "x_vars": x_vars,
        "y_vars": y_vars,
        "z_vars": z_vars,
        "dx_exprs": dx_exprs,
        "dy_exprs": dy_exprs,
        "dz_exprs": dz_exprs,
    }
    return status, solver, ctx


def optimize_bin_packing_3d(request: BinPacking3DRequest | dict[str, Any]) -> BinPacking3DResponse:
    """Solve 3D carton/container packing with exact integer scaling in OR-Tools CP-SAT."""
    start_ns = time.perf_counter_ns()
    req = (
        request
        if isinstance(request, BinPacking3DRequest)
        else BinPacking3DRequest.model_validate(request)
    )

    result = _solve(req, start_ns)
    result.verification = verify_bin_packing_3d(req, result)
    return result


def _solve(req: BinPacking3DRequest, start_ns: int) -> BinPacking3DResponse:
    dim_scale, dims_exact = req.dimension_scale()
    dim_item_mode = "exact" if dims_exact else "ceil"
    dim_bin_mode = "exact" if dims_exact else "floor"

    all_weights = [c.max_weight for c in req.containers] + [it.weight for it in req.items]
    weight_scale, weights_exact = choose_exact_scale(
        all_weights, min_scale=1, max_scaled_value=10_000_000
    )
    w_item_mode = "exact" if weights_exact else "ceil"
    w_bin_mode = "exact" if weights_exact else "floor"

    all_costs = [c.cost for c in req.containers]
    cost_scale, _ = choose_exact_scale(all_costs, min_scale=100, max_scaled_value=10_000_000_000)

    # Sort container types by cost per volume ascending (then cost ascending) for cleaner symmetry
    sorted_ctypes = sorted(
        req.containers,
        key=lambda c: (c.cost / (c.length * c.width * c.height), c.cost, c.id),
    )

    bins: list[dict[str, Any]] = []
    for c in sorted_ctypes:
        L = to_scaled_int(c.length, dim_scale, dim_bin_mode)
        W = to_scaled_int(c.width, dim_scale, dim_bin_mode)
        H = to_scaled_int(c.height, dim_scale, dim_bin_mode)
        mw = to_scaled_int(c.max_weight, weight_scale, w_bin_mode)
        cost_int = to_scaled_int(c.cost, cost_scale, "exact")
        if L <= 0 or W <= 0 or H <= 0:
            raise ValueError(f"Container '{c.id}' dimensions underflowed after scaling")
        for inst_idx in range(c.max_count):
            bins.append(
                {
                    "id": c.id,
                    "instance_index": inst_idx,
                    "L": L,
                    "W": W,
                    "H": H,
                    "max_weight_int": mw,
                    "cost_int": cost_int,
                    "length_raw": c.length,
                    "width_raw": c.width,
                    "height_raw": c.height,
                    "max_weight_raw": c.max_weight,
                    "cost_raw": c.cost,
                }
            )

    items: list[dict[str, Any]] = []
    for it in req.items:
        l_int = to_scaled_int(it.length, dim_scale, dim_item_mode)
        w_int = to_scaled_int(it.width, dim_scale, dim_item_mode)
        h_int = to_scaled_int(it.height, dim_scale, dim_item_mode)
        wt_int = to_scaled_int(it.weight, weight_scale, w_item_mode)
        orients = _unique_orientations((l_int, w_int, h_int), it.allow_rotation, it.upright_only)
        support = req.require_support or it.require_support
        sig = (it.sku, l_int, w_int, h_int, wt_int, it.allow_rotation,
               it.upright_only, it.fragile, support)
        for _ in range(it.quantity):
            items.append(
                {
                    "sku": it.sku,
                    "l": l_int,
                    "w": w_int,
                    "h": h_int,
                    "vol_int": l_int * w_int * h_int,
                    "weight_int": wt_int,
                    "weight_raw": it.weight,
                    "orientations": orients,
                    "sig": sig,
                    "fragile": it.fragile,
                    "support": support,
                    "infeasible_reason": None,
                }
            )

    # Sort items by volume descending (helps search & keeps identical items adjacent)
    items.sort(key=lambda x: (-x["vol_int"], -x["weight_int"], x["sig"]))

    allowed_orients: dict[tuple[int, int], list[int]] = {}
    any_impossible_item = False
    for i, it in enumerate(items):
        fits_dim = False
        fits_weight = False
        for b_idx, b in enumerate(bins):
            ok_o = [
                o_idx
                for o_idx, (dx, dy, dz) in enumerate(it["orientations"])
                if dx <= b["L"] and dy <= b["W"] and dz <= b["H"]
            ]
            if ok_o:
                fits_dim = True
            if it["weight_int"] <= b["max_weight_int"]:
                fits_weight = True
            if ok_o and it["weight_int"] <= b["max_weight_int"]:
                allowed_orients[(i, b_idx)] = ok_o
        if not any((i, b_idx) in allowed_orients for b_idx in range(len(bins))):
            any_impossible_item = True
            if not fits_dim:
                it["infeasible_reason"] = "exceeds_container_dimensions"
            elif not fits_weight:
                it["infeasible_reason"] = "exceeds_max_weight"
            else:
                it["infeasible_reason"] = "no_single_container_fits_dims_and_weight"

    total_item_vol = sum(it["vol_int"] for it in items)
    total_bin_vol = sum(b["L"] * b["W"] * b["H"] for b in bins)
    total_item_wt = sum(it["weight_int"] for it in items)
    total_bin_wt = sum(b["max_weight_int"] for b in bins)
    obviously_infeasible = (
        any_impossible_item or total_item_vol > total_bin_vol or total_item_wt > total_bin_wt
    )

    total_requested = len(items)
    if not obviously_infeasible:
        cp_status, solver, ctx = _build_and_solve(
            bins,
            items,
            allowed_orients,
            dim_scale,
            weight_scale,
            req.time_limit_seconds,
            require_all=True,
        )
        if cp_status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and solver is not None:
            selected, unpacked, total_cost, overall_vol_pct = _extract_packing(
                solver,
                ctx["assign"],
                ctx["used"],
                ctx["x_vars"],
                ctx["y_vars"],
                ctx["z_vars"],
                ctx["dx_exprs"],
                ctx["dy_exprs"],
                ctx["dz_exprs"],
                bins,
                items,
                dim_scale,
                weight_scale,
            )
            status_str: SolveStatus = "OPTIMAL" if cp_status == cp_model.OPTIMAL else "FEASIBLE"
            return BinPacking3DResponse(
                status=status_str,
                solve_time_ms=elapsed_ms(start_ns),
                objective_value=round(total_cost, 6),
                selected_containers=selected,
                total_cost=round(total_cost, 6),
                total_containers_used=len(selected),
                total_items_packed=sum(len(c.placements) for c in selected),
                total_items_requested=total_requested,
                overall_volume_utilization_pct=overall_vol_pct,
                unpacked_items=unpacked,
                dimension_scale_factor=dim_scale,
            )
        if cp_status == cp_model.MODEL_INVALID:
            return BinPacking3DResponse(
                status="MODEL_INVALID",
                solve_time_ms=elapsed_ms(start_ns),
                total_items_requested=total_requested,
                dimension_scale_factor=dim_scale,
                message="OR-Tools reported MODEL_INVALID",
            )
        if cp_status == cp_model.UNKNOWN:
            return BinPacking3DResponse(
                status="UNKNOWN",
                solve_time_ms=elapsed_ms(start_ns),
                total_items_requested=total_requested,
                dimension_scale_factor=dim_scale,
                message="Solver reached time limit without proving feasibility or infeasibility",
            )

    # Full packing is INFEASIBLE — solve best partial packing with remaining time budget
    remaining_s = max(0.2, min(req.time_limit_seconds * 0.5, 3.0))
    p_status, p_solver, p_ctx = _build_and_solve(
        bins,
        items,
        allowed_orients,
        dim_scale,
        weight_scale,
        remaining_s,
        require_all=False,
    )
    if p_status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and p_solver is not None:
        selected, unpacked, total_cost, overall_vol_pct = _extract_packing(
            p_solver,
            p_ctx["assign"],
            p_ctx["used"],
            p_ctx["x_vars"],
            p_ctx["y_vars"],
            p_ctx["z_vars"],
            p_ctx["dx_exprs"],
            p_ctx["dy_exprs"],
            p_ctx["dz_exprs"],
            bins,
            items,
            dim_scale,
            weight_scale,
        )
        return BinPacking3DResponse(
            status="INFEASIBLE",
            solve_time_ms=elapsed_ms(start_ns),
            objective_value=round(total_cost, 6) if selected else None,
            selected_containers=selected,
            total_cost=round(total_cost, 6),
            total_containers_used=len(selected),
            total_items_packed=sum(len(c.placements) for c in selected),
            total_items_requested=total_requested,
            overall_volume_utilization_pct=overall_vol_pct,
            unpacked_items=unpacked,
            dimension_scale_factor=dim_scale,
            message="Not all items could fit in the available containers; returned best partial packing.",
        )

    unpacked_counts: dict[tuple[str, str], int] = {}
    for it in items:
        key = (it["sku"], it["infeasible_reason"] or "insufficient_container_capacity")
        unpacked_counts[key] = unpacked_counts.get(key, 0) + 1
    return BinPacking3DResponse(
        status="INFEASIBLE",
        solve_time_ms=elapsed_ms(start_ns),
        total_items_requested=total_requested,
        unpacked_items=[
            UnpackedItem(sku=sku, quantity=qty, reason=reason)
            for (sku, reason), qty in sorted(unpacked_counts.items())
        ],
        dimension_scale_factor=dim_scale,
        message="No items could be packed into the available containers.",
    )
