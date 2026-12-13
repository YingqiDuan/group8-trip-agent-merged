"""Offline tests for the Assignment 6 production features (no API key, no network):
fallback model, degraded reply, tool timeout, per-session isolation, redaction, cost,
turn logs, metrics and health signals.   python tests/offline/test_production.py
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["TRIP_AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="prod-state-")
os.environ["TRIP_AGENT_LOG_DIR"] = LOG = tempfile.mkdtemp(prefix="prod-logs-")
os.environ["DEMO_MODE"] = "0"
os.environ["MCP_TRANSPORT"] = "stdio"   # the fake MCPAdapter in fakes/ stands in for the servers
os.environ["FALLBACK_MODEL"] = "claude-fallback-test"   # not "haiku": the fake script treats haiku as the router
os.environ["TOOL_TIMEOUT_S"] = "0.2"
sys.path[:0] = [str(HERE / "fakes"), str(HERE.parents[1])]

import langchain_anthropic as fake_llm  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

from agent import config, graph, runner, store  # noqa: E402
from agent import observability as obs  # noqa: E402

PASSED = []


def test(fn):
    fn()
    PASSED.append(fn.__name__)
    print("ok ", fn.__name__)
    return fn


def turns():
    return obs.load("turns.jsonl", Path(LOG))


def onsite_session():
    store.reset_demo("boston", {"now": "2026-11-21T13:05", "share_location": True,
                                "location": {"label": "aq", "lat": 42.3591, "lon": -71.0498}})


@test
def fallback_model_answers_when_primary_fails():
    def script(model, messages, tools, tool_choice):
        if "haiku" in model:
            return AIMessage(content='{"stage": "plan", "missing": [], "reason": "x"}')
        if model == config.AGENT_MODEL:
            raise ConnectionError("overloaded")
        return AIMessage(content="Fallback here. Which day should I start with?",
                         usage_metadata={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100})
    fake_llm.SCRIPT = script
    onsite_session()
    r = runner.send_message("What should we do this afternoon?", "t-fallback", runner.new_checkpointer())
    rec = turns()[-1]
    assert rec["trace_id"] == r["trace_id"]
    assert rec["fallbacks"] == 1 and rec["outcome"] == "replied", rec
    assert any(e["name"] == "model_fallback" for e in rec["events"])
    assert [c["ok"] for c in rec["model_calls"] if c["role"] != "router"] == [False, True]


@test
def degraded_reply_when_all_models_fail():
    def script(model, messages, tools, tool_choice):
        raise TimeoutError("down")
    fake_llm.SCRIPT = script
    onsite_session()
    before = json.dumps(store.trip(), sort_keys=True)
    r = runner.send_message("Any museum open now?", "t-down", runner.new_checkpointer())
    assert r["degraded"] and "Nothing was booked" in r["messages"][-1].content
    rec = turns()[-1]
    assert rec["outcome"] == "degraded" and rec["error"]["type"] == "ModelUnavailable"
    assert any(e["name"] == "router_default" for e in rec["events"])     # router degraded to "plan" first
    assert json.dumps(store.trip(), sort_keys=True) == before              # trip record untouched


@test
def tool_timeout_is_reported_as_timeout():
    class Slow:
        name = "booking_purchase"
        async def ainvoke(self, call):
            await asyncio.sleep(1)
    obs.start_turn("message", "t-tool")
    ok, data, text = asyncio.run(graph.call_tool(Slow(), {"offer_id": "x"}))
    assert not ok and text.startswith("TIMEOUT"), text     # purchase() then runs order_lookup before any retry
    assert obs.current().rec["tool_calls"][-1] == {"server": "booking", "tool": "purchase", "ms":
                                                   obs.current().rec["tool_calls"][-1]["ms"], "ok": False, "error": "TIMEOUT"}


@test
def sessions_do_not_share_trips():
    config.use_session("alice")
    store.reset_demo("boston")
    store.set_details(budget_usd=1234)
    config.use_session("bob")
    store.reset_demo("new")
    assert store.trip().get("budget_usd") != 1234
    assert "sessions" in config.mcp_config()["mcpServers"]["travel"]["env"]["TRIP_AGENT_STATE_DIR"]
    config.use_session("alice")
    assert store.trip()["budget_usd"] == 1234
    config.use_session(None)


@test
def redaction_and_cost():
    t = obs.redact("card 4111 1111 1111 1111, mail a.b@x.com, call (617) 555-0182, order 1234567890123")
    assert "[card]" in t and "[email]" in t and "[phone]" in t and "4111" not in t
    usage = {"input": 10_000, "output": 1_000, "cache_read": 8_000, "cache_write": 0}
    # Sonnet 5.5: 2,000 fresh x $2 + 8,000 cached x $0.10 + 1,000 out x $10, per million
    assert obs.cost_usd("claude-sonnet-5-5", usage) == round((2000 * 2 + 8000 * 0.10 + 1000 * 10) / 1e6, 6)


@test
def metrics_and_health_from_logs():
    obs.record_feedback(turns()[0]["trace_id"], 1)
    obs.record_feedback(turns()[1]["trace_id"], 0, "too slow, email me at x@y.com")
    fb = obs.load("feedback.jsonl", Path(LOG))
    assert fb[-1]["comment"].endswith("[email]")
    m = obs.compute_metrics(turns(), fb)
    assert m["turns"] >= 2 and m["fallback_rate"] > 0 and m["error_rate"] > 0 and m["thumbs_up_rate"] == 0.5
    rows = {r["signal"]: r["status"] for r in obs.health(m)}
    assert rows["Errored or degraded turns"] == "page" and rows["Thumbs-up rate"] == "page"
    assert len(rows) == len(obs.HEALTH_RULES) == 9


@test
def task_success_counts_settled_approvals():
    rel = {"approval": "approved by the traveler"}
    log = [{**rel, "outcome": "booked"}, {**rel, "outcome": "booked"},
           {**rel, "outcome": "awaiting_approval"},          # price rose: card back, not a failure
           {**rel, "outcome": "degraded"},                   # approved but nothing bought
           {"approval": "not approved", "outcome": "replied"}]
    m = obs.compute_metrics(log, [])
    assert m["approval_to_booking_rate"] == round(2 / 3, 3)
    row = next(r for r in obs.health(m) if r["signal"].startswith("Task success"))
    assert row["status"] == "page"


@test
def metrics_by_release_and_day():
    def rec(app, prompt, day, ms, ok, tid):
        return {"type": "turn", "kind": "message", "ts": f"{day}T10:00:00", "trace_id": tid, "latency_ms": ms,
                "release": {"app": app, "prompt": prompt, "agent_model": "m", "demo_mode": False},
                "validator": {"ok": True, "first_try": ok}, "tokens": {"input": 0, "output": 0, "cache_read": 0,
                                                                       "cache_write": 0}}
    log = [rec("a1", "v4.1", "2026-12-01", 1000, True, "t1"), rec("a1", "v4.1", "2026-12-01", 3000, False, "t2"),
           rec("a2", "v4.2", "2026-12-02", 500, True, "t3")]
    fb = [{"trace_id": "t3", "score": 1}, {"trace_id": "t2", "score": 0}]
    by_rel = obs.metrics_by(log, fb, obs.release_of)
    old, new = by_rel["a1, prompt v4.1, m"], by_rel["a2, prompt v4.2, m"]
    assert old["turns"] == 2 and old["validator_first_try_rate"] == 0.5 and old["thumbs_up_rate"] == 0.0
    assert new["turns"] == 1 and new["validator_first_try_rate"] == 1.0 and new["thumbs_up_rate"] == 1.0
    assert list(obs.metrics_by(log, fb, obs.day_of)) == ["2026-12-01", "2026-12-02"]
    paused = {**rec("a2", "v4.2", "2026-12-02", 900, False, "t4"), "stage": "book", "outcome": "awaiting_approval",
              "validator": {"ok": None, "first_try": False}}
    booked = {**rec("a2", "v4.2", "2026-12-02", 1200, True, "t5"), "stage": "book", "outcome": "booked"}
    stage = obs.compute_metrics([paused, booked], [])["by_stage"]["book"]
    assert stage["turns"] == 2 and stage["first_try_rate"] == 1.0    # the paused turn had no reply to check


print(f"{len(PASSED)} production tests passed")
