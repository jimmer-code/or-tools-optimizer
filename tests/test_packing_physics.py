"""Public packing physics and independent verification tests."""

from itertools import product

import pytest
from pydantic import ValidationError

from or_tools_optimizer.solvers.bin_packing_3d import (
    BinPacking3DRequest,
    optimize_bin_packing_3d,
)
from or_tools_optimizer.verify_packing import verify_bin_packing_3d


def box(length=1, width=1, height=2, **kwargs):
    return dict(id="box", length=length, width=width, height=height,
                max_weight=10, cost=1.25, max_count=1) | kwargs


def item(sku="a", length=1, width=1, height=1, **kwargs):
    return dict(sku=sku, length=length, width=width, height=height, weight=0.1) | kwargs


def request(container, *items, support=False):
    return BinPacking3DRequest(containers=[container], items=list(items), require_support=support)


@pytest.mark.parametrize("rotate,upright", product([True, False], repeat=2))
def test_orientation_property(rotate, upright):
    for dims, fits in [
        ((1, 2, 3), True), ((2, 1, 3), rotate), ((3, 2, 1), rotate and not upright)
    ]:
        req = request(box(*dims), item("a", 1, 2, 3, allow_rotation=rotate, upright_only=upright))
        res = optimize_bin_packing_3d(req)
        assert res.total_items_packed == int(fits)
        assert res.verification.passed == fits
        assert ("upright_only" in res.verification.checks) == upright


@pytest.mark.parametrize("global_support", [False, True])
@pytest.mark.parametrize("gap", [0, 0.001])
def test_joint_support_decimal_gap(global_support, gap):
    req = request(
        box(1.5, 1, 1),
        item("base", 0.75, 1, 0.5, quantity=2, allow_rotation=False),
        item("lid", 1.5, 1, 0.5, allow_rotation=False, fragile=True,
             require_support=not global_support),
        support=global_support,
    )
    req.items[0].length -= gap
    res = optimize_bin_packing_3d(req)
    assert res.total_items_packed == (2 if gap else 3)
    assert res.verification.passed == (not gap)
    assert res.verification.checks["support"]
    if not gap:
        assert res.selected_containers[0].placements[-1].z == 0.5


@pytest.mark.parametrize("support", [False, True])
def test_fragile_cannot_stack_even_with_clearance(support):
    req = request(box(height=10), item(quantity=2, fragile=True), support=support)
    res = optimize_bin_packing_3d(req)
    assert res.status == "INFEASIBLE"
    assert res.total_items_packed == 1
    assert res.verification.checks["fragile"]
    assert not res.verification.passed


def test_shared_sku_requires_matching_and_same_bin_support():
    req = request(
        box(max_count=2), item(fragile=True, quantity=2), item(quantity=2), support=True
    )
    res = optimize_bin_packing_3d(req)
    assert res.verification.passed
    assert len(res.selected_containers) == 2
    first, second = res.selected_containers
    first.placements.reverse()
    assert verify_bin_packing_3d(req, res).passed
    first.placements.pop()
    first.total_weight = 0.1
    res.total_items_packed -= 1
    req.items[1].quantity -= 1
    res.total_items_requested -= 1
    assert second.placements[0].z == 0
    assert not verify_bin_packing_3d(req, res).checks["support"]


def test_same_sku_different_specs_cannot_reuse_one_spec():
    req = request(box(3, 1, 1), item(length=2), item())
    res = optimize_bin_packing_3d(req)
    assert res.verification.passed
    large = max(res.selected_containers[0].placements, key=lambda p: p.dx)
    large.dx = 1
    assert not verify_bin_packing_3d(req, res).checks["items"]


@pytest.mark.parametrize("check", [
    "bounds", "weight", "cost", "quantity", "containers", "orientation", "no_overlap",
    "support", "fragile", "upright_only",
])
def test_forged_results(check):
    req = request(box(2, 1, 2), item("base", 2, upright_only=True),
                  item("lid", 2, fragile=True), support=True)
    res = optimize_bin_packing_3d(req)
    assert res.verification.passed
    container = res.selected_containers[0]
    base, lid = container.placements
    if check == "bounds":
        base.x = -0.00001
    elif check == "weight":
        lid.weight = 0
    elif check == "cost":
        res.total_cost = res.objective_value = container.cost = 0
    elif check == "quantity":
        res.total_items_packed = 1
    elif check == "containers":
        container.instance_index = 1
    elif check == "orientation":
        lid.dx = 0.5
    elif check == "no_overlap":
        lid.z = 0.99999
    elif check == "support":
        base.dx = 1.99999
    elif check == "fragile":
        base.z, lid.z = lid.z, base.z
    elif check == "upright_only":
        base.dx, base.dz = base.dz, base.dx
    result = verify_bin_packing_3d(req.model_dump(), res.model_dump())
    assert not result.passed and result.violations
    assert not result.checks[check]


def test_unplaced_rotatable_base_cannot_provide_support():
    req = request(
        box(2, 1, 2), item("base"), item("lid", 2, fragile=True, allow_rotation=False),
        item("heavy", 2, weight=11), support=True,
    )
    res = optimize_bin_packing_3d(req)
    assert res.status == "INFEASIBLE"
    assert res.total_items_packed == 1
    assert res.verification.checks["support"]
    assert not res.verification.passed


def test_overlapping_bases_do_not_hide_missing_support():
    req = request(box(2), item(quantity=2), item("lid", 2, fragile=True,
                  allow_rotation=False), support=True)
    res = optimize_bin_packing_3d(req)
    assert res.verification.passed
    first, second, _ = res.selected_containers[0].placements
    second.x = first.x
    report = verify_bin_packing_3d(req, res)
    assert not report.checks["support"]
    assert not report.checks["no_overlap"]


def test_rotated_footprint_in_partial_solution():
    req = request(box(2), item(quantity=2), item("lid", 1, 1, 2, fragile=True),
                  item("oversized", 3), support=True)
    res = optimize_bin_packing_3d(req)
    assert res.total_items_packed == 3
    lid = res.selected_containers[0].placements[-1]
    assert (lid.dx, lid.dy, lid.dz) == (2, 1, 1)
    assert res.verification.checks["support"]
    assert not res.verification.passed


@pytest.mark.parametrize("status", ["MODEL_INVALID", "UNKNOWN"])
def test_early_returns_include_verification(monkeypatch, status):
    from or_tools_optimizer.solvers import bin_packing_3d

    def early_return(*args, **kwargs):
        return getattr(bin_packing_3d.cp_model, status), None, {}

    monkeypatch.setattr(bin_packing_3d, "_build_and_solve", early_return)
    res = optimize_bin_packing_3d(request(box(), item()))
    assert res.status == status
    assert not res.verification.passed
    assert not res.verification.checks["feasible"]
    assert res.verification.violations


def test_support_preserves_exact_contact_beyond_legacy_scale():
    container = box(30, 20, 40)
    cargo = item("stack", 20.1234567, 20, 10.1234567, quantity=2, allow_rotation=False)
    legacy = optimize_bin_packing_3d(request(container, cargo))
    assert legacy.verification.passed and legacy.dimension_scale_factor == 100_000
    req = request(container, cargo, support=True)
    result = optimize_bin_packing_3d(req)
    assert result.verification.passed
    base, lid = result.selected_containers[0].placements
    assert base.dz == lid.z == cargo["height"]
    result.overall_volume_utilization_pct = 0
    assert not verify_bin_packing_3d(req, result).checks["utilization"]

    with pytest.raises(ValidationError, match="exact dimensions"):
        request(container, {**cargo, "length": 20.123456789}, support=True)
