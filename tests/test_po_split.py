"""Mathematical invariant tests for Solver 2 (Multi-Supplier PO Split & Customs Cap)."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

import pytest
from pydantic import ValidationError

from or_tools_optimizer.solvers.po_split import POSplitRequest, POSplitResponse, optimize_po_split


def assert_valid_po_split(req_dict: dict, res: POSplitResponse) -> None:
    sup_map = {s["id"]: s for s in req_dict["suppliers"]}
    demand_map = {d["sku"]: d["quantity"] for d in req_dict["demands"]}
    max_lead = req_dict.get("max_lead_time_days")
    cap = req_dict.get("customs_parcel_cap_usd")
    duty_rate = Decimal(str(req_dict.get("over_cap_duty_rate", 0.0)))

    fulfilled = Counter()
    goods_sum = Decimal("0")
    ship_sum = Decimal("0")
    duty_sum = Decimal("0")

    for alloc in res.allocations:
        sup = sup_map[alloc.supplier_id]
        if max_lead is not None:
            assert alloc.lead_time_days <= max_lead
        assert alloc.lead_time_days == sup["lead_time_days"]

        offers = {o["sku"]: o for o in sup["offers"]}
        sup_goods = Decimal("0")
        for item in alloc.items:
            off = offers[item.sku]
            assert item.quantity >= off.get("moq", 0), f"MOQ violated for {alloc.supplier_id}/{item.sku}"
            if off.get("max_qty") is not None:
                assert item.quantity <= off["max_qty"]
            fulfilled[item.sku] += item.quantity
            line_val = Decimal(str(off["unit_price"])) * item.quantity
            assert Decimal(str(item.line_subtotal)) == line_val.quantize(Decimal("0.0001")) or abs(
                Decimal(str(item.line_subtotal)) - line_val
            ) <= Decimal("0.001")
            sup_goods += line_val

        assert abs(Decimal(str(alloc.goods_subtotal)) - sup_goods) <= Decimal("0.001")

        thresh = sup.get("free_shipping_threshold")
        if thresh is not None and sup_goods >= Decimal(str(thresh)):
            assert alloc.free_shipping_applied is True
            assert alloc.fixed_shipping_cost == 0.0
        else:
            assert abs(Decimal(str(alloc.fixed_shipping_cost)) - Decimal(str(sup.get("fixed_shipping_cost", 0.0)))) <= Decimal("0.001")

        if cap is not None:
            assert alloc.parcels, "Expected parcel breakdown when customs_parcel_cap_usd is set"
            parcel_item_counts = Counter()
            p_duty_total = Decimal("0")
            for p in alloc.parcels:
                p_val = sum(Decimal(str(pi.unit_price)) * pi.quantity for pi in p.items)
                assert abs(Decimal(str(p.goods_value)) - p_val) <= Decimal("0.001")
                if not p.exceeds_cap:
                    assert p_val <= Decimal(str(cap)), f"Under-cap parcel exceeded cap: {p_val} > {cap}"
                    assert p.duty_cost == 0.0
                else:
                    expected_duty = p_val * duty_rate
                    assert abs(Decimal(str(p.duty_cost)) - expected_duty) <= Decimal("0.01")
                    p_duty_total += Decimal(str(p.duty_cost))
                for pi in p.items:
                    parcel_item_counts[pi.sku] += pi.quantity
            alloc_item_counts = Counter({i.sku: i.quantity for i in alloc.items})
            assert parcel_item_counts == alloc_item_counts
            assert abs(Decimal(str(alloc.duty_cost)) - p_duty_total) <= Decimal("0.01")

        goods_sum += Decimal(str(alloc.goods_subtotal))
        ship_sum += Decimal(str(alloc.fixed_shipping_cost)) + Decimal(str(alloc.parcel_shipping_cost))
        duty_sum += Decimal(str(alloc.duty_cost))

    assert dict(fulfilled) == demand_map
    assert abs(Decimal(str(res.total_goods_cost)) - goods_sum) <= Decimal("0.01")
    assert abs(Decimal(str(res.total_shipping_cost)) - ship_sum) <= Decimal("0.01")
    assert abs(Decimal(str(res.total_duty_cost)) - duty_sum) <= Decimal("0.01")
    assert abs(
        Decimal(str(res.total_cost)) - (goods_sum + ship_sum + duty_sum)
    ) <= Decimal("0.01")


def test_beats_naive_cheapest_unit_and_single_supplier() -> None:
    payload = {
        "demands": [
            {"sku": "A", "quantity": 10},
            {"sku": "B", "quantity": 10},
        ],
        "suppliers": [
            {
                "id": "sup-1",
                "lead_time_days": 4,
                "fixed_shipping_cost": 40,
                "free_shipping_threshold": 150,
                "offers": [
                    {"sku": "A", "unit_price": 10.0, "moq": 1, "max_qty": 20},
                    {"sku": "B", "unit_price": 20.0, "moq": 1, "max_qty": 20},
                ],
            },
            {
                "id": "sup-2",
                "lead_time_days": 5,
                "fixed_shipping_cost": 0,
                "offers": [
                    {"sku": "A", "unit_price": 20.0, "moq": 1, "max_qty": 20},
                    {"sku": "B", "unit_price": 10.0, "moq": 1, "max_qty": 20},
                ],
            },
        ],
        "max_lead_time_days": 7,
    }
    res = optimize_po_split(payload)
    assert res.status == "OPTIMAL"
    assert_valid_po_split(payload, res)
    # Cheapest unit: A(10) from sup-1 ($100 + $40 ship = $140) + B(10) from sup-2 ($100) => $240
    # Single supplier (either): $100 + $200 = $300
    # Optimal split pads sup-1 with 3 units of B ($160 >= $150 -> free ship!) + 7 units of B from sup-2 ($70) => $230
    assert res.total_cost == 230.0
    assert res.cheapest_unit_baseline_cost == 240.0
    assert res.single_supplier_baseline_cost == 300.0
    assert res.savings_vs_cheapest_unit_usd == 10.0
    assert res.savings_vs_single_supplier_usd == 70.0
    assert len(res.allocations) == 2


def test_remessa_conforme_50_cap_discrete_3x30_trap() -> None:
    """Three $30 items against a $50 cap MUST require 3 under-cap parcels, NOT ceil(90/50)=2."""
    payload = {
        "demands": [{"sku": "DRESS", "quantity": 3}],
        "suppliers": [
            {
                "id": "crossborder",
                "lead_time_days": 10,
                "fixed_shipping_cost": 0,
                "offers": [{"sku": "DRESS", "unit_price": 30.0, "moq": 1}],
            }
        ],
        "customs_parcel_cap_usd": 50.0,
        "parcel_shipping_cost": 5.0,
        "over_cap_duty_rate": 0.60,
    }
    res = optimize_po_split(payload)
    assert res.status == "OPTIMAL"
    assert res.parcels_mode == "exact_mip"
    assert_valid_po_split(payload, res)
    # Split into 3 under-cap parcels: 90 + 3*5 + 0 = 105
    # Single over-cap parcel: 90 + 5 + 54 = 149
    assert len(res.allocations[0].parcels) == 3
    assert res.total_duty_cost == 0.0
    assert res.total_shipping_cost == 15.0
    assert res.total_cost == 105.0


def test_over_cap_chosen_when_parcel_shipping_beats_duty() -> None:
    payload = {
        "demands": [{"sku": "ITEM", "quantity": 2}],
        "suppliers": [
            {
                "id": "s1",
                "lead_time_days": 5,
                "fixed_shipping_cost": 0,
                "offers": [{"sku": "ITEM", "unit_price": 30.0, "moq": 1}],
            }
        ],
        "customs_parcel_cap_usd": 50.0,
        "parcel_shipping_cost": 25.0,
        "over_cap_duty_rate": 0.10,
    }
    res = optimize_po_split(payload)
    assert res.status == "OPTIMAL"
    assert_valid_po_split(payload, res)
    # Single over-cap parcel: 60 + 25 + 6 = 91 < Split 2 parcels: 60 + 50 = 110
    assert len(res.allocations[0].parcels) == 1
    assert res.allocations[0].parcels[0].exceeds_cap is True
    assert res.total_cost == 91.0


def test_large_order_capacity_bound_packed_and_lead_time_filter() -> None:
    payload = {
        "demands": [{"sku": "CABLE", "quantity": 50}],
        "suppliers": [
            {
                "id": "slow-cheap",
                "lead_time_days": 30,
                "fixed_shipping_cost": 0,
                "offers": [{"sku": "CABLE", "unit_price": 1.0, "moq": 1}],
            },
            {
                "id": "fast-ok",
                "lead_time_days": 5,
                "fixed_shipping_cost": 0,
                "offers": [{"sku": "CABLE", "unit_price": 25.0, "moq": 1}],
            },
        ],
        "max_lead_time_days": 10,
        "customs_parcel_cap_usd": 50.0,
        "parcel_shipping_cost": 4.0,
        "over_cap_duty_rate": 0.60,
    }
    res = optimize_po_split(payload)
    assert res.status == "OPTIMAL"
    assert res.parcels_mode == "capacity_bound_packed"
    assert [a.supplier_id for a in res.allocations] == ["fast-ok"]
    assert_valid_po_split(payload, res)


def test_free_sample_zero_price_and_infeasible() -> None:
    ok_payload = {
        "demands": [{"sku": "SAMPLE", "quantity": 2}],
        "suppliers": [
            {
                "id": "s1",
                "lead_time_days": 2,
                "fixed_shipping_cost": 5.0,
                "offers": [{"sku": "SAMPLE", "unit_price": 0.0, "moq": 1}],
            }
        ],
        "customs_parcel_cap_usd": 50.0,
        "parcel_shipping_cost": 2.0,
        "over_cap_duty_rate": 0.5,
    }
    res_ok = optimize_po_split(ok_payload)
    assert res_ok.status == "OPTIMAL"
    assert_valid_po_split(ok_payload, res_ok)

    bad_payload = {
        "demands": [{"sku": "RARE", "quantity": 10}],
        "suppliers": [
            {
                "id": "s1",
                "lead_time_days": 5,
                "fixed_shipping_cost": 0,
                "offers": [{"sku": "RARE", "unit_price": 10.0, "moq": 1, "max_qty": 4}],
            }
        ],
    }
    res_bad = optimize_po_split(bad_payload)
    assert res_bad.status == "INFEASIBLE"


def test_validation_errors() -> None:
    with pytest.raises(ValidationError):
        POSplitRequest.model_validate(
            {
                "demands": [{"sku": "A", "quantity": 1}, {"sku": "A", "quantity": 2}],
                "suppliers": [{"id": "s", "lead_time_days": 1, "offers": [{"sku": "A", "unit_price": 1}]}],
            }
        )
    with pytest.raises(ValidationError):
        POSplitRequest.model_validate(
            {
                "demands": [{"sku": "A", "quantity": 1}],
                "suppliers": [{"id": "s", "lead_time_days": 1, "offers": [{"sku": "A", "unit_price": 1, "moq": 5, "max_qty": 2}]}],
            }
        )
