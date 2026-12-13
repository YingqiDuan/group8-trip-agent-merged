"""Offline checks for live provider mappings and local booking records."""
import json
import sys
import time
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import live_offers as live, planner, trip_services as services


class LiveOfferTests(unittest.TestCase):
    def setUp(self):
        places = [{"id": i, "name": f"Museum {i}", "kind": "Museums",
                   "point": [37.78 + i / 1000, -122.4]} for i in range(1, 16)]
        self.trip = planner.make_trip("san-francisco", date(2026, 12, 20), date(2026, 12, 22),
                                      2, 1, 500, ["Museums"], 3, places)
        self.trip["expenses"] = {"2026-12-20": 25}
        self.stop = self.trip["itinerary"][0]
        self.pid = self.stop["place_id"]
        self.deal = dict(currency="USD", price_per_stay="$234.50", price_per_night="$117.25",
                         advertiser="Example", deal_url="https://www.trivago.com/deal?opaque=test",
                         price_attributes=[{"id": "freeCancellation"}])
        self.hotel = dict(arrival="2026-12-20", departure="2026-12-22", accommodation_name="Hotel A",
                          deals=[self.deal], latitude=37.78, longitude=-122.4)
        self.visit = dict(title=self.stop["activity"] + " Entry", fromPrice=14.75, code="A",
                          clickOffToLander="https://www.viator.com/tour?opaque=test", freeCancellation=True)

    def hotels(self, *properties):
        with patch.object(live, "_search", return_value={"accommodations": list(properties)}) as search:
            offers = live.hotel_offers(self.trip, 2, [8])
        args = search.call_args.args[2]
        self.assertEqual((args["currency"], args["children_ages"], args["rooms"], args["adults"]), ("USD", "8", 2, 2))
        return offers

    def tours(self, *items):
        with patch.object(live, "_search", return_value={"experiences": list(items)}) as search:
            offers = live.activity_offers(self.trip, self.pid, 3, "sid")
        args = search.call_args.args[2]
        self.assertEqual((args["startDate"], args["endDate"]), (self.stop["date"], self.stop["date"]))
        self.assertIn(self.stop["activity"], args["searchTerm"])
        return offers

    def test_hotel_rate_for_entire_stay(self):
        self.hotel["deals"] = [dict(self.deal, price_per_stay="$299"), self.deal,
                               dict(self.deal, price_per_stay="$1", currency="EUR"),
                               dict(self.deal, price_per_stay="$2", deal_url="https://other.example/")]
        offers = self.hotels(self.hotel, self.hotel, dict(self.hotel, departure="2026-12-23"))
        self.assertEqual(len(offers), 1)
        self.assertEqual((offers[0]["estimate"], offers[0]["nightly"]), (234.5, 117.25))
        self.assertTrue(offers[0]["free_cancel"])
        self.assertEqual(live.stay_dates(dict(self.trip, end_date="2026-12-20")), ("2026-12-20", "2026-12-21"))
        with patch.object(live, "_search") as search:
            for ages in ([], [18], [True], [1, 2]):
                with self.assertRaises(live.SearchError):
                    live.hotel_offers(self.trip, 1, ages)
            search.assert_not_called()

    def test_no_priced_results_and_link_validation(self):
        self.assertEqual(self.hotels(dict(self.hotel, deals=[])), [])
        for value in [None, "NaN", -2, "inf", "ask"]:
            self.assertEqual(self.tours(dict(self.visit, fromPrice=value)), [])
        self.assertEqual(self.tours(dict(self.visit, currency="CAD")), [])
        for url in ["https://www.viator.com.evil.example/", "https://viator.com@other.example/",
                    "http://viator.com/", "https://trivago.com/", None, "javascript:void(0)"]:
            self.assertFalse(live.trusted_link(url, "Viator"))
            self.assertFalse(self.tours(dict(self.visit, clickOffToLander=url)))

    def test_venue_match_and_starting_prices(self):
        other = dict(self.visit, title="City tour", code="B", fromPrice=7)
        offers = self.tours(other, self.visit, self.visit)
        self.assertEqual([o["venue_match"] for o in offers], [True, False])
        self.assertEqual([o["estimate"] for o in offers], [44.25, 21])
        generate = Mock(return_value=('{"pick": 1, "strength":"venue_match"}', {}))
        with patch.dict(sys.modules, {"agent.gemini_model": SimpleNamespace(generate=generate)}):
            self.assertEqual(live.compare(offers, 475)[:2], (0, "venue_match"))
            prompt = generate.call_args.args[1]
            self.assertNotIn("viator.com", prompt)
            self.assertNotIn(self.stop["activity"], prompt)
            generate.return_value = ('{"pick": 3, "strength":"rating"}', {})
            with self.assertRaises(ValueError):
                live.compare(offers, 475)

    def test_report_only_after_handoff_actual_total_and_removal(self):
        offer = self.hotels(self.hotel)[0]
        with self.assertRaises(ValueError):
            live.review(self.trip, offer, time.time() - live.TTL)
        with self.assertRaises(ValueError):
            live.review(self.trip, dict(offer, url="https://other.example/"), time.time())
        review = live.review(self.trip, offer, time.time())
        opened = dict(review, opened=True)
        for pending, attested, total in [(review, True, 240), (opened, False, 240),
                                         (dict(opened, trip_id="wrong"), True, 240),
                                         (opened, True, -1), (opened, True, None), (opened, True, float("nan"))]:
            with self.assertRaises(ValueError):
                live.record(self.trip, pending, total, attested=attested)
        self.assertEqual(services.budget(self.trip), (25, 0, 475))
        updated = live.record(self.trip, opened, 240.75, attested=True)
        self.assertEqual(services.budget(updated), (25, 240.75, 234.25))
        self.assertIs(live.record(updated, opened, 240.75, attested=True), updated)
        with self.assertRaises(ValueError):
            live.record(updated, dict(opened, token="different"), 240.75, attested=True)
        self.assertNotIn("opaque", json.dumps(updated))
        cal = planner.calendar_bytes(updated)
        self.assertIn(b"SUMMARY:Recorded stay - Hotel A", cal)
        self.assertIn(b"DTEND;VALUE=DATE:20261222", cal)
        restored = live.remove(updated, updated["orders"][0]["order_id"])
        self.assertEqual(services.budget(restored), (25, 0, 475))
        self.assertNotIn(b"Recorded stay", planner.calendar_bytes(restored))

    def test_standalone_and_linked_activity(self):
        pending = dict(live.review(self.trip, self.tours(self.visit)[0], time.time()), opened=True)
        separate = live.record(self.trip, pending, 70, attested=True)
        self.assertFalse(planner.fixed_visits(separate))
        self.assertIn(b"SUMMARY:Recorded activity", planner.calendar_bytes(separate))
        self.assertIn(b"DTSTART;VALUE=DATE:20261220", planner.calendar_bytes(separate))
        linked = live.record(self.trip, pending, 70, attested=True, link_stop=True)
        self.assertIn(self.pid, planner.fixed_visits(linked))
        self.assertIn(b"DESCRIPTION:Recorded booking", planner.calendar_bytes(linked))
        with self.assertRaises(ValueError):
            services.skip(linked, self.pid)
        self.assertFalse(planner.fixed_visits(live.remove(linked, linked["orders"][0]["order_id"])))
        with self.assertRaises(ValueError):
            live.record(services.skip(self.trip, self.pid), pending, 70, attested=True, link_stop=True)


if __name__ == "__main__":
    unittest.main()
