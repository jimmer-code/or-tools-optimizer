"""Shared schemas, constants, validation rules, and exact integer scaling helpers."""

from __future__ import annotations

import math
import time
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SolveStatus = Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "MODEL_INVALID", "UNKNOWN"]

DEFAULT_TIME_LIMIT_SECONDS = 5.0
MIN_TIME_LIMIT_SECONDS = 0.1
MAX_TIME_LIMIT_SECONDS = 15.0


class StrictModel(BaseModel):
    """Base Pydantic model rejecting unknown fields so typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class Verification(StrictModel):
    """Post-solve feasibility checks against the original request."""

    passed: bool = False
    checks: dict[str, bool] = Field(default_factory=dict)
    violations: list[str] = Field(default_factory=list)


class SolverBaseResponse(StrictModel):
    status: SolveStatus
    solve_time_ms: float = Field(..., ge=0)
    objective_value: float | None = None
    message: str | None = None
    verification: Verification = Field(default_factory=Verification)


def elapsed_ms(start_ns: int) -> float:
    return round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 2)


def ensure_finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


def decimal_places(value: float | int) -> int:
    """Return the number of significant fractional decimal digits of a finite number."""
    d = Decimal(str(value)).normalize()
    exp = d.as_tuple().exponent
    if not isinstance(exp, int) or exp >= 0:
        return 0
    return -exp


def choose_exact_scale(
    values: list[float | int],
    *,
    min_scale: int = 1,
    max_scaled_value: int = 100_000_000,
) -> tuple[int, bool]:
    """Choose a power-of-10 integer scale factor for values.

    Returns (scale, is_exact). If scaling losslessly would exceed max_scaled_value,
    returns the largest power-of-10 that keeps max(|v|) * scale <= max_scaled_value
    and is_exact=False so callers can apply conservative ceil/floor rounding.
    """
    nonzero = [abs(v) for v in values if v != 0]
    if not nonzero:
        return max(min_scale, 1), True

    max_abs = max(Decimal(str(v)) for v in nonzero)
    needed_dec = max((decimal_places(v) for v in nonzero), default=0)
    min_dec = 0
    ms = max(min_scale, 1)
    while ms >= 10:
        min_dec += 1
        ms //= 10
    target_dec = max(needed_dec, min_dec)

    if max_abs * (Decimal(10) ** target_dec) <= Decimal(max_scaled_value):
        return 10**target_dec, True

    # Fall back to largest power of 10 within bound
    best_dec = 0
    for d in range(target_dec, -1, -1):
        if max_abs * (Decimal(10) ** d) <= Decimal(max_scaled_value):
            best_dec = d
            break
    return 10**best_dec, False


def to_scaled_int(value: float | int, scale: int, mode: str = "exact") -> int:
    """Convert a numeric value to a scaled integer using Decimal arithmetic."""
    scaled = Decimal(str(value)) * Decimal(scale)
    if mode == "ceil":
        return int(scaled.to_integral_value(rounding=ROUND_CEILING))
    if mode == "floor":
        return int(scaled.to_integral_value(rounding=ROUND_FLOOR))
    # exact / nearest
    rounded = scaled.to_integral_value()
    if abs(scaled - rounded) > Decimal("1e-9"):
        return int(scaled.to_integral_value(rounding=ROUND_CEILING))
    return int(rounded)


def from_scaled_int(value: int, scale: int) -> float:
    """Convert a scaled integer back to a clean float without binary drift."""
    return float(Decimal(value) / Decimal(scale))
