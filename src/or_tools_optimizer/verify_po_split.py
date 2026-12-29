"""Audit a purchase plan using only the request and the reported allocations."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from .schemas import Verification, choose_exact_scale, to_scaled_int

if TYPE_CHECKING:
    from .solvers.po_split import POSplitRequest, POSplitResponse


def _money(value: Decimal) -> float:
    return float(round(value, 4))


def verify_po_split(
    req: POSplitRequest | dict[str, Any],
    res: POSplitResponse | dict[str, Any],
) -> Verification:
    if isinstance(req, dict) or isinstance(res, dict):
        from .solvers.po_split import POSplitRequest, POSplitResponse

        req = POSplitRequest.model_validate(req)
        res = POSplitResponse.model_validate(res)

    if res.status not in ("OPTIMAL", "FEASIBLE"):
        return Verification(checks={"feasible": False}, violations=[f"PO status {res.status}"])

    suppliers = {s.id: s for s in req.suppliers}
    cap = req.customs_parcel_cap_usd
    # Reconstruct the public monetary precision, including conservative rounding.
    values = [req.parcel_shipping_cost, cap or 0]
    for supplier in req.suppliers:
        values.extend([supplier.fixed_shipping_cost, supplier.free_shipping_threshold or 0])
        values.extend(o.unit_price for o in supplier.offers)
    scale, _ = choose_exact_scale(values, min_scale=100, max_scaled_value=10_000_000_000)

    def amount(value: float, mode: str = "exact") -> Decimal:
        return Decimal(to_scaled_int(value, scale, mode)) / scale

    rate = Decimal(to_scaled_int(req.over_cap_duty_rate, 10_000)) / 10_000
    shipping = amount(req.parcel_shipping_cost, "ceil")
    limit = amount(cap, "floor") if cap is not None else None
    checks = dict.fromkeys(
        ("suppliers", "lead_time", "moq", "max_qty", "goods", "parcels",
         "customs_cap", "duty", "shipping", "cost"), True
    )
    checks["parcels"] = (res.parcels_mode == "none") == (cap is None)
    fulfilled = Counter()
    seen = set()
    goods_total = shipping_total = duty_total = Decimal(0)
    for allocation in res.allocations:
        supplier = suppliers.get(allocation.supplier_id)
        if supplier is None or supplier.id in seen or not allocation.items:
            checks["suppliers"] = False
            continue
        seen.add(supplier.id)
        checks["lead_time"] &= allocation.lead_time_days == supplier.lead_time_days
        if req.max_lead_time_days is not None:
            checks["lead_time"] &= supplier.lead_time_days <= req.max_lead_time_days

        offers = {o.sku: o for o in supplier.offers}
        quantities = {}
        goods = Decimal(0)
        for line in allocation.items:
            offer = offers.get(line.sku)
            if offer is None or line.sku in quantities or line.quantity <= 0:
                checks["suppliers"] = False
                continue
            quantities[line.sku] = line.quantity
            fulfilled[line.sku] += line.quantity
            checks["moq"] &= line.quantity >= offer.moq
            checks["max_qty"] &= offer.max_qty is None or line.quantity <= offer.max_qty
            value = amount(offer.unit_price) * line.quantity
            goods += value
            weight = None if offer.weight_kg is None else round(offer.weight_kg * line.quantity, 6)
            checks["goods"] &= (
                line.unit_price == offer.unit_price and line.line_subtotal == float(value)
                and line.weight_kg == weight
            )

        packed = Counter()
        duty = Decimal(0)
        for index, parcel in enumerate(allocation.parcels):
            checks["parcels"] &= parcel.parcel_index == index and bool(parcel.items)
            value = Decimal(0)
            for item in parcel.items:
                if item.sku not in quantities or item.quantity <= 0:
                    checks["parcels"] = False
                    continue
                packed[item.sku] += item.quantity
                price = amount(offers[item.sku].unit_price)
                checks["goods"] &= (
                    item.unit_price == float(price) and item.line_value == float(price * item.quantity)
                )
                value += price * item.quantity
            over = limit is not None and value > limit
            tax = value * rate if over else Decimal(0)
            duty += tax
            checks["goods"] &= parcel.goods_value == float(value)
            checks["customs_cap"] &= parcel.exceeds_cap == over
            checks["duty"] &= parcel.duty_cost == _money(tax)
            checks["shipping"] &= parcel.shipping_cost == float(shipping)
            checks["cost"] &= parcel.total_parcel_cost == _money(value + tax + shipping)

        checks["parcels"] &= dict(packed) == quantities if cap is not None else not allocation.parcels
        threshold = supplier.free_shipping_threshold
        free = threshold is not None and goods >= amount(threshold, "ceil")
        fixed = Decimal(0) if free else amount(supplier.fixed_shipping_cost)
        freight = shipping * len(allocation.parcels)
        checks["shipping"] &= (
            allocation.free_shipping_applied == free and allocation.fixed_shipping_cost == _money(fixed)
            and allocation.parcel_shipping_cost == _money(freight)
        )
        checks["goods"] &= allocation.goods_subtotal == _money(goods)
        checks["duty"] &= allocation.duty_cost == _money(duty)
        checks["cost"] &= allocation.total_supplier_cost == _money(goods + fixed + freight + duty)
        goods_total += goods
        shipping_total += fixed + freight
        duty_total += duty

    checks["demand"] = dict(fulfilled) == {d.sku: d.quantity for d in req.demands}
    checks["goods"] &= res.total_goods_cost == _money(goods_total)
    checks["shipping"] &= res.total_shipping_cost == _money(shipping_total)
    checks["duty"] &= res.total_duty_cost == _money(duty_total)
    checks["cost"] &= res.objective_value == res.total_cost == _money(goods_total + shipping_total + duty_total)
    checks["feasible"] = True
    violations = [f"PO check failed: {key}" for key, ok in checks.items() if not ok]
    return Verification(passed=not violations, checks=checks, violations=violations)
