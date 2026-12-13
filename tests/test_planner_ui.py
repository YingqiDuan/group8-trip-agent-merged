"""Run with app dependencies installed. Local Streamlit tests with no remote calls."""
import json
import logging
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent import config, live_offers, observability as obs, planner, planner_metrics as metrics


def click(app, label):
    next(b for b in app.button if b.label == label).click().run()
    assert not app.exception, app.exception


def page(name):
    app = AppTest.from_file(str(ROOT / name), default_timeout=20).run()
    assert not app.exception, app.exception
    return app


class PlannerUITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = dict(STATE_DIR=Path(tmp.name) / "state", LOG_DIR=Path(tmp.name) / "logs",
                        APP_ACCESS_CODE="", ADMIN_PASSWORD="", IS_GEMINI=True, DEMO_MODE=False,
                        KEY_NAME="GEMINI_API_KEY", AGENT_MODEL="gemini-3.1-flash-lite")
        places = [{"id": n, "kind": "Parks", "point": [37.78, -122.41], "name": f"Park {n}"}
                  for n in range(1, 30)]
        for change in [patch.multiple(config, **settings), patch.object(obs.log, "level", logging.WARNING),
                       patch.dict(os.environ, {"GEMINI_API_KEY": "test-only", "TRIP_AGENT_PRACTICE": "0"}),
                       patch.object(planner, "find_places", return_value=places),
                       patch.object(planner, "forecast", return_value={})]:
            change.start()
            self.addCleanup(change.stop)
        from agent import planner_ui
        for func in (planner_ui._places, planner_ui._weather):
            func.clear()
            self.addCleanup(func.clear)

    def test_build_rate_edit_adjust_and_dashboard(self):
        app = page("app.py")
        self.assertEqual(obs.load(metrics.LOG), [])
        next(r for r in app.radio if r.label == "Stops per day").set_value(8)

        def duplicate(system, prompt, schedule, *args):
            stops = list(schedule.values())
            stops[1][0] = stops[0][0]
            return json.dumps(schedule), {"input_tokens": 1500, "output_tokens": 200}

        with patch.object(planner, "_request_schedule", side_effect=duplicate):
            click(app, "Build itinerary")
        self.assertTrue(app.warning)
        self.assertEqual(len(app.session_state.active_plan["itinerary"]), 24)
        app.feedback[0].set_value(1).run()
        app.run()
        next(r for r in app.radio if r.label == "Day").set_value(app.session_state.active_plan["days"][1]).run()
        click(app, "Save trip")
        click(app, "Apply changes")
        click(app, "Undo last change")
        app.download_button[0].click().run()
        stats = metrics.summarize(obs.load(metrics.LOG))
        self.assertEqual((stats["requests"], stats["up_rate"], stats["ratings"]), (1, 1.0, 1))
        self.assertEqual(stats["reasons"], {"Duplicate stop": 1})
        self.assertEqual(stats["actions"], {"Save": 1, "Manual edit": 1, "Undo": 1, "Calendar export": 1})
        self.assertEqual(stats["tools"]["Weather"]["calls"], 1)

        def adjust(system, prompt, schedule, *args):
            first = list(schedule)[0]
            schedule[first] = schedule[first][:2]
            return json.dumps(schedule), {"input_tokens": 1500, "output_tokens": 200}

        with patch.object(planner, "_request_schedule", side_effect=adjust):
            for _ in range(2):
                app.text_input[0].set_value("private preference")
                click(app, "Update itinerary")
        self.assertEqual(len(app.session_state.active_plan["itinerary"]), 18)
        with patch.object(planner, "_request_schedule", side_effect=TimeoutError("private failure")):
            app.text_input[0].set_value("private preference")
            click(app, "Update itinerary")
        self.assertTrue(app.warning)
        click(app, "+ New trip")
        app.checkbox[0].uncheck()
        click(app, "Build itinerary")
        records = obs.load(metrics.LOG)
        self.assertNotIn("private", json.dumps(records))
        m = metrics.summarize(records)
        self.assertEqual(m["outcomes"], {"Local fallback": 1, "Success": 2, "No change": 1, "Failed": 1})
        self.assertEqual((m["requests"], m["ai_calls"], m["checked"]), (5, 4, 3))
        self.assertEqual((m["fallback_rate"], m["ai_error_rate"]), (1, 0.25))

        # Put one request in another hour to exercise the time series.
        next(r for r in records if r["type"] == "planner_request")["ts"] = (
            datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        (config.LOG_DIR / metrics.LOG).write_text("".join(json.dumps(r) + "\n" for r in records))
        dashboard = page("pages/1_Ops_metrics.py")
        self.assertEqual({x.label: x.value for x in dashboard.metric}["Requests"], "5")
        self.assertIn("Duplicate stop", dashboard.dataframe[0].value.to_string())
        dashboard.checkbox[0].check().run()
        self.assertEqual(len(dashboard.dataframe[0].value), 2)
        dashboard.select_slider[0].set_value(1).run()
        self.assertEqual({x.label: x.value for x in dashboard.metric}["Requests"], "4")
        click(dashboard, "Refresh")
        dashboard.radio[0].set_value("Boston demo").run()
        self.assertFalse(dashboard.exception)
        self.assertTrue(any("No turns" in x.value for x in dashboard.info))
        self.assertEqual(len(obs.load(metrics.LOG)), len(records))

    def local_plan(self):
        app = page("app.py")
        app.checkbox[0].uncheck()
        click(app, "Build itinerary")
        return app

    def test_live_checkout_and_budget(self):
        app = self.local_plan()
        trip = app.session_state.active_plan
        app.segmented_control[0].select("Bookings").run()
        deal = {"deal_url": "https://www.trivago.com/offer?example=abc", "currency": "USD",
                "advertiser": "Sample provider", "price_per_stay": "$150"}
        hotel = {"arrival": trip["start_date"], "departure": trip["end_date"], "deals": [deal],
                 "accommodation_name": "Sample hotel"}
        data = {"accommodations": [hotel, dict(hotel, accommodation_name="Second hotel")]}
        with patch.object(live_offers, "_search", return_value=data):
            click(app, "Search live offers")
        with patch.object(live_offers, "compare", return_value=(0, "estimate", {"input_tokens": 100, "output_tokens": 20})):
            click(app, "Compare with AI")
        self.assertTrue(any("AI pick" in x.value for x in app.info))
        self.assertEqual(sum(x.value == "Sample hotel" for x in app.text), 1)
        click(app, "Review AI pick")
        self.assertNotIn("orders", app.session_state.active_plan)
        link = next(b for b in app.get("link_button") if b.proto.label == "Approve and open trivago")
        self.assertEqual(link.proto.url, deal["deal_url"])
        self.assertFalse(any(b.label == "Record booking" for b in app.button))
        # Exercise the approval callback without opening a real checkout.
        from agent import live_booking_ui
        state = app.session_state
        with patch.object(live_booking_ui.st, "session_state", state):
            live_booking_ui._approve("wrong")
            self.assertFalse(state.booking_review["opened"])
            live_booking_ui._approve(state.booking_review["token"])
            self.assertTrue(state.booking_review["opened"])
        app.run()
        self.assertNotIn("orders", app.session_state.active_plan)
        app.segmented_control[0].select("Itinerary").run()
        app.segmented_control[0].select("Bookings").run()
        next(x for x in app.number_input if x.label == "Final total in USD").set_value(167.5)
        click(app, "Record booking")
        self.assertTrue(app.warning)
        self.assertNotIn("orders", app.session_state.active_plan)
        next(x for x in app.checkbox if x.label.startswith("I completed")).check()
        click(app, "Record booking")
        self.assertEqual(app.session_state.active_plan["orders"][0]["total_usd"], 167.5)
        self.assertTrue(any("$167.50 in recorded bookings" in x.value for x in app.caption))
        click(app, "Save trip")
        click(app, "Remove record")
        click(app, "Remove local record")
        self.assertFalse(app.session_state.active_plan["orders"])
        records = obs.load(metrics.LOG)
        self.assertNotIn("Sample hotel", json.dumps(records))
        self.assertNotIn("example=abc", json.dumps(records))
        stats = metrics.summarize(records)
        self.assertEqual((stats["comparisons"], stats["input"], stats["output"]), (1, 100, 20))
        dashboard = page("pages/1_Ops_metrics.py")
        self.assertEqual({x.label: x.value for x in dashboard.metric}["Recorded by travelers"], "1")

    def test_live_tickets_failure_does_not_use_practice_prices(self):
        app = self.local_plan()
        click(app, "Book a visit")
        with patch.object(live_offers, "_search", side_effect=live_offers.SearchError("Provider unavailable")):
            click(app, "Search live offers")
        self.assertTrue(any("Provider unavailable" in x.value for x in app.warning))
        self.assertFalse(any(b.label.startswith("Review") for b in app.button))
        self.assertTrue(any(b.proto.label == "Search Viator" for b in app.get("link_button")))
        stop = app.session_state.active_plan["itinerary"][0]
        visit = dict(title=stop["activity"] + " Admission", code="V", fromPrice=10,
                     clickOffToLander="https://www.viator.com/example")
        with patch.object(live_offers, "_search", return_value={"experiences": [visit]}):
            click(app, "Search live offers")
        click(app, "Review offer")
        self.assertTrue(any(b.proto.label == "Approve and open Viator" for b in app.get("link_button")))
        click(app, "Back to offers")
        self.assertNotIn("orders", app.session_state.active_plan)
        click(app, "Review offer")
        app.session_state.booking_review["opened"] = True
        app.run()
        click(app, "Leave without recording")
        self.assertEqual(app.radio(key="booking_kind").value, "Tickets & tours")
        self.assertFalse(app.session_state.active_plan.get("orders"))

    @patch.dict(os.environ, {"TRIP_AGENT_PRACTICE": "1"})
    def test_approval_cancel_reload_and_visit_shortcut(self):
        app = self.local_plan()
        click(app, "Book a visit")
        self.assertEqual(app.segmented_control[0].value, "Bookings")
        self.assertEqual(app.radio(key="booking_kind").value, "Tickets & tours")
        self.assertEqual(app.selectbox(key="booking_stop").value, app.session_state.active_plan["itinerary"][0]["place_id"])
        app.number_input(key="booking_qty").set_value(1).run()
        click(app, "Review booking")
        self.assertNotIn("orders", app.session_state.active_plan)
        click(app, "Back to offers")
        self.assertEqual(app.radio(key="booking_kind").value, "Tickets & tours")
        self.assertEqual(app.number_input(key="booking_qty").value, 1)
        self.assertNotIn("orders", app.session_state.active_plan)
        click(app, "Review booking")
        click(app, "Confirm simulated purchase")
        app.run()
        self.assertEqual(len(app.session_state.active_plan["orders"]), 1)
        self.assertEqual(app.session_state.active_plan["itinerary"][0]["status"], "booked")
        self.assertFalse(any(b.label == "Undo last change" for b in app.button))
        app.radio(key="booking_kind").set_value("Hotels").run()
        click(app, "Review booking")
        click(app, "Confirm simulated purchase")
        self.assertEqual(len(app.session_state.active_plan["orders"]), 2)
        click(app, "Save trip")
        click(app, "+ New trip")
        click(app, next(b.label for b in app.button if b.label.startswith("San Francisco")))
        self.assertEqual(len(app.session_state.active_plan["orders"]), 2)
        click(app, "Manage booking")
        click(app, "Cancel booking")
        click(app, "Confirm cancellation")
        self.assertEqual(app.session_state.active_plan["orders"][0]["status"], "cancelled")
        self.assertEqual(app.session_state.active_plan["itinerary"][0]["status"], "planned")
        m = metrics.summarize(obs.load(metrics.LOG))
        self.assertEqual(m["actions"]["Booking confirmed"], 2)
        self.assertEqual(m["actions"]["Booking cancelled"], 1)
        self.assertNotIn("Park 1", (config.LOG_DIR / metrics.LOG).read_text())
        dashboard = page("pages/1_Ops_metrics.py")
        numbers = {x.label: x.value for x in dashboard.metric}
        self.assertEqual((numbers["Confirmed"], numbers["Cancelled"], numbers["Approval → booking"]), ("2", "1", "100%"))

    def test_on_site_actions_and_undo(self):
        app = self.local_plan()
        initial = app.session_state.active_plan
        app.segmented_control[0].select("Help on site").run()
        click(app, "Replace stop")
        self.assertNotEqual(initial["itinerary"][0], app.session_state.active_plan["itinerary"][0])
        self.assertEqual(app.segmented_control[0].value, "Itinerary")
        click(app, "Undo last change")
        self.assertEqual(app.session_state.active_plan, initial)
        app.segmented_control[0].select("Help on site").run()
        next(r for r in app.radio if r.label == "What happened?").set_value("Running late").run()
        click(app, "Apply delay")
        self.assertEqual(app.session_state.active_plan["itinerary"][0]["time"], "10:00")
        app.segmented_control[0].select("Help on site").run()
        click(app, "Skip this stop")
        self.assertEqual(len(app.session_state.active_plan["itinerary"]), 8)
        self.assertEqual(app.session_state.active_plan["itinerary"][0]["time"], "12:45")

    def test_lookup_failure_and_empty_view(self):
        self.assertTrue(page("pages/1_Ops_metrics.py").info)
        app = page("app.py")
        with patch.object(planner, "find_places", side_effect=OSError("private")):
            click(app, "Build itinerary")
        self.assertTrue(app.error)
        m = metrics.summarize(obs.load(metrics.LOG))
        self.assertEqual(m["ai_calls"], 0)
        self.assertEqual(m["tools"]["Nearby places"]["errors"], 1)
        self.assertEqual(m["reasons"], {"Place lookup failed": 1})


if __name__ == "__main__":
    unittest.main()
