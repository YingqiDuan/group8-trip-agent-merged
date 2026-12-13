"""Runs one graph step for the UI: a new traveler message, or the answer to an approval.

Per call: connect to the two MCP servers (one session each, reused for every tool call in the
run), discover their tools, build the graph and run it. The servers themselves are long-lived
(agent/mcp_pool.py); MCP_TRANSPORT=stdio starts a fresh pair per call instead. State lives in the checkpointer,
keyed by thread_id, so a run that paused at the approval gate resumes where it stopped.

Assignment 6: every call is one logged, traced "turn" (agent/observability.py). If the models
are unavailable the traveler gets a fixed, safe message instead of an error page.
"""
import asyncio

from langchain_core.messages import AIMessage

from langchain.mcp import MCPAdapter
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from . import config, mcp_pool
from . import observability as obs
from .graph import build_graph
from .resilience import ModelUnavailable

DEGRADED_TEXT = ("I can't reach the planning model right now, so I can't answer safely. Nothing was booked "
                 "and your trip record is unchanged. Please try again in a minute.")


def new_checkpointer():
    return InMemorySaver()


async def _run(payload, thread_id: str, checkpointer):
    urls = mcp_pool.urls() if config.MCP_TRANSPORT == "http" else None   # long-lived servers, started once
    async with MCPAdapter(config.mcp_config(urls)) as adapter:
        tools = await adapter.list_tools()
        graph = build_graph(tools, checkpointer)
        run_config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 80}
        return await graph.ainvoke(payload, run_config)


def _traced_run(kind: str, payload, thread_id: str, checkpointer, user_text=None) -> dict:
    turn = obs.start_turn(kind, thread_id, user_text)
    try:
        result = asyncio.run(_run(payload, thread_id, checkpointer))
    except ModelUnavailable as exc:
        rec = turn.finish(error=exc)
        # A model failure can happen after a tool has already changed the trip.
        if any(e["name"] == "order_saved" for e in rec["events"]):
            text = ("Your booking was saved, but I couldn't finish my reply. "
                    "See the trip record for the confirmation.")
        elif any(c["tool"] in {"purchase", "save_itinerary", "update_profile", "set_trip_details"}
                 for c in rec["tool_calls"]):
            text = ("I couldn't finish my reply. Check your trip record and profile for changes "
                    "before trying again.")
        else:
            text = DEGRADED_TEXT
        return {"messages": [AIMessage(content=text, id="degraded-" + rec["trace_id"])], "trace": [],
                "check": {"ok": True, "problems": [], "facts_checked": 0, "note": "degraded reply"},
                "trace_id": rec["trace_id"], "degraded": True}
    except Exception as exc:
        rec = turn.finish(error=exc)
        exc.trace_id = rec["trace_id"]
        raise
    rec = turn.finish(result)
    return {**result, "trace_id": rec["trace_id"], "stage": rec.get("stage")}


def send_message(text: str, thread_id: str, checkpointer) -> dict:
    return _traced_run("message", {"user_text": text}, thread_id, checkpointer, user_text=text)


def resume(decision: dict, thread_id: str, checkpointer) -> dict:
    return _traced_run("resume", Command(resume=decision), thread_id, checkpointer,
                       user_text=(decision or {}).get("text") if isinstance(decision, dict) else None)


def pending_interrupt(result: dict):
    """The approval payload if the run paused at the gate, else None."""
    items = result.get("__interrupt__") or []
    if not items:
        return None
    first = items[0]
    return getattr(first, "value", first)
