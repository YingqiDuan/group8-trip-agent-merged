"""Offline checks for planner telemetry and the boundaries between request, AI and validation."""
import json
import logging
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import config, observability as obs, planner, planner_metrics as metrics


class PlannerMetricsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for change in [patch.object(config, "LOG_DIR", Path(tmp.name)),
                       patch.object(config, "AGENT_MODEL", "gemini-3.1-flash-lite"),
                       patch.object(obs.log, "level", logging.WARNING)]:
            change.start()
            self.addCleanup(change.stop)
        config.use_session("private-id")
        self.addCleanup(config.use_session, None)
        places = [{"id": n, "name": "private-venue", "kind": "Parks", "point": [37.78, -122.41]}
                  for n in range(1, 7)]
        self.trip = planner.make_trip("san-francisco", date(2026, 4, 5), date(2026, 4, 6), 2, 0,
                                      500, ["Parks"], 3, places)
        self.schedule = planner.day_plan(self.trip)

    def submit(self, answer, initial=True):
        usage = {"input_tokens": 1000, "output_tokens": 100, "input_token_details": {"cache_read": 100}}
        with metrics.PlanRequest("Build" if initial else "Adjust", True) as run:
            with patch.object(planner, "_request_schedule", return_value=(json.dumps(answer), usage)):
                try:
                    run.result(planner.revise(self.trip, "private-preferences", initial=initial, run=run))
                except planner.InvalidPlan as exc:
                    run.ai_failure(exc, fallback=initial)
                    if initial:
                        run.result(self.trip)
        return run.trace_id

    def test_rejected_schedule_is_billable_and_distinct_from_call_error(self):
        d1, d2 = self.trip["days"]
        trace = self.submit({d1: [1, 2, 3], d2: [3, 4, 5]})
        self.submit(self.schedule)
        self.submit({d1: [1, 2], d2: [99]}, initial=False)
        with metrics.PlanRequest("Adjust", True) as run:
            try:
                with run.model_call():
                    raise TimeoutError("private-exception")
            except TimeoutError as exc:
                run.ai_failure(exc)
        with metrics.PlanRequest("Build", False) as local:
            local.result(self.trip)
        with metrics.PlanRequest("Build", True) as failed:
            failed.fail("Place lookup failed")
        metrics.feedback(trace, 0)
        metrics.feedback("outside-window", 1)
        rows = obs.load(metrics.LOG)
        m = metrics.summarize(rows)
        self.assertEqual((m["requests"], m["sessions"], m["ai_calls"], m["checked"]), (6, 1, 4, 3))
        self.assertEqual((m["valid_rate"], m["ai_error_rate"], m["fallback_rate"]), (0.333, 0.25, 0.5))
        self.assertEqual(m["outcomes"], {"Success": 2, "Local fallback": 1, "Failed": 3})
        self.assertEqual(m["reasons"], {"Duplicate stop": 1, "Timeout": 1, "Unknown stop": 1, "Place lookup failed": 1})
        self.assertEqual((m["input"], m["output"], m["priced"]), (3000, 300, 3))
        self.assertAlmostEqual(m["cost_usd"], 3 * round((900 * 0.25 + 100 * 0.025 + 100 * 1.5) / 1e6, 6))
        self.assertEqual((m["ratings"], m["up_rate"]), (1, 0))
        self.assertEqual(rows[0]["stops"], 6)
        self.assertFalse(rows[0]["valid"])
        self.assertNotIn("private-", json.dumps(rows))
        self.assertNotIn("gemini", json.dumps(rows).lower())
        self.assertEqual(obs.load("turns.jsonl"), [])
        self.assertEqual(obs.load("feedback.jsonl"), [])

    def test_empty_window_and_non_planning_actions(self):
        self.assertIsNone(metrics.summarize([])["up_rate"])
        with metrics.lookup("Nearby places"):
            pass
        with self.assertRaises(OSError), metrics.lookup("Weather"):
            raise OSError("offline")
        metrics.activity("Save")
        m = metrics.summarize(obs.load(metrics.LOG))
        self.assertEqual(m["requests"], 0)
        self.assertEqual(m["tools"]["Weather"]["errors"], 1)
        self.assertEqual(m["actions"]["Save"], 1)
        for key in ("up_rate", "ai_error_rate", "valid_rate", "fallback_rate", "cost_usd", "ai_p95_ms"):
            self.assertIsNone(m[key])

    def test_unknown_price_is_not_reported_as_free(self):
        with patch.object(config, "AGENT_MODEL", "unpriced"):
            self.submit(self.schedule)
        m = metrics.summarize(obs.load(metrics.LOG))
        self.assertEqual(m["input"], 1000)
        self.assertIsNone(m["cost_usd"])


if __name__ == "__main__":
    unittest.main()
