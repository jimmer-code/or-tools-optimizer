"""Solver 2: Multi-Supplier PO Split & Customs/Shipping Optimizer using OR-Tools CP-SAT."""

from __future__ import annotations

import math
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
from ..verify_po_split import verify_po_split

MAX_DEMAND_SKUS = 100
MAX_SUPPLIERS = 50
MAX_TOTAL_OFFERS = 1000
MAX_TOTAL_DEMAND_QTY = 1_000_000
MAX_EXACT_PARCEL_SLOTS = 20
DUTY_BPS_SCALE = 10_000  # 0.01% precision on duty rate


class DemandItem(StrictModel):
    sku: str = Field(..., min_length=1, max_length=64)
    quantity: int = Field(..., ge=1, le=MAX_TOTAL_DEMAND_QTY)


class SupplierOffer(StrictModel):
    sku: str = Field(..., min_length=1, max_length=64)
    unit_price: float = Field(..., ge=0)
    moq: int = Field(default=0, ge=0, le=MAX_TOTAL_DEMAND_QTY)
    max_qty: int | None = Field(default=None, ge=0, le=MAX_TOTAL_DEMAND_QTY)
    weight_kg: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_offer(self) -> SupplierOffer:
        ensure_finite(self.unit_price, "unit_price")
        if self.weight_kg is not None:
            ensure_finite(self.weight_kg, "weight_kg")
        if self.max_qty is not None and self.max_qty < self.moq:
            raise ValueError(
                f"Offer for SKU '{self.sku}' has max_qty ({self.max_qty}) < moq ({self.moq})"
            )
        return self


class SupplierSpec(StrictModel):
    id: str = Field(..., min_length=1, max_length=64)
    lead_time_days: int = Field(..., ge=0, le=3650)
    fixed_shipping_cost: float = Field(default=0.0, ge=0)
    free_shipping_threshold: float | None = Field(default=None, ge=0)
    offers: list[SupplierOffer] = Field(..., min_length=1, max_length=MAX_TOTAL_OFFERS)

    @model_validator(mode="after")
    def validate_supplier(self) -> SupplierSpec:
        ensure_finite(self.fixed_shipping_cost, "fixed_shipping_cost")
        if self.free_shipping_threshold is not None:
            ensure_finite(self.free_shipping_threshold, "free_shipping_threshold")
        seen_skus: set[str] = set()
        for off in self.offers:
            if off.sku in seen_skus:
                raise ValueError(f"Supplier '{self.id}' has duplicate offer for SKU '{off.sku}'")
            seen_skus.add(off.sku)
        return self


class POSplitRequest(StrictModel):
    demands: list[DemandItem] = Field(..., min_length=1, max_length=MAX_DEMAND_SKUS)
    suppliers: list[SupplierSpec] = Field(..., min_length=1, max_length=MAX_SUPPLIERS)
    max_lead_time_days: int | None = Field(default=None, ge=0, le=3650)
    customs_parcel_cap_usd: float | None = Field(default=None, gt=0)
    parcel_shipping_cost: float = Field(default=0.0, ge=0)
    over_cap_duty_rate: float = Field(default=0.0, ge=0, le=5.0)
    time_limit_seconds: float = Field(
        default=DEFAULT_TIME_LIMIT_SECONDS,
        ge=MIN_TIME_LIMIT_SECONDS,
        le=MAX_TIME_LIMIT_SECONDS,
    )

    @model_validator(mode="after")
    def validate_request(self) -> POSplitRequest:
        ensure_finite(self.time_limit_seconds, "time_limit_seconds")
        ensure_finite(self.parcel_shipping_cost, "parcel_shipping_cost")
        ensure_finite(self.over_cap_duty_rate, "over_cap_duty_rate")
        if self.customs_parcel_cap_usd is not None:
            ensure_finite(self.customs_parcel_cap_usd, "customs_parcel_cap_usd")

        seen_demands: set[str] = set()
        for d in self.demands:
            if d.sku in seen_demands:
                raise ValueError(f"Duplicate demand SKU: {d.sku}")
            seen_demands.add(d.sku)
        total_qty = sum(d.quantity for d in self.demands)
        if total_qty > MAX_TOTAL_DEMAND_QTY:
            raise ValueError(
                f"Total demand quantity ({total_qty}) exceeds cap ({MAX_TOTAL_DEMAND_QTY})"
            )

        seen_sup: set[str] = set()
        total_offers = 0
        for s in self.suppliers:
            if s.id in seen_sup:
                raise ValueError(f"Duplicate supplier id: {s.id}")
            seen_sup.add(s.id)
            total_offers += len(s.offers)
        if total_offers > MAX_TOTAL_OFFERS:
            raise ValueError(f"Total supplier offers ({total_offers}) exceeds cap ({MAX_TOTAL_OFFERS})")
        return self


class LineAllocation(StrictModel):
    sku: str
    quantity: int
    unit_price: float
    line_subtotal: float
    weight_kg: float | None = None


class ParcelItem(StrictModel):
    sku: str
    quantity: int
    unit_price: float
    line_value: float


class ParcelBreakdown(StrictModel):
    parcel_index: int
    goods_value: float
    exceeds_cap: bool
    duty_cost: float
    shipping_cost: float
    total_parcel_cost: float
    items: list[ParcelItem]


class SupplierAllocation(StrictModel):
    supplier_id: str
    lead_time_days: int
    goods_subtotal: float
    fixed_shipping_cost: float
    free_shipping_applied: bool
    parcel_shipping_cost: float
    duty_cost: float
    total_supplier_cost: float
    items: list[LineAllocation]
    parcels: list[ParcelBreakdown] = Field(default_factory=list)


class POSplitResponse(SolverBaseResponse):
    allocations: list[SupplierAllocation] = Field(default_factory=list)
    total_goods_cost: float = 0.0
    total_shipping_cost: float = 0.0
    total_duty_cost: float = 0.0
    total_cost: float = 0.0
    cheapest_unit_baseline_cost: float | None = None
    single_supplier_baseline_cost: float | None = None
    single_supplier_baseline_id: str | None = None
    savings_vs_cheapest_unit_usd: float | None = None
    savings_vs_cheapest_unit_pct: float | None = None
    savings_vs_single_supplier_usd: float | None = None
    savings_vs_single_supplier_pct: float | None = None
    parcels_mode: Literal["none", "exact_mip", "capacity_bound_packed"] = "none"


def _round_money(val: Decimal | float) -> float:
    return float(Decimal(str(val)).quantize(Decimal("0.0001")))


def _pack_supplier_parcels_ffd(
    lines: list[dict[str, Any]],
    cap_int: int,
    parcel_ship_int: int,
    duty_bps: int,
    money_scale: int,
) -> tuple[list[ParcelBreakdown], int, int]:
    """Deterministically pack discrete items into under-cap parcels (<= cap_int) or 1 over-cap parcel.

    Evaluates keeping all items under-cap (when unit_price <= cap_int) using FFD vs placing
    items that cannot stay under-cap into a single over-cap parcel.
    Returns (parcels, total_parcel_ship_int, total_duty_int).
    """
    under_units: list[tuple[str, int]] = []
    over_counts: dict[str, int] = {}
    price_map: dict[str, int] = {}

    for ln in lines:
        sku = ln["sku"]
        p_int = ln["unit_price_int"]
        qty = ln["quantity"]
        price_map[sku] = p_int
        if qty <= 0:
            continue
        if p_int > cap_int:
            over_counts[sku] = over_counts.get(sku, 0) + qty
        else:
            under_units.extend([(sku, p_int)] * qty)

    # Sort descending by unit price for FFD
    under_units.sort(key=lambda t: (-t[1], t[0]))
    bins: list[tuple[int, dict[str, int]]] = []
    for sku, p_int in under_units:
        placed = False
        for idx, (used, contents) in enumerate(bins):
            if used + p_int <= cap_int:
                contents[sku] = contents.get(sku, 0) + 1
                bins[idx] = (used + p_int, contents)
                placed = True
                break
        if not placed:
            bins.append((p_int, {sku: 1}))

    parcels: list[ParcelBreakdown] = []
    total_ship_int = 0
    total_duty_int = 0
    p_idx = 0

    for used_val, contents in bins:
        p_items = [
            ParcelItem(
                sku=sku,
                quantity=qty,
                unit_price=from_scaled_int(price_map[sku], money_scale),
                line_value=from_scaled_int(price_map[sku] * qty, money_scale),
            )
            for sku, qty in sorted(contents.items())
        ]
        ship_val = from_scaled_int(parcel_ship_int, money_scale)
        goods_val = from_scaled_int(used_val, money_scale)
        total_ship_int += parcel_ship_int
        parcels.append(
            ParcelBreakdown(
                parcel_index=p_idx,
                goods_value=goods_val,
                exceeds_cap=False,
                duty_cost=0.0,
                shipping_cost=ship_val,
                total_parcel_cost=_round_money(Decimal(str(goods_val)) + Decimal(str(ship_val))),
                items=p_items,
            )
        )
        p_idx += 1

    if over_counts:
        over_val_int = sum(price_map[sku] * qty for sku, qty in over_counts.items())
        duty_int = (over_val_int * duty_bps + DUTY_BPS_SCALE // 2) // DUTY_BPS_SCALE
        total_ship_int += parcel_ship_int
        total_duty_int += duty_int
        p_items = [
            ParcelItem(
                sku=sku,
                quantity=qty,
                unit_price=from_scaled_int(price_map[sku], money_scale),
                line_value=from_scaled_int(price_map[sku] * qty, money_scale),
            )
            for sku, qty in sorted(over_counts.items())
        ]
        goods_val = from_scaled_int(over_val_int, money_scale)
        duty_val = _round_money(Decimal(over_val_int * duty_bps) / Decimal(money_scale * DUTY_BPS_SCALE))
        ship_val = from_scaled_int(parcel_ship_int, money_scale)
        parcels.append(
            ParcelBreakdown(
                parcel_index=p_idx,
                goods_value=goods_val,
                exceeds_cap=True,
                duty_cost=duty_val,
                shipping_cost=ship_val,
                total_parcel_cost=_round_money(
                    Decimal(str(goods_val)) + Decimal(str(duty_val)) + Decimal(str(ship_val))
                ),
                items=p_items,
            )
        )
    return parcels, total_ship_int, total_duty_int


def _evaluate_supplier_landed_cost(
    sup_info: dict[str, Any],
    qty_by_sku: dict[str, int],
    money_scale: int,
    cap_int: int | None,
    parcel_ship_int: int,
    duty_bps: int,
) -> float:
    """Evaluate exact landed cost for a fixed allocation to one supplier."""
    active_lines = [
        {"sku": sku, "quantity": q, "unit_price_int": sup_info["offers"][sku]["unit_price_int"]}
        for sku, q in qty_by_sku.items()
        if q > 0
    ]
    if not active_lines:
        return 0.0
    subtotal_int = sum(ln["unit_price_int"] * ln["quantity"] for ln in active_lines)
    free_thresh = sup_info["free_thresh_int"]
    if free_thresh is not None and subtotal_int >= free_thresh:
        fixed_ship_int = 0
    else:
        fixed_ship_int = sup_info["fixed_ship_int"]

    if cap_int is None:
        return from_scaled_int(subtotal_int + fixed_ship_int, money_scale)

    # Compare optimal single-shipment vs split-under-cap (FFD) when all items <= cap
    _, ffd_ship_int, ffd_duty_int = _pack_supplier_parcels_ffd(
        active_lines, cap_int, parcel_ship_int, duty_bps, money_scale
    )
    split_cost_bps = (subtotal_int + fixed_ship_int + ffd_ship_int) * DUTY_BPS_SCALE + (
        ffd_duty_int * DUTY_BPS_SCALE
    )
    # Single shipment option
    single_duty_bps = subtotal_int * duty_bps if subtotal_int > cap_int else 0
    single_cost_bps = (subtotal_int + fixed_ship_int + parcel_ship_int) * DUTY_BPS_SCALE + single_duty_bps
    best_bps = min(split_cost_bps, single_cost_bps)
    return float(Decimal(best_bps) / Decimal(money_scale * DUTY_BPS_SCALE))


def _compute_baselines(
    eligible_suppliers: list[dict[str, Any]],
    demand_map: dict[str, int],
    money_scale: int,
    cap_int: int | None,
    parcel_ship_int: int,
    duty_bps: int,
) -> tuple[float | None, float | None, str | None]:
    # 1. Single-supplier baseline (cheapest eligible supplier that can fill every SKU within MOQ/max_qty)
    best_single: float | None = None
    best_single_id: str | None = None
    for s in eligible_suppliers:
        can_fill = True
        qty_map: dict[str, int] = {}
        for sku, qty in demand_map.items():
            off = s["offers"].get(sku)
            if off is None or qty < off["moq"] or qty > off["upper"]:
                can_fill = False
                break
            qty_map[sku] = qty
        if not can_fill:
            continue
        cost = _evaluate_supplier_landed_cost(s, qty_map, money_scale, cap_int, parcel_ship_int, duty_bps)
        if best_single is None or cost < best_single:
            best_single = cost
            best_single_id = s["id"]

    # 2. Naive cheapest-unit baseline (pick cheapest unit_price eligible offer honoring MOQ/max_qty)
    by_sup: dict[str, dict[str, int]] = {}
    sup_lookup = {s["id"]: s for s in eligible_suppliers}
    feasible_cu = True
    for sku, qty in demand_map.items():
        candidates = [
            (s["offers"][sku]["unit_price_int"], s["id"])
            for s in eligible_suppliers
            if sku in s["offers"]
            and qty >= s["offers"][sku]["moq"]
            and qty <= s["offers"][sku]["upper"]
        ]
        if not candidates:
            feasible_cu = False
            break
        candidates.sort()
        chosen_sup = candidates[0][1]
        by_sup.setdefault(chosen_sup, {})[sku] = qty

    cheapest_unit_cost: float | None = None
    if feasible_cu:
        total_cu = sum(
            _evaluate_supplier_landed_cost(
                sup_lookup[sid], qmap, money_scale, cap_int, parcel_ship_int, duty_bps
            )
            for sid, qmap in by_sup.items()
        )
        cheapest_unit_cost = _round_money(total_cu)

    return cheapest_unit_cost, (_round_money(best_single) if best_single is not None else None), best_single_id


def optimize_po_split(request: POSplitRequest | dict[str, Any]) -> POSplitResponse:
    """Solve multi-supplier PO splitting with MOQs, free-shipping thresholds, and customs parcel caps."""
    start_ns = time.perf_counter_ns()
    req = request if isinstance(request, POSplitRequest) else POSplitRequest.model_validate(request)

    result = _solve(req, start_ns)
    result.verification = verify_po_split(req, result)
    return result


def _solve(req: POSplitRequest, start_ns: int) -> POSplitResponse:
    demand_map = {d.sku: d.quantity for d in req.demands}
    money_values: list[float] = [req.parcel_shipping_cost]
    if req.customs_parcel_cap_usd is not None:
        money_values.append(req.customs_parcel_cap_usd)
    for s in req.suppliers:
        money_values.append(s.fixed_shipping_cost)
        if s.free_shipping_threshold is not None:
            money_values.append(s.free_shipping_threshold)
        for off in s.offers:
            money_values.append(off.unit_price)

    money_scale, _ = choose_exact_scale(money_values, min_scale=100, max_scaled_value=10_000_000_000)

    cap_int = (
        to_scaled_int(req.customs_parcel_cap_usd, money_scale, "floor")
        if req.customs_parcel_cap_usd is not None
        else None
    )
    parcel_ship_int = to_scaled_int(req.parcel_shipping_cost, money_scale, "ceil")
    duty_bps = to_scaled_int(req.over_cap_duty_rate, DUTY_BPS_SCALE, "exact")

    eligible_suppliers: list[dict[str, Any]] = []
    for s in req.suppliers:
        if req.max_lead_time_days is not None and s.lead_time_days > req.max_lead_time_days:
            continue
        offers_dict: dict[str, dict[str, Any]] = {}
        for off in s.offers:
            if off.sku not in demand_map:
                continue
            upper = demand_map[off.sku] if off.max_qty is None else min(demand_map[off.sku], off.max_qty)
            if upper < off.moq or upper == 0:
                continue
            offers_dict[off.sku] = {
                "unit_price_int": to_scaled_int(off.unit_price, money_scale, "exact"),
                "unit_price_raw": off.unit_price,
                "moq": off.moq,
                "upper": upper,
                "weight_kg": off.weight_kg,
            }
        if not offers_dict:
            continue
        eligible_suppliers.append(
            {
                "id": s.id,
                "lead_time_days": s.lead_time_days,
                "fixed_ship_int": to_scaled_int(s.fixed_shipping_cost, money_scale, "exact"),
                "fixed_ship_raw": s.fixed_shipping_cost,
                "free_thresh_int": (
                    to_scaled_int(s.free_shipping_threshold, money_scale, "ceil")
                    if s.free_shipping_threshold is not None
                    else None
                ),
                "free_thresh_raw": s.free_shipping_threshold,
                "offers": offers_dict,
            }
        )

    # Quick feasibility check: can eligible suppliers supply total demand for every SKU?
    for sku, req_qty in demand_map.items():
        max_avail = sum(s["offers"][sku]["upper"] for s in eligible_suppliers if sku in s["offers"])
        if max_avail < req_qty:
            return POSplitResponse(
                status="INFEASIBLE",
                solve_time_ms=elapsed_ms(start_ns),
                message=f"Insufficient eligible supply for SKU '{sku}': required {req_qty}, available {max_avail}",
            )

    model = cp_model.CpModel()
    q_vars: dict[tuple[int, str], cp_model.IntVar] = {}
    act_offer: dict[tuple[int, str], cp_model.IntVar] = {}
    act_sup: list[cp_model.IntVar] = []
    subtotal_exprs: list[cp_model.LinearExpr] = []
    fixed_ship_exprs: list[cp_model.LinearExpr] = []
    pays_fixed_vars: list[cp_model.IntVar | None] = []

    parcel_mode: Literal["none", "exact_mip", "capacity_bound_packed"] = "none"
    # Decide exact MIP parcel packing vs capacity bound
    if cap_int is not None:
        max_needed_parcels = 0
        for s in eligible_suppliers:
            under_cap_max_val = sum(
                off["unit_price_int"] * off["upper"]
                for off in s["offers"].values()
                if off["unit_price_int"] <= cap_int
            )
            under_cap_max_qty = sum(
                off["upper"] for off in s["offers"].values() if off["unit_price_int"] <= cap_int
            )
            if under_cap_max_val > 0 and cap_int > 0:
                est_p = min(under_cap_max_qty, math.ceil(under_cap_max_val / cap_int) + len(s["offers"]))
                max_needed_parcels = max(max_needed_parcels, est_p)
        if max_needed_parcels <= MAX_EXACT_PARCEL_SLOTS:
            parcel_mode = "exact_mip"
        else:
            parcel_mode = "capacity_bound_packed"

    total_cost_bps_terms: list[Any] = []
    parcel_vars_z: dict[tuple[int, int, str], cp_model.IntVar] = {}
    parcel_used_vars: dict[tuple[int, int], cp_model.IntVar] = {}
    over_qty_vars: dict[tuple[int, str], cp_model.IntVar] = {}
    over_used_vars: dict[int, cp_model.IntVar] = {}
    num_under_vars: dict[int, cp_model.IntVar] = {}

    for s_idx, s in enumerate(eligible_suppliers):
        sup_active = model.NewBoolVar(f"sup_{s_idx}")
        act_sup.append(sup_active)
        s_offer_vars: list[cp_model.IntVar] = []
        s_sub_terms: list[Any] = []
        max_sup_subtotal = 0

        for sku, off in s["offers"].items():
            qv = model.NewIntVar(0, off["upper"], f"q_{s_idx}_{sku}")
            av = model.NewBoolVar(f"ao_{s_idx}_{sku}")
            q_vars[(s_idx, sku)] = qv
            act_offer[(s_idx, sku)] = av
            s_offer_vars.append(av)

            if off["moq"] > 0:
                model.Add(qv >= off["moq"] * av)
            else:
                model.Add(qv >= av)
            model.Add(qv <= off["upper"] * av)
            model.Add(av <= sup_active)

            s_sub_terms.append(off["unit_price_int"] * qv)
            max_sup_subtotal += off["unit_price_int"] * off["upper"]

        model.Add(sup_active <= sum(s_offer_vars))
        subtotal_var = model.NewIntVar(0, max_sup_subtotal, f"sub_{s_idx}")
        model.Add(subtotal_var == sum(s_sub_terms))
        subtotal_exprs.append(subtotal_var)
        total_cost_bps_terms.append(subtotal_var * DUTY_BPS_SCALE)

        # Fixed shipping with optional free-shipping threshold
        if s["fixed_ship_int"] == 0:
            fixed_ship_exprs.append(0)
            pays_fixed_vars.append(None)
        elif s["free_thresh_int"] is None:
            fixed_ship_exprs.append(s["fixed_ship_int"] * sup_active)
            pays_fixed_vars.append(sup_active)
            total_cost_bps_terms.append(s["fixed_ship_int"] * DUTY_BPS_SCALE * sup_active)
        else:
            pays = model.NewBoolVar(f"pays_ship_{s_idx}")
            pays_fixed_vars.append(pays)
            model.Add(pays <= sup_active)
            # If active and not paying shipping, subtotal must meet free shipping threshold
            model.Add(subtotal_var >= s["free_thresh_int"] * (sup_active - pays))
            fixed_ship_exprs.append(s["fixed_ship_int"] * pays)
            total_cost_bps_terms.append(s["fixed_ship_int"] * DUTY_BPS_SCALE * pays)

        # Customs parcel cap splitting
        if cap_int is not None:
            over_used = model.NewBoolVar(f"over_used_{s_idx}")
            over_used_vars[s_idx] = over_used
            model.Add(over_used <= sup_active)

            over_val_terms: list[Any] = []
            under_val_terms: list[Any] = []
            eligible_under_skus = [
                sku for sku, off in s["offers"].items() if off["unit_price_int"] <= cap_int
            ]

            if parcel_mode == "exact_mip":
                under_cap_max_val = sum(
                    s["offers"][sku]["unit_price_int"] * s["offers"][sku]["upper"]
                    for sku in eligible_under_skus
                )
                under_cap_max_qty = sum(s["offers"][sku]["upper"] for sku in eligible_under_skus)
                if under_cap_max_val > 0 and cap_int > 0:
                    p_slots = min(
                        MAX_EXACT_PARCEL_SLOTS,
                        under_cap_max_qty,
                        math.ceil(under_cap_max_val / cap_int) + len(eligible_under_skus),
                    )
                else:
                    p_slots = 0

                p_used_list: list[cp_model.IntVar] = []
                for p in range(p_slots):
                    pu = model.NewBoolVar(f"pu_{s_idx}_{p}")
                    parcel_used_vars[(s_idx, p)] = pu
                    p_used_list.append(pu)
                    model.Add(pu <= sup_active)
                    if p > 0:
                        model.Add(parcel_used_vars[(s_idx, p - 1)] >= pu)

                    p_val_terms: list[Any] = []
                    p_qty_terms: list[Any] = []
                    for sku in eligible_under_skus:
                        off = s["offers"][sku]
                        # Max units of sku that fit in one under-cap parcel
                        max_in_parcel = (
                            off["upper"]
                            if off["unit_price_int"] == 0
                            else min(off["upper"], cap_int // off["unit_price_int"])
                        )
                        if max_in_parcel <= 0:
                            continue
                        zv = model.NewIntVar(0, max_in_parcel, f"z_{s_idx}_{p}_{sku}")
                        parcel_vars_z[(s_idx, p, sku)] = zv
                        model.Add(zv <= max_in_parcel * pu)
                        p_val_terms.append(off["unit_price_int"] * zv)
                        p_qty_terms.append(zv)
                    if p_val_terms:
                        model.Add(sum(p_val_terms) <= cap_int * pu)
                        model.Add(pu <= sum(p_qty_terms))
                    else:
                        model.Add(pu == 0)

                for sku, off in s["offers"].items():
                    ov = model.NewIntVar(0, off["upper"], f"ov_{s_idx}_{sku}")
                    over_qty_vars[(s_idx, sku)] = ov
                    model.Add(ov <= off["upper"] * over_used)
                    z_sum = sum(
                        parcel_vars_z[(s_idx, p, sku)]
                        for p in range(p_slots)
                        if (s_idx, p, sku) in parcel_vars_z
                    )
                    model.Add(z_sum + ov == q_vars[(s_idx, sku)])
                    over_val_terms.append(off["unit_price_int"] * ov)

                if over_val_terms:
                    model.Add(over_used <= sum(over_qty_vars[(s_idx, sku)] for sku in s["offers"]))
                    over_val_expr = sum(over_val_terms)
                    total_cost_bps_terms.append(over_val_expr * duty_bps)
                else:
                    model.Add(over_used == 0)

                num_under_expr = sum(p_used_list)
                total_cost_bps_terms.append(parcel_ship_int * DUTY_BPS_SCALE * (num_under_expr + over_used))
            else:
                # Capacity lower bound mode (large quantities exceeding exact slot cap)
                max_under_parcels = math.ceil(max_sup_subtotal / cap_int) if cap_int > 0 else 0
                num_under = model.NewIntVar(0, max_under_parcels, f"nu_{s_idx}")
                num_under_vars[s_idx] = num_under
                model.Add(num_under <= max_under_parcels * sup_active)

                for sku, off in s["offers"].items():
                    ov = model.NewIntVar(0, off["upper"], f"ov_{s_idx}_{sku}")
                    over_qty_vars[(s_idx, sku)] = ov
                    model.Add(ov <= off["upper"] * over_used)
                    if off["unit_price_int"] <= cap_int:
                        uv = model.NewIntVar(0, off["upper"], f"uv_{s_idx}_{sku}")
                        model.Add(uv + ov == q_vars[(s_idx, sku)])
                        under_val_terms.append(off["unit_price_int"] * uv)
                    else:
                        model.Add(ov == q_vars[(s_idx, sku)])
                    over_val_terms.append(off["unit_price_int"] * ov)

                model.Add(sum(under_val_terms) <= num_under * cap_int)
                model.Add(over_used <= sum(over_qty_vars[(s_idx, sku)] for sku in s["offers"]))
                total_cost_bps_terms.append(sum(over_val_terms) * duty_bps)
                total_cost_bps_terms.append(parcel_ship_int * DUTY_BPS_SCALE * (num_under + over_used))

    # Demand satisfaction
    for sku, req_qty in demand_map.items():
        vars_for_sku = [
            q_vars[(s_idx, sku)]
            for s_idx in range(len(eligible_suppliers))
            if (s_idx, sku) in q_vars
        ]
        model.Add(sum(vars_for_sku) == req_qty)

    model.Minimize(sum(total_cost_bps_terms))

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
        return POSplitResponse(
            status=status_map.get(cp_status, "INFEASIBLE"),  # type: ignore[arg-type]
            solve_time_ms=elapsed_ms(start_ns),
            parcels_mode=parcel_mode,
            message="No supplier allocation satisfies demand, MOQ, max quantity, and lead-time constraints.",
        )

    # Extract allocations
    allocations: list[SupplierAllocation] = []
    total_goods = Decimal("0")
    total_ship = Decimal("0")
    total_duty = Decimal("0")

    for s_idx, s in enumerate(eligible_suppliers):
        if solver.Value(act_sup[s_idx]) == 0:
            continue
        lines: list[LineAllocation] = []
        raw_lines_for_pack: list[dict[str, Any]] = []
        sup_goods_int = 0
        for sku, off in sorted(s["offers"].items()):
            q = int(solver.Value(q_vars[(s_idx, sku)]))
            if q <= 0:
                continue
            line_sub_int = off["unit_price_int"] * q
            sup_goods_int += line_sub_int
            lines.append(
                LineAllocation(
                    sku=sku,
                    quantity=q,
                    unit_price=off["unit_price_raw"],
                    line_subtotal=from_scaled_int(line_sub_int, money_scale),
                    weight_kg=(
                        round(off["weight_kg"] * q, 6) if off["weight_kg"] is not None else None
                    ),
                )
            )
            raw_lines_for_pack.append(
                {"sku": sku, "quantity": q, "unit_price_int": off["unit_price_int"]}
            )

        if not lines:
            continue

        free_applied = (
            s["free_thresh_int"] is not None and sup_goods_int >= s["free_thresh_int"]
        )
        sup_fixed_ship_int = 0 if free_applied else s["fixed_ship_int"]

        parcels: list[ParcelBreakdown] = []
        sup_parcel_ship_dec = Decimal("0")
        sup_duty_dec = Decimal("0")

        if cap_int is not None:
            if parcel_mode == "exact_mip":
                p_idx = 0
                for p in range(MAX_EXACT_PARCEL_SLOTS):
                    if (s_idx, p) not in parcel_used_vars or solver.Value(parcel_used_vars[(s_idx, p)]) == 0:
                        continue
                    p_items: list[ParcelItem] = []
                    p_val_int = 0
                    for sku in sorted(s["offers"]):
                        zv = parcel_vars_z.get((s_idx, p, sku))
                        if zv is None:
                            continue
                        zq = int(solver.Value(zv))
                        if zq <= 0:
                            continue
                        up_int = s["offers"][sku]["unit_price_int"]
                        p_val_int += up_int * zq
                        p_items.append(
                            ParcelItem(
                                sku=sku,
                                quantity=zq,
                                unit_price=from_scaled_int(up_int, money_scale),
                                line_value=from_scaled_int(up_int * zq, money_scale),
                            )
                        )
                    if not p_items:
                        continue
                    g_val = from_scaled_int(p_val_int, money_scale)
                    sh_val = from_scaled_int(parcel_ship_int, money_scale)
                    sup_parcel_ship_dec += Decimal(str(sh_val))
                    parcels.append(
                        ParcelBreakdown(
                            parcel_index=p_idx,
                            goods_value=g_val,
                            exceeds_cap=False,
                            duty_cost=0.0,
                            shipping_cost=sh_val,
                            total_parcel_cost=_round_money(Decimal(str(g_val)) + Decimal(str(sh_val))),
                            items=p_items,
                        )
                    )
                    p_idx += 1

                if solver.Value(over_used_vars[s_idx]) == 1:
                    o_items: list[ParcelItem] = []
                    o_val_int = 0
                    for sku in sorted(s["offers"]):
                        oq = int(solver.Value(over_qty_vars[(s_idx, sku)]))
                        if oq <= 0:
                            continue
                        up_int = s["offers"][sku]["unit_price_int"]
                        o_val_int += up_int * oq
                        o_items.append(
                            ParcelItem(
                                sku=sku,
                                quantity=oq,
                                unit_price=from_scaled_int(up_int, money_scale),
                                line_value=from_scaled_int(up_int * oq, money_scale),
                            )
                        )
                    if o_items:
                        g_val = from_scaled_int(o_val_int, money_scale)
                        taxable = o_val_int if o_val_int > cap_int else 0
                        d_dec = Decimal(taxable * duty_bps) / Decimal(money_scale * DUTY_BPS_SCALE)
                        d_val = _round_money(d_dec)
                        sh_val = from_scaled_int(parcel_ship_int, money_scale)
                        sup_parcel_ship_dec += Decimal(str(sh_val))
                        sup_duty_dec += d_dec
                        parcels.append(
                            ParcelBreakdown(
                                parcel_index=p_idx,
                                goods_value=g_val,
                                exceeds_cap=o_val_int > cap_int,
                                duty_cost=d_val,
                                shipping_cost=sh_val,
                                total_parcel_cost=_round_money(
                                    Decimal(str(g_val)) + d_dec + Decimal(str(sh_val))
                                ),
                                items=o_items,
                            )
                        )
            else:
                # Re-pack chosen under/over quantities deterministically into real verified discrete parcels
                under_lines = []
                over_lines = []
                for ln in raw_lines_for_pack:
                    sku = ln["sku"]
                    oq = int(solver.Value(over_qty_vars[(s_idx, sku)]))
                    uq = ln["quantity"] - oq
                    if uq > 0:
                        under_lines.append({**ln, "quantity": uq})
                    if oq > 0:
                        over_lines.append({**ln, "quantity": oq})
                under_parcels, u_ship_int, _ = _pack_supplier_parcels_ffd(
                    under_lines, cap_int, parcel_ship_int, duty_bps, money_scale
                )
                parcels.extend(under_parcels)
                sup_parcel_ship_dec += Decimal(u_ship_int) / Decimal(money_scale)
                if over_lines:
                    o_val_int = sum(ln["unit_price_int"] * ln["quantity"] for ln in over_lines)
                    o_items = [
                        ParcelItem(
                            sku=ln["sku"],
                            quantity=ln["quantity"],
                            unit_price=from_scaled_int(ln["unit_price_int"], money_scale),
                            line_value=from_scaled_int(
                                ln["unit_price_int"] * ln["quantity"], money_scale
                            ),
                        )
                        for ln in sorted(over_lines, key=lambda x: x["sku"])
                    ]
                    g_val = from_scaled_int(o_val_int, money_scale)
                    taxable = o_val_int if o_val_int > cap_int else 0
                    d_dec = Decimal(taxable * duty_bps) / Decimal(money_scale * DUTY_BPS_SCALE)
                    d_val = _round_money(d_dec)
                    sh_val = from_scaled_int(parcel_ship_int, money_scale)
                    sup_parcel_ship_dec += Decimal(str(sh_val))
                    sup_duty_dec += d_dec
                    parcels.append(
                        ParcelBreakdown(
                            parcel_index=len(parcels),
                            goods_value=g_val,
                            exceeds_cap=o_val_int > cap_int,
                            duty_cost=d_val,
                            shipping_cost=sh_val,
                            total_parcel_cost=_round_money(
                                Decimal(str(g_val)) + d_dec + Decimal(str(sh_val))
                            ),
                            items=o_items,
                        )
                    )

        sup_goods_dec = Decimal(sup_goods_int) / Decimal(money_scale)
        sup_fixed_dec = Decimal(sup_fixed_ship_int) / Decimal(money_scale)
        sup_total_dec = sup_goods_dec + sup_fixed_dec + sup_parcel_ship_dec + sup_duty_dec

        total_goods += sup_goods_dec
        total_ship += sup_fixed_dec + sup_parcel_ship_dec
        total_duty += sup_duty_dec

        allocations.append(
            SupplierAllocation(
                supplier_id=s["id"],
                lead_time_days=s["lead_time_days"],
                goods_subtotal=_round_money(sup_goods_dec),
                fixed_shipping_cost=_round_money(sup_fixed_dec),
                free_shipping_applied=free_applied,
                parcel_shipping_cost=_round_money(sup_parcel_ship_dec),
                duty_cost=_round_money(sup_duty_dec),
                total_supplier_cost=_round_money(sup_total_dec),
                items=lines,
                parcels=parcels,
            )
        )

    total_cost_dec = total_goods + total_ship + total_duty
    total_cost = _round_money(total_cost_dec)

    cu_base, ss_base, ss_id = _compute_baselines(
        eligible_suppliers, demand_map, money_scale, cap_int, parcel_ship_int, duty_bps
    )

    sav_cu = _round_money(cu_base - total_cost) if cu_base is not None else None
    sav_cu_pct = (
        round((sav_cu / cu_base) * 100.0, 2) if (sav_cu is not None and cu_base and cu_base > 0) else None
    )
    sav_ss = _round_money(ss_base - total_cost) if ss_base is not None else None
    sav_ss_pct = (
        round((sav_ss / ss_base) * 100.0, 2) if (sav_ss is not None and ss_base and ss_base > 0) else None
    )

    status_str: SolveStatus = "OPTIMAL" if cp_status == cp_model.OPTIMAL else "FEASIBLE"
    return POSplitResponse(
        status=status_str,
        solve_time_ms=elapsed_ms(start_ns),
        objective_value=total_cost,
        allocations=allocations,
        total_goods_cost=_round_money(total_goods),
        total_shipping_cost=_round_money(total_ship),
        total_duty_cost=_round_money(total_duty),
        total_cost=total_cost,
        cheapest_unit_baseline_cost=cu_base,
        single_supplier_baseline_cost=ss_base,
        single_supplier_baseline_id=ss_id,
        savings_vs_cheapest_unit_usd=sav_cu,
        savings_vs_cheapest_unit_pct=sav_cu_pct,
        savings_vs_single_supplier_usd=sav_ss,
        savings_vs_single_supplier_pct=sav_ss_pct,
        parcels_mode=parcel_mode,
    )
