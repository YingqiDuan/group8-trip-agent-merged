"""Offline tests for planner bookings, schedule protection and on-site changes."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import planner, trip_services as services


class TripServicesTests(unittest.TestCase):
    def setUp(self):
        places = [{"id": i, "name": f"Place {i}", "kind": "Museums" if i % 2 else "Parks",
                   "point": [37.78 + i/1000, -122.4]} for i in range(1, 16)]
        self.trip = planner.make_trip("san-francisco", date(2026, 12, 20), date(2026, 12, 22),
                                      2, 1, 500, ["Museums", "Parks"], 3, places)
        self.trip["expenses"] = {"2026-12-20": 25.0}
        self.first, self.second = [s["place_id"] for s in self.trip["itinerary"][:2]]
        self.quote = self.ticket(self.trip, self.second)

    def ticket(self, trip, pid):
        return services.review(trip, pid, services.offers(trip, pid)[0]["offer_id"], 3)

    def test_approval_price_and_scope_checks(self):
        before = json.dumps(self.trip)
        for pending, approved in [(None, True), (self.quote, False), (self.quote, "yes"),
                                  ({**self.quote, "trip_id": "wrong"}, True),
                                  ({**self.quote, "issued": 0}, True),
                                  ({**self.quote, "total_usd": 1}, True)]:
            with self.assertRaises(ValueError):
                services.purchase(self.trip, pending, approved=approved)
        changed = {**self.quote["offer"], "total_usd": 5}
        with patch.object(services, "offers", return_value=[changed]), self.assertRaises(ValueError):
            services.purchase(self.trip, self.quote, approved=True)
        with self.assertRaises(ValueError):
            services.purchase(services.delay(self.trip, self.second, 30), self.quote, approved=True)
        self.assertEqual(json.dumps(self.trip), before)

    def test_order_replays_and_cancellation_budget(self):
        second_quote = self.ticket(self.trip, self.second)
        result = services.purchase(self.trip, self.quote, approved=True)
        self.assertEqual(services.budget(result), (25, 40.32, 434.68))
        self.assertEqual(len(services.confirmed(result)), 1)
        self.assertIs(services.purchase(result, self.quote, approved=True), result)
        with self.assertRaises(ValueError):
            services.purchase(result, second_quote, approved=True)
        self.assertEqual(services.offers(result, self.second), [])
        order = result["orders"][0]
        self.assertTrue(order["confirmation"].startswith("SIM-"))
        self.assertIn(b"Simulated booking", planner.calendar_bytes(result))
        cancelled = services.cancel(result, order["order_id"])
        self.assertEqual(services.budget(cancelled), (25, 0, 475))
        self.assertEqual(services.confirmed(services.purchase(cancelled, self.quote, approved=True)), [])
        self.assertNotIn(b"Simulated booking", planner.calendar_bytes(cancelled))
        again = services.purchase(cancelled, self.ticket(cancelled, self.second), approved=True)
        self.assertEqual(len(services.confirmed(again)), 1)
        self.assertEqual(len(again["orders"]), 2)

    def test_hotel_for_group_and_one_day_trip(self):
        hotel = services.offers(self.trip)[0]
        self.assertEqual(hotel["nights"], 2)
        with self.assertRaises(ValueError):
            services.review(self.trip, None, hotel["offer_id"], 1)
        quote = services.review(self.trip, None, hotel["offer_id"], 2)
        result = services.purchase(self.trip, quote, approved=True)
        self.assertEqual(services.budget(result), (25, 533.12, -58.12))
        self.assertEqual(services.offers(result), [])
        self.assertIn(b"Simulated stay", planner.calendar_bytes(result))
        self.assertEqual(result["itinerary"], self.trip["itinerary"])
        day_trip = {**self.trip, "end_date": self.trip["start_date"]}
        self.assertEqual(services.offers(day_trip)[0]["check_out"], "2026-12-21")

    def test_on_site_preserves_timing_and_bookings(self):
        result = services.purchase(self.trip, self.quote, approved=True)
        for change in [lambda: services.skip(result, self.second),
                       lambda: services.delay(result, self.second, 30),
                       lambda: services.replace_stop(result, self.second, 15),
                       lambda: services.delay(result, self.first, 90)]:
            with self.assertRaises(ValueError):
                change()
        shifted = services.delay(result, self.first, 30)
        self.assertEqual(shifted["itinerary"][0]["time"], "10:00")
        self.assertEqual(shifted["itinerary"][1:], result["itinerary"][1:])
        skipped = services.skip(shifted, self.first)
        self.assertEqual(skipped["itinerary"], result["itinerary"][1:])
        self.assertEqual(planner.apply_plan(skipped, planner.day_plan(skipped)), skipped)
        self.assertIn(b"DTSTART:20261220T201500Z", planner.calendar_bytes(skipped))
        self.assertEqual(self.trip["itinerary"][0]["time"], "09:30")

    def test_alternatives_and_late_night(self):
        stop = self.trip["itinerary"][0]
        choices = services.nearby(self.trip, stop, 60, indoor=True)
        self.assertTrue(choices)
        self.assertTrue(all(p["kind"] == "Museums" and p["walk"] <= 60 for p in choices))
        self.assertEqual(services.nearby(self.trip, stop, 0), [])
        replaced = services.replace_stop(self.trip, self.first, choices[0]["id"])
        self.assertEqual(replaced["itinerary"][0]["time"], stop["time"])
        with self.assertRaises(ValueError):
            services.replace_stop(self.trip, self.first, self.second)
        single = {**self.trip, "itinerary": [{**stop, "time": "22:00", "end": "23:30"}]}
        with self.assertRaises(ValueError):
            services.delay(single, self.first, 30)
        with self.assertRaises(ValueError):
            services.skip(single, self.first)

    def test_locked_schedule_also_applies_to_ai(self):
        booked = services.purchase(self.trip, self.quote, approved=True)
        ids = planner.day_plan(booked)
        ids[booked["days"][0]].reverse()
        day = ids[booked["days"][0]]
        day[0], day[1] = day[1], day[0]
        with self.assertRaisesRegex(planner.InvalidPlan, "booked"):
            planner.apply_plan(booked, ids)
        with patch.object(planner, "_request_schedule", return_value=(json.dumps(ids), None)) as model:
            with self.assertRaisesRegex(planner.InvalidPlan, "booked"):
                planner.revise(booked, "Change the visit order")
            payload = json.loads(model.call_args.args[1])
            self.assertEqual(payload["fixed_visits"], [self.second])
            self.assertNotIn("orders", payload)


if __name__ == "__main__":
    unittest.main()
