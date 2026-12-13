"""MCP server "booking": a fictional provider sandbox (offers, purchase, order lookup).

purchase is annotated as destructive. The agent never receives it as a tool: only the
LangGraph purchase node calls it, after the traveler approves the summary.
"""
from fastmcp import FastMCP

import booking_core as core
from session_scope import run_scoped, serve

mcp = FastMCP("booking")


def read_only():
    return {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}


def _run(fn, *args, **kwargs):
    return run_scoped(core, fn, *args, **kwargs)   # the session's state folder; ToolFailure -> ToolError


@mcp.tool(annotations=read_only())
def offers_search(kind: str, city: str = "Boston", check_in: str | None = None, check_out: str | None = None,
                  date: str | None = None, place_id: str | None = None, guests: int = 2) -> dict:
    """Bookable offers, cheapest first. kind: "hotel" (use check_in/check_out "YYYY-MM-DD") or
    "ticket" (use date and optionally place_id). Totals include taxes and fees; each offer lists
    its cancellation terms and an offer_id for request_booking."""
    return _run(core.offers_search, kind, city, check_in, check_out, date, place_id, guests)


@mcp.tool(annotations=read_only())
def offer_get(offer_id: str) -> dict:
    """Fresh quote for one offer (used by the app to re-check before buying)."""
    return _run(core.offer_get, offer_id)


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": True})
def purchase(offer_id: str, quantity: int, idempotency_key: str, approved_total: float) -> dict:
    """Buy an offer. Idempotent per idempotency_key. Fails with PRICE_CHANGED if the total differs
    from approved_total, and may fail with TIMEOUT (then call order_lookup before any retry)."""
    return _run(core.purchase, offer_id, quantity, idempotency_key, approved_total)


@mcp.tool(annotations=read_only())
def order_lookup(idempotency_key: str | None = None, offer_id: str | None = None, trip_id: str | None = None) -> dict:
    """Existing orders for this trip, by idempotency_key or offer_id. The app fills in trip_id."""
    return _run(core.order_lookup, idempotency_key, offer_id, trip_id)


if __name__ == "__main__":
    serve(mcp)   # stdio, or --http PORT (see session_scope.py)
