"""Cross-version checks using the project graph and local test doubles, without a network."""
import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "fakes"), str(HERE.parents[1])]
TMP = tempfile.TemporaryDirectory(prefix="trip-merged-")
os.environ.update(TRIP_AGENT_STATE_DIR=str(Path(TMP.name) / "state"),
                  TRIP_AGENT_LOG_DIR=str(Path(TMP.name) / "logs"),
                  DEMO_MODE="1", MCP_TRANSPORT="stdio", WEATHER_LIVE="0", MODEL_BACKEND="api")
from agent import audit, config, guard, observability as obs, prompts, runner, store
from agent import cli_model
from agent.app_tools import APP_TOOLS
from langchain.mcp import MCPAdapter
from langchain_core.messages import HumanMessage
import booking_core

logging.getLogger("trip_agent").setLevel(logging.WARNING)


def reset(sid):
    config.use_session(sid)
    store.reset_demo("boston", {"now": "2026-11-04T10:00", "provider_scenario": "normal"})


def invoke(name, **kwargs):
    tool = next(t for t in APP_TOOLS if t.name == name)
    return json.loads(asyncio.run(tool.ainvoke(kwargs)))


class MergedFeatures(unittest.TestCase):
    def setUp(self):
        self.sid = self._testMethodName
        reset(self.sid)

    def tearDown(self):
        config.use_session(None)

    def test_partial_edit_preserves_other_days_and_confirmed_stops(self):
        original = store.trip()["itinerary"]
        stop = {"activity": "New England Aquarium", "place_id": "neaq", "date": "2026-11-20", "time": "11:00"}
        result = invoke("save_itinerary", stops=[stop])
        self.assertEqual(result["dates_replaced"], ["2026-11-20"])
        self.assertEqual(len(result["duplicates_on_other_days"]), 1)
        self.assertTrue(all(s in store.trip()["itinerary"] for s in original))
        invoke("save_itinerary", stops=[{**stop, "date": "2026-11-21", "time": "15:35"}])
        saved = store.trip()["itinerary"]
        self.assertEqual(len(saved), 2)
        self.assertEqual([s["date"] for s in saved if s["status"] == "planned"], ["2026-11-20"])
        self.assertEqual([s["place_id"] for s in saved if s["status"] == "booked"], ["mfa"])

    def test_profile_update_belongs_to_current_session(self):
        args = guard.check_tool_call("update_profile", {"field": "walking_limit_min", "value": "25"},
                                     {"user_text": "I can walk 25 minutes now."})
        self.assertEqual(invoke("update_profile", **args)["new"], 25)
        reset(self.sid + "_second")
        self.assertEqual(store.profile()["walking_limit_min"], 10)
        config.use_session(self.sid)
        self.assertEqual(store.profile()["walking_limit_min"], 25)

    def test_spanish_approval_and_timeout_leave_one_order_and_one_audit_chain(self):
        store.save_session({**store.session(), "provider_scenario": "timeout"})
        cp = runner.new_checkpointer()
        first = runner.send_message("Just book the cheapest hotel for our dates.", self.sid, cp)
        self.assertTrue(runner.pending_interrupt(first))
        result = runner.resume({"action": "message", "text": "¡Sí!"}, self.sid, cp)
        self.assertTrue(result["check"]["ok"])
        self.assertEqual(len(store.trip()["orders"]), 2)
        self.assertEqual(len(store.read_json(config.state_dir() / "provider_state.json")["orders"]), 2)
        self.assertEqual([json.loads(line)["event"] for line in audit.path().read_text().splitlines()],
                         ["approval_shown", "approval_decision", "purchase"])
        self.assertEqual(audit.verify(), {"ok": True, "entries": 3, "broken_at": None})
        rec = obs.load("turns.jsonl")[-1]
        self.assertEqual(rec["outcome"], "booked")
        self.assertEqual(rec["trace_id"], result["trace_id"])
        self.assertTrue(any(c["tool"] == "order_lookup" for c in rec["tool_calls"]))
        reset(self.sid + "_second")
        self.assertEqual(len(store.trip()["orders"]), 1)
        self.assertEqual(audit.verify()["entries"], 0)
        audit.log("scenario_started")
        config.use_session(self.sid)
        self.assertEqual(audit.verify()["entries"], 3)

    def test_trip_filter_inside_session(self):
        async def lookup():
            async with MCPAdapter(config.mcp_config()) as adapter:
                t = next(t for t in await adapter.list_tools() if t.name == "booking_order_lookup")
                args = guard.check_tool_call("order_lookup", {}, {"trip": store.trip()})
                ans = await t.ainvoke({"id": "lookup", "args": args})
                return json.loads(ans.content)
        p = config.state_dir() / "provider_state.json"
        provider = store.read_json(p)
        provider["orders"].append({"idempotency_key": "SEA-2026-11-off_t1-1", "status": "confirmed"})
        store.write_json(p, provider)
        answer = asyncio.run(lookup())
        self.assertEqual(answer["count"], 1)
        self.assertEqual(answer["orders"][0]["confirmation"], "MFA-7Q2K9")
        self.assertEqual(answer["trip_id"], store.trip()["trip_id"])

    def test_failed_order_recheck_stops_purchase(self):
        cp = runner.new_checkpointer()
        first = runner.send_message("Just book the cheapest hotel for our dates.", self.sid, cp)
        self.assertTrue(runner.pending_interrupt(first))
        with patch.object(booking_core, "order_lookup", side_effect=booking_core.ToolFailure("Unavailable")):
            result = runner.resume({"action": "confirm"}, self.sid, cp)
        self.assertEqual(len(store.trip()["orders"]), 1)
        self.assertTrue(any(t.get("result") == "order lookup unavailable" for t in result["trace"]))
        self.assertFalse(any(t["node"] == "purchase" for t in result["trace"]))

    def test_model_failure_after_confirmation_keeps_saved_order_visible(self):
        from agent.resilience import ModelUnavailable, ResilientModel
        cp = runner.new_checkpointer()
        first = runner.send_message("Just book the cheapest hotel for our dates.", self.sid, cp)
        self.assertTrue(runner.pending_interrupt(first))
        with patch.object(ResilientModel, "ainvoke", side_effect=ModelUnavailable("offline")):
            result = runner.resume({"action": "confirm"}, self.sid, cp)
        self.assertTrue(result["degraded"])
        self.assertEqual(len(store.trip()["orders"]), 2)
        self.assertIn("booking was saved", result["messages"][-1].content)
        self.assertTrue(audit.verify()["ok"])

    def test_release_uses_active_prompt(self):
        self.assertNotEqual(prompts.SYSTEM_PROMPT, prompts.SYSTEM_PROMPT_V4)
        rec = obs.start_turn("message", self.sid).rec["release"]
        self.assertEqual(rec["prompt"], "v5.2")
        self.assertEqual(rec["prompt_hash"], hashlib.sha256(
            (prompts.SYSTEM_PROMPT + prompts.ROUTER_PROMPT).encode()).hexdigest()[:10])
        self.assertIn("update_profile", prompts.SYSTEM_PROMPT)

    def test_cli_adapter_uses_configured_timeout_without_starting_cli(self):
        stub = cli_model.CLIChat(model="local-test", timeout=21, max_retries=1)
        with patch.object(cli_model, "run_cli", return_value="A museum visit.") as call:
            msg = asyncio.run(stub.bind_tools(APP_TOOLS).ainvoke([HumanMessage("Plan my day")]))
        self.assertEqual(msg.content, "A museum visit.")
        self.assertEqual(call.call_args.args[-3:], ("local-test", 21, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
