"""Dual-mode Apify Pay-Per-Event (PPE) Batch Actor & Standby MCP/REST entry point."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import anyio
import uvicorn
from apify import Actor
from pydantic import ValidationError

from .app import TOOL_BY_NAME, ChargeOutcome, create_app

logger = logging.getLogger("or_tools_optimizer.apify")

OPERATION_ALIASES: dict[str, str] = {
    "bin_packing_3d": "optimize_bin_packing_3d",
    "bin-packing-3d": "optimize_bin_packing_3d",
    "optimize_bin_packing_3d": "optimize_bin_packing_3d",
    "po_split": "optimize_po_split",
    "po-split": "optimize_po_split",
    "optimize_po_split": "optimize_po_split",
    "shift_roster": "optimize_shift_roster",
    "shift-roster": "optimize_shift_roster",
    "optimize_shift_roster": "optimize_shift_roster",
    "vrp": "optimize_vrp",
    "cvrptw": "optimize_vrp",
    "optimize_vrp": "optimize_vrp",
}


async def _charge_via_actor(event_name: str) -> ChargeOutcome:
    """Charge a single Apify PPE event safely.

    CRITICAL: Never treat {charged_count: 0, event_charge_limit_reached: False}
    (unpriced local/test run) as budget exhaustion; only stop when
    event_charge_limit_reached is strictly True.
    """
    try:
        res = await Actor.charge(event_name=event_name, count=1)
        limit_reached = bool(getattr(res, "event_charge_limit_reached", False)) is True
        charged_count = int(getattr(res, "charged_count", 0) or 0)
        return ChargeOutcome(charged_count=charged_count, limit_reached=limit_reached)
    except Exception:
        logger.warning("Actor.charge failed for event '%s'; continuing uncharged only if not live limit.", event_name, exc_info=True)
        return ChargeOutcome(charged_count=0, limit_reached=False)


def _extract_operation_and_payload(actor_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw_op = actor_input.get("operation") or "bin_packing_3d"
    if not isinstance(raw_op, str) or raw_op.strip().lower() not in OPERATION_ALIASES:
        raise ValueError(
            f"Unsupported operation '{raw_op}'. Expected one of: "
            "bin_packing_3d, po_split, shift_roster, vrp."
        )
    tool_name = OPERATION_ALIASES[raw_op.strip().lower()]

    if isinstance(actor_input.get("payload"), dict):
        return tool_name, actor_input["payload"]

    # Convenience: allow passing solver fields directly at top level alongside `operation`
    payload = {k: v for k, v in actor_input.items() if k not in ("operation", "payload")}
    return tool_name, payload


async def run_batch_actor() -> None:
    """Execute a single batch optimization run and push the result to the default dataset."""
    async with Actor:
        start_charge = await _charge_via_actor("apify-actor-start")
        if start_charge.limit_reached is True:
            await Actor.push_data(
                {
                    "status": "CHARGE_LIMIT_REACHED",
                    "event": "apify-actor-start",
                    "message": "Pay-per-event charge limit reached at actor startup.",
                }
            )
            return

        actor_input = await Actor.get_input() or {}
        if not isinstance(actor_input, dict):
            raise ValueError("Actor input must be a JSON object.")

        tool_name, raw_payload = _extract_operation_and_payload(actor_input)
        spec = TOOL_BY_NAME[tool_name]

        try:
            parsed = spec.request_model.model_validate(raw_payload)
        except ValidationError as exc:
            await Actor.push_data(
                {
                    "operation": tool_name,
                    "status": "VALIDATION_ERROR",
                    "errors": exc.errors(),
                }
            )
            await Actor.fail(status_message=f"Invalid input for {tool_name}")
            return

        solve_charge = await _charge_via_actor(spec.event_name)
        if solve_charge.limit_reached is True:
            await Actor.push_data(
                {
                    "operation": tool_name,
                    "status": "CHARGE_LIMIT_REACHED",
                    "event": spec.event_name,
                    "message": f"Pay-per-event charge limit reached for '{spec.event_name}'.",
                }
            )
            return

        result = await anyio.to_thread.run_sync(spec.solver_fn, parsed)
        record = {
            "operation": tool_name,
            "event": spec.event_name,
            "chargedCount": solve_charge.charged_count,
            **result.model_dump(),
        }
        await Actor.push_data(record)


async def run_standby_server() -> None:
    """Run the Standby Streamable HTTP MCP & REST server with Apify PPE billing enabled."""
    port = int(os.environ.get("ACTOR_WEB_SERVER_PORT") or os.environ.get("PORT") or "8080")
    host = os.environ.get("HOST") or "0.0.0.0"

    async with Actor:
        standby_app = create_app(charge_fn=_charge_via_actor)
        config = uvicorn.Config(standby_app, host=host, port=port, log_level="info")
        server = uvicorn.Server(config)
        await server.serve()


def is_standby_mode() -> bool:
    return os.environ.get("APIFY_META_ORIGIN", "").upper() == "STANDBY"


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    if is_standby_mode():
        asyncio.run(run_standby_server())
    else:
        asyncio.run(run_batch_actor())


if __name__ == "__main__":
    main()
