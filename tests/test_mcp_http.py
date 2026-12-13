"""Long-lived MCP servers over HTTP (agent/mcp_pool.py), with the real libraries and no API key:
sessions stay isolated, bad session ids are refused, a dead server is restarted.
    python tests/test_mcp_http.py
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ["TRIP_AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="http-state-")
os.environ["TRIP_AGENT_LOG_DIR"] = tempfile.mkdtemp(prefix="http-logs-")
os.environ["DEMO_MODE"] = "1"
os.environ["MCP_TRANSPORT"] = "http"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logging  # noqa: E402
import warnings  # noqa: E402

warnings.filterwarnings("ignore")
from agent import config, mcp_pool, runner, store  # noqa: E402  (agent first: it sets FastMCP's log level)
from langchain.mcp import MCPAdapter  # noqa: E402
from agent.text import parse_json_object  # noqa: E402

logging.getLogger("trip_agent").setLevel(logging.WARNING)
AQ = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}


async def _call(tool: str, args: dict, session: str):
    cfg = config.mcp_config(mcp_pool.urls())
    for server in cfg["mcpServers"].values():
        server["headers"] = {"x-trip-session": session}
    async with MCPAdapter(cfg) as adapter:
        t = next(t for t in await adapter.list_tools() if t.name.endswith(tool))
        msg = await t.ainvoke({"name": t.name, "args": args, "id": "test", "type": "tool_call"})
    text = msg.content if isinstance(msg.content, str) else " ".join(
        b.get("text", "") for b in msg.content if isinstance(b, dict))
    return getattr(msg, "status", "success") != "error", parse_json_object(text), text


def call(tool, args, session):
    return asyncio.run(_call(tool, args, session))


def test_sessions_read_their_own_state():
    config.use_session("alice")
    store.reset_demo("boston", {"now": "2026-11-21T13:05", "share_location": True, "location": AQ})
    config.use_session("bob")
    store.reset_demo("boston", {"now": "2026-11-04T10:00", "share_location": False, "location": None})
    ok_a, wa, _ = call("weather", {}, "alice")
    ok_b, wb, _ = call("weather", {}, "bob")
    assert ok_a and ok_b and wa["date"] == "2026-11-21" and wb["date"] == "2026-11-04", (wa, wb)
    ok, _, text = call("route", {"origin": "current", "destination": "mfa"}, "bob")
    assert not ok and "not shared" in text, text            # bob never shared a location


def test_bookings_stay_in_their_session():
    config.use_session("alice")
    cp = runner.new_checkpointer()
    r = runner.send_message("Just book the cheapest hotel for our dates.", "alice-book", cp)
    assert runner.pending_interrupt(r)
    runner.resume({"action": "confirm"}, "alice-book", cp)
    assert len(store.trip()["orders"]) == 2
    _, a, _ = call("order_lookup", {"offer_id": "off_h1", "trip_id": "BOS-2026-11"}, "alice")
    _, b, _ = call("order_lookup", {"offer_id": "off_h1", "trip_id": "BOS-2026-11"}, "bob")
    assert a["count"] == 1 and b["count"] == 0, (a, b)
    config.use_session("bob")
    assert len(store.trip()["orders"]) == 1


def test_bad_session_id_is_refused():
    ok, _, text = call("weather", {}, "../../etc")
    assert not ok and "Invalid session id" in text, text


def test_dead_server_is_restarted():
    starts = mcp_pool.STARTS["count"]
    proc, _ = mcp_pool._PROCS["travel"]
    proc.kill()
    proc.wait(timeout=5)
    ok, w, _ = call("weather", {"date": "2026-11-20"}, "alice")
    assert ok and w["summary"] == "Sunny and cool" and mcp_pool.STARTS["count"] == starts + 1


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    try:
        for fn in tests:
            fn()
            print("ok ", fn.__name__)
    finally:
        mcp_pool.stop()
    print(f"{len(tests)} HTTP-mode tests passed")
