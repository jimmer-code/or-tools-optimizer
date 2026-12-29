"""Independent validation of public 3D packing results."""

from __future__ import annotations

import math
from collections import Counter
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from .schemas import Verification, from_scaled_int, to_scaled_int

if TYPE_CHECKING:
    from .solvers.bin_packing_3d import BinPacking3DRequest, BinPacking3DResponse


def _can_match(candidates: list[list[int]]) -> bool:
    """Match each placement to a distinct requested unit, including repeated SKUs."""
    owners: dict[int, int] = {}

    def augment(index: int, visited: set[int]) -> bool:
        for unit in candidates[index]:
            if unit in visited:
                continue
            visited.add(unit)
            if unit not in owners or augment(owners[unit], visited):
                owners[unit] = index
                return True
        return False

    return all(augment(index, set()) for index in range(len(candidates)))


def _covered_area(rectangles: list[tuple[Fraction, Fraction, Fraction, Fraction]]) -> Fraction:
    """Sweep vertical strips, merging y intervals even for forged overlapping bases."""
    edges = sorted({x for left, right, _, _ in rectangles for x in (left, right)})
    area = Fraction(0)
    for left, right in zip(edges, edges[1:]):
        intervals = sorted((a, b) for x, end, a, b in rectangles if x <= left < end)
        if not intervals:
            continue
        cursor = intervals[0][0]
        for bottom, top in intervals:
            area += (right - left) * max(0, top - max(cursor, bottom))
            cursor = max(cursor, top)
    return area


def verify_bin_packing_3d(
    req: BinPacking3DRequest | dict[str, Any],
    res: BinPacking3DResponse | dict[str, Any],
) -> Verification:
    if isinstance(req, dict) or isinstance(res, dict):
        from .solvers.bin_packing_3d import BinPacking3DRequest, BinPacking3DResponse

        req = BinPacking3DRequest.model_validate(req)
        res = BinPacking3DResponse.model_validate(res)

    feasible = res.status in ("OPTIMAL", "FEASIBLE")
    checks = dict.fromkeys(
        ("containers", "quantity", "orientation", "weight", "bounds", "no_overlap", "cost"), True
    )
    checks["feasible"] = feasible
    scale, exact = req.dimension_scale()
    checks["scale"] = res.dimension_scale_factor == scale
    checks["utilization"] = True
    if any(item.upright_only for item in req.items):
        checks["upright_only"] = True
    if any(item.fragile for item in req.items):
        checks["fragile"] = True
    if req.require_support or any(item.require_support for item in req.items):
        checks["support"] = True

    units = [item for item in req.items for _ in range(item.quantity)]
    dimensions = [
        tuple(from_scaled_int(to_scaled_int(value, scale, "ceil"), scale)
              for value in (item.length, item.width, item.height))
        for item in units
    ]
    if "support" in checks:
        checks["scale"] &= exact
    specs = {c.id: c for c in req.containers}
    seen = set()
    reported = Counter()
    packed = 0
    total_volume = total_capacity = 0
    cost = Fraction(0)
    candidates: list[list[int]] = []
    for container in res.selected_containers:
        spec = specs.get(container.container_id)
        key = (container.container_id, container.instance_index)
        packed += len(container.placements)
        reported.update(p.sku for p in container.placements)
        if spec is None:
            checks["containers"] = False
            continue
        checks["containers"] &= (
            key not in seen and 0 <= container.instance_index < spec.max_count
            and bool(container.placements)
            and (container.length, container.width, container.height)
            == (spec.length, spec.width, spec.height)
        )
        seen.add(key)
        cost += Fraction(str(spec.cost))
        checks["cost"] &= container.cost == spec.cost
        weight = Fraction(0)
        volume = 0
        boxes = []
        for p in container.placements:
            values = (p.x, p.y, p.z, p.dx, p.dy, p.dz)
            if not all(math.isfinite(v) for v in values):
                checks["bounds"] = False
                continue
            if not math.isfinite(p.weight):
                checks["weight"] = False
                continue
            weight += Fraction(str(p.weight))
            volume += math.prod(to_scaled_int(v, scale) for v in (p.dx, p.dy, p.dz))
            x, y, z, dx, dy, dz = (Fraction(str(v)) for v in values)
            checks["bounds"] &= (
                min(x, y, z) >= 0 and min(dx, dy, dz) > 0
                and x + dx <= Fraction(str(spec.length))
                and y + dy <= Fraction(str(spec.width))
                and z + dz <= Fraction(str(spec.height))
            )
            boxes.append((p, x, y, z, x + dx, y + dy, z + dz))
        checks["weight"] &= (
            container.max_weight == spec.max_weight and weight <= Fraction(str(spec.max_weight))
            and container.total_weight == round(float(weight), 6)
        )
        capacity = math.prod(to_scaled_int(v, scale, "floor") for v in (spec.length, spec.width, spec.height))
        total_volume += volume
        total_capacity += capacity
        checks["utilization"] &= (
            capacity > 0 and container.volume_utilization_pct == round(volume / capacity * 100, 2)
            and container.weight_utilization_pct == round(round(float(weight), 6) / spec.max_weight * 100, 2)
        )

        for i, (p, x, y, z, right, back, top) in enumerate(boxes):
            loaded = False
            rectangles = []
            for j, (_, ox, oy, oz, end_x, end_y, end_z) in enumerate(boxes):
                if i == j:
                    continue
                left, edge = max(x, ox), min(right, end_x)
                front, far = max(y, oy), min(back, end_y)
                if left >= edge or front >= far:
                    continue
                if z < end_z and oz < top:
                    checks["no_overlap"] = False
                if oz >= top:
                    loaded = True
                if end_z == z:
                    rectangles.append((left, edge, front, far))
            supported = (
                "support" not in checks or z == 0
                or _covered_area(rectangles) == (right - x) * (back - y)
            )
            dims = (p.dx, p.dy, p.dz)
            options = []
            for index, item in enumerate(units):
                if p.sku != item.sku:
                    continue
                original = dimensions[index]
                options.append((index, {
                    "orientation": dims == original or (
                        item.allow_rotation and sorted(dims) == sorted(original)
                    ),
                    "weight": p.weight == item.weight,
                    "upright_only": not item.upright_only or p.dz == original[2],
                    "fragile": not item.fragile or not loaded,
                    "support": supported or not (req.require_support or item.require_support),
                }))
            for name in ("orientation", "weight", "upright_only", "fragile", "support"):
                if name in checks and options:
                    checks[name] &= any(valid[name] for _, valid in options)
            candidates.append([index for index, valid in options if all(valid.values())])

    for unpacked in res.unpacked_items:
        checks["quantity"] &= unpacked.quantity > 0
        reported[unpacked.sku] += unpacked.quantity
    checks["quantity"] &= (
        reported == Counter(item.sku for item in units)
        and res.total_items_requested == len(units) and res.total_items_packed == packed
        and (not feasible or not res.unpacked_items)
    )
    checks["items"] = _can_match(candidates)
    overall = round(total_volume / total_capacity * 100, 2) if total_capacity else 0
    checks["utilization"] &= res.overall_volume_utilization_pct == overall
    checks["containers"] &= res.total_containers_used == len(res.selected_containers)
    checks["cost"] &= (
        res.total_cost == round(float(cost), 6)
        and res.objective_value == (res.total_cost if res.selected_containers else None)
    )
    violations = [f"Failed packing check: {key}" for key, passed in checks.items() if not passed]
    return Verification(passed=all(checks.values()), checks=checks, violations=violations)
