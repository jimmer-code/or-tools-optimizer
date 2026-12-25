"""Physical & mathematical invariant tests for Solver 1 (3D Bin Packing)."""

from __future__ import annotations

import itertools
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from or_tools_optimizer.solvers.bin_packing_3d import (
    BinPacking3DRequest,
    BinPacking3DResponse,
    optimize_bin_packing_3d,
)


def _d(v: float) -> Decimal:
    return Decimal(str(v))


def assert_valid_packing(req_dict: dict, res: BinPacking3DResponse, *, expect_all: bool = True) -> None:
    cmap = {c["id"]: c for c in req_dict["containers"]}
    imap = {i["sku"]: i for i in req_dict["items"]}
    expected_counts = Counter()
    for it in req_dict["items"]:
        expected_counts[it["sku"]] += it.get("quantity", 1)

    packed_counts = Counter()
    total_cost = Decimal("0")
    inst_seen = set()

    for pc in res.selected_containers:
        spec = cmap[pc.container_id]
        key = (pc.container_id, pc.instance_index)
        assert key not in inst_seen, f"Duplicate container instance {key}"
        inst_seen.add(key)
        assert 0 <= pc.instance_index < spec.get("max_count", 10)

        L, W, H = _d(spec["length"]), _d(spec["width"]), _d(spec["height"])
        max_w = _d(spec["max_weight"])
        total_cost += _d(spec["cost"])

        bin_weight = Decimal("0")
        placements = pc.placements
        for p in placements:
            it_spec = imap[p.sku]
            packed_counts[p.sku] += 1
            px, py, pz = _d(p.x), _d(p.y), _d(p.z)
            dx, dy, dz = _d(p.dx), _d(p.dy), _d(p.dz)
            assert px >= 0 and py >= 0 and pz >= 0
            assert dx > 0 and dy > 0 and dz > 0
            assert px + dx <= L, f"{p.sku} exceeds container L: {px}+{dx} > {L}"
            assert py + dy <= W, f"{p.sku} exceeds container W: {py}+{dy} > {W}"
            assert pz + dz <= H, f"{p.sku} exceeds container H: {pz}+{dz} > {H}"

            base_dims = (_d(it_spec["length"]), _d(it_spec["width"]), _d(it_spec["height"]))
            if it_spec.get("allow_rotation", True):
                assert (dx, dy, dz) in set(itertools.permutations(base_dims))
            else:
                assert (dx, dy, dz) == base_dims
            bin_weight += _d(it_spec["weight"])

        assert bin_weight <= max_w, f"Container {pc.container_id} overweight: {bin_weight} > {max_w}"

        # Exact ZERO pairwise 3D overlap check
        for i in range(len(placements)):
            a = placements[i]
            ax, ay, az = _d(a.x), _d(a.y), _d(a.z)
            adx, ady, adz = _d(a.dx), _d(a.dy), _d(a.dz)
            for j in range(i + 1, len(placements)):
                b = placements[j]
                bx, by, bz = _d(b.x), _d(b.y), _d(b.z)
                bdx, bdy, bdz = _d(b.dx), _d(b.dy), _d(b.dz)
                separated = (
                    ax + adx <= bx
                    or bx + bdx <= ax
                    or ay + ady <= by
                    or by + bdy <= ay
                    or az + adz <= bz
                    or bz + bdz <= az
                )
                assert separated, f"3D overlap detected between {a} and {b}"

    assert Decimal(str(res.total_cost)) == total_cost
    assert res.total_containers_used == len(res.selected_containers)
    assert res.total_items_packed == sum(packed_counts.values())
    assert res.total_items_requested == sum(expected_counts.values())

    if expect_all:
        assert packed_counts == expected_counts
        assert res.unpacked_items == []
    else:
        unpacked_counts = Counter()
        for u in res.unpacked_items:
            unpacked_counts[u.sku] += u.quantity
        assert packed_counts + unpacked_counts == expected_counts


def test_actor_default_prefill_solves_optimally() -> None:
    schema_path = Path(__file__).resolve().parent.parent / ".actor" / "input_schema.json"
    schema = json.loads(schema_path.read_text())
    payload = schema["properties"]["payload"]["prefill"]
    res = optimize_bin_packing_3d(payload)
    assert res.status == "OPTIMAL"
    assert res.solve_time_ms >= 0
    assert res.objective_value == res.total_cost
    assert_valid_packing(payload, res, expect_all=True)


def test_float_dimensions_exact_scaling_no_overlap() -> None:
    payload = {
        "containers": [
            {"id": "exact-box", "length": 25.5, "width": 12.75, "height": 10.25, "max_weight": 5.0, "cost": 3.5, "max_count": 3}
        ],
        "items": [
            {"sku": "F-A", "length": 12.75, "width": 12.75, "height": 10.25, "weight": 1.25, "quantity": 2, "allow_rotation": False},
            {"sku": "F-B", "length": 12.75, "width": 6.375, "height": 5.125, "weight": 0.75, "quantity": 4, "allow_rotation": True},
        ],
        "time_limit_seconds": 3.0,
    }
    res = optimize_bin_packing_3d(payload)
    assert res.status == "OPTIMAL"
    assert res.total_containers_used == 2
    assert res.dimension_scale_factor >= 1000
    assert_valid_packing(payload, res, expect_all=True)


def test_rotation_required_vs_forbidden() -> None:
    base = {
        "containers": [
            {"id": "flat", "length": 20, "width": 10, "height": 5, "max_weight": 10, "cost": 1.0, "max_count": 2}
        ],
        "items": [
            {"sku": "ROT", "length": 5, "width": 20, "height": 10, "weight": 1.0, "quantity": 1, "allow_rotation": True}
        ],
        "time_limit_seconds": 2.0,
    }
    res_rot = optimize_bin_packing_3d(base)
    assert res_rot.status == "OPTIMAL"
    assert_valid_packing(base, res_rot, expect_all=True)

    no_rot = {
        **base,
        "items": [{**base["items"][0], "allow_rotation": False}],
    }
    res_no_rot = optimize_bin_packing_3d(no_rot)
    assert res_no_rot.status == "INFEASIBLE"
    assert res_no_rot.total_items_packed == 0
    assert res_no_rot.unpacked_items[0].reason == "exceeds_container_dimensions"
    assert_valid_packing(no_rot, res_no_rot, expect_all=False)


def test_weight_limit_forces_split_and_cost_optimization() -> None:
    payload = {
        "containers": [
            {"id": "light-s", "length": 20, "width": 20, "height": 20, "max_weight": 6, "cost": 2.0, "max_count": 4},
            {"id": "heavy-l", "length": 30, "width": 30, "height": 30, "max_weight": 20, "cost": 7.0, "max_count": 2},
        ],
        "items": [
            {"sku": "IRON", "length": 10, "width": 10, "height": 10, "weight": 5.0, "quantity": 2, "allow_rotation": False}
        ],
        "time_limit_seconds": 3.0,
    }
    res = optimize_bin_packing_3d(payload)
    assert res.status == "OPTIMAL"
    # Two light-s boxes cost 4.0 < one heavy-l at 7.0; one light-s can't hold 10kg
    assert res.total_containers_used == 2
    assert res.total_cost == 4.0
    assert_valid_packing(payload, res, expect_all=True)


def test_infeasible_returns_partial_packing_and_reasons() -> None:
    payload = {
        "containers": [
            {"id": "small", "length": 20, "width": 20, "height": 20, "max_weight": 5, "cost": 3.0, "max_count": 1}
        ],
        "items": [
            {"sku": "FITS", "length": 10, "width": 10, "height": 10, "weight": 2, "quantity": 1, "allow_rotation": True},
            {"sku": "TOO-BIG", "length": 25, "width": 25, "height": 25, "weight": 1, "quantity": 1, "allow_rotation": True},
            {"sku": "TOO-HEAVY", "length": 5, "width": 5, "height": 5, "weight": 9, "quantity": 1, "allow_rotation": True},
        ],
        "time_limit_seconds": 2.0,
    }
    res = optimize_bin_packing_3d(payload)
    assert res.status == "INFEASIBLE"
    assert res.total_items_packed == 1
    reasons = {u.sku: u.reason for u in res.unpacked_items}
    assert reasons["TOO-BIG"] == "exceeds_container_dimensions"
    assert reasons["TOO-HEAVY"] == "exceeds_max_weight"
    assert_valid_packing(payload, res, expect_all=False)


def test_validation_and_size_caps() -> None:
    with pytest.raises(ValidationError):
        BinPacking3DRequest.model_validate(
            {
                "containers": [{"id": "c", "length": 10, "width": 10, "height": 10, "max_weight": 5, "cost": 1, "max_count": 1}],
                "items": [{"sku": "x", "length": 2, "width": 2, "height": 2, "weight": 1, "quantity": 1}],
                "time_limit_seconds": 20.0,
            }
        )
    with pytest.raises(ValidationError):
        BinPacking3DRequest.model_validate(
            {
                "containers": [{"id": "c", "length": 10, "width": 10, "height": 10, "max_weight": 5, "cost": 1, "max_count": 25}],
                "items": [{"sku": "x", "length": 2, "width": 2, "height": 2, "weight": 1, "quantity": 70}],
            }
        )
    with pytest.raises(ValidationError):
        BinPacking3DRequest.model_validate(
            {
                "containers": [{"id": "c", "length": float("nan"), "width": 10, "height": 10, "max_weight": 5, "cost": 1}],
                "items": [{"sku": "x", "length": 2, "width": 2, "height": 2, "weight": 1}],
            }
        )
    with pytest.raises(ValidationError):
        BinPacking3DRequest.model_validate(
            {
                "containers": [{"id": "c", "length": 10, "width": 10, "height": 10, "max_weight": 5, "cost": 1}],
                "items": [{"sku": "x", "length": 2, "width": 2, "height": 2, "weight": 1}],
                "unknown_field": 123,
            }
        )
