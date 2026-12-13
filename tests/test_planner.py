"""Network-free tests for the real trip planner."""
import sys
import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import planner
from agent.text import public_text


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.city = planner.DESTINATIONS["san-francisco"]
        self.places = [{"id": n, "name": f"Place {n}", "kind": kind, "point": [37.78 + n/1000, -122.41]}
                       for n, kind in enumerate(["Museums", "Food", "Parks", "Landmarks", "Food", "Parks"], 1)]
        self.trip = planner.make_trip("san-francisco", date(2026, 3, 7), date(2026, 3, 8), 2, 1, 650,
                                      ["Museums", "Food", "Parks"], 3, self.places)

    def test_catalog(self):
        self.assertEqual(len(planner.DESTINATIONS), 112)
        for city in planner.DESTINATIONS.values():
            self.assertEqual(len(city["center"]), 2)
            self.assertTrue(city["timezone"])

    def test_planning(self):
        ids = [s["place_id"] for s in self.trip["itinerary"]]
        self.assertEqual(len(set(ids)), 6)
        self.assertEqual(self.trip["travelers"], 3)
        self.assertEqual([s["kind"] for s in self.trip["itinerary"]][1::3], ["Food", "Food"])
        self.assertEqual(self.trip, planner.apply_plan(self.trip, planner.day_plan(self.trip)))

    def test_bad_revisions(self):
        d1, d2 = self.trip["days"]
        for bad in [None, {d1: [1]}, {d1: [1, 2], d2: [1]}, {d1: [9999], d2: []},
                    {d1: [], d2: []}, {d1: [True], d2: []}]:
            with self.assertRaises(ValueError):
                planner.apply_plan(self.trip, bad)

    def test_extended_days(self):
        places = [{"id": n, "name": f"Place {n}", "kind": "Parks", "point": [37.78 + n/1000, -122.41]}
                  for n in range(1, 17)]
        for pace in range(2, 9):
            with self.subTest(pace=pace):
                trip = planner.make_trip("san-francisco", date(2026, 3, 7), date(2026, 3, 8),
                                         2, 0, 0, ["Parks"], pace, places)
                self.assertEqual(len({s["place_id"] for s in trip["itinerary"]}), pace * 2)
                self.assertEqual(planner.calendar_bytes(trip).count(b"BEGIN:VEVENT"), pace * 2)
                for day in trip["days"]:
                    stops = [s for s in trip["itinerary"] if s["date"] == day]
                    self.assertEqual(len(stops), pace)
                    self.assertTrue(all(s["time"] < s["end"] for s in stops))
                    self.assertTrue(all(a["end"] < b["time"] for a, b in zip(stops, stops[1:])))
                    coords = [",".join(map(str, s["point"])) for s in stops]
                    embed = parse_qs(urlsplit(planner.google_map_url(self.city, stops)).query)
                    route = parse_qs(urlsplit(planner.directions(stops)).query)
                    self.assertEqual(embed["saddr"] + embed["daddr"][0].split(" to:"), coords)
                    self.assertEqual(route.get("waypoints", []), ["|".join(coords[1:-1])] if pace > 2 else [])
        d1, d2 = trip["days"]
        with self.assertRaisesRegex(ValueError, "up to 8"):
            planner.apply_plan(trip, {d1: list(range(1, 10)), d2: []})
        with self.assertRaisesRegex(ValueError, "up to 8"):
            planner.make_trip("san-francisco", date(2026, 3, 7), date(2026, 3, 8), 2, 0, 0, [], 9, places)

    def test_public_text(self):
        self.assertEqual(public_text("Google Maps"), "Google Maps")
        for label in ["Google Gemini 3.1 Flash Lite", "gemini-3.1-flash-lite", "GEMINI_API_KEY"]:
            self.assertEqual(public_text(label), "AI assistant")

    def test_google_maps_embed(self):
        stops = self.trip["itinerary"][:3]
        preview = parse_qs(urlsplit(planner.google_map_url(self.city, [])).query)
        self.assertEqual(preview["q"], [self.city["name"]])
        path = urlsplit(planner.google_map_url(self.city, stops))
        self.assertEqual(path.hostname, "www.google.com")
        args = parse_qs(path.query)
        self.assertEqual(set(args), {"saddr", "daddr", "output", "hl"})
        self.assertIn(" to:", args["daddr"][0])

    def test_structured_revision(self):
        from types import SimpleNamespace
        a, b = self.trip["days"]
        model = SimpleNamespace(generate=Mock(side_effect=lambda *a, **kw: (json.dumps(schedule), {})))
        with patch.object(planner.config, "IS_GEMINI", True), patch.dict(sys.modules, {"agent.gemini_model": model}):
            schedule = {a: [2, 1], b: [4]}
            revised = planner.revise(self.trip, "Reduce the number of stops.")
            self.assertEqual(planner.day_plan(revised), schedule)
            with self.assertRaises(ValueError):
                planner.revise(self.trip, "Plan a trip.", initial=True)
            self.assertEqual(model.generate.call_args.kwargs["schema"]["properties"][a]["maxItems"], 3)
            schedule = {a: [1, 3, 2, 4, 6], b: [5]}
            revised = planner.revise(self.trip, "Add more stops on the first day.")
            self.assertEqual(planner.day_plan(revised), schedule)
            self.assertEqual(model.generate.call_args.kwargs["schema"]["properties"][a]["maxItems"], 8)
            schedule = {a: [90], b: [1]}
            with self.assertRaises(ValueError):
                planner.revise(self.trip, "Change one stop.")

    def test_calendar_timezone_folding(self):
        self.trip["itinerary"][0]["activity"] = "Café, Garden; " * 10
        raw = planner.calendar_bytes(self.trip)
        lines = raw.split(b"\r\n")
        self.assertTrue(all(len(line) <= 75 for line in lines))
        self.assertEqual(lines.count(b"BEGIN:VEVENT"), 6)
        self.assertIn(b"DTSTART:20260307T173000Z", lines)
        self.assertIn(b"DTSTART:20260308T163000Z", lines)
        self.assertIn(r"Café\, Garden\;", raw.decode())

    def test_maps(self):
        stops = self.trip["itinerary"][:3]
        query = parse_qs(urlsplit(planner.directions(stops)).query)
        self.assertEqual(query["waypoints"][0], ",".join(map(str, stops[1]["point"])))
        self.assertNotIn("origin", parse_qs(urlsplit(planner.directions(stops[:1])).query))

    @patch("agent.planner._get")
    def test_filter_closed_and_unrelated(self, get):
        pages = [{"title": title, "pageid": i, "pageprops": {"wikibase_item": f"Q{i}"},
                  "coordinates": [{"lat": 37.78, "lon": -122.4}]}
                 for i, title in enumerate(["Art Museum", "Old Museum", "Former Museum", "Airport"], 1)]
        entities = {"Q1": {"claims": {"P856": [{"mainsnak": {"datavalue": {"value": "https://example.org"}}}]}},
                    "Q2": {"claims": {"P576": [{}]}}}
        get.side_effect = [{"query": {"pages": pages}}, {"entities": entities}]
        places = planner.find_places(self.city)
        self.assertEqual([p["name"] for p in places], ["Art Museum"])
        self.assertEqual(places[0]["website"], "https://example.org")

    @patch("agent.planner._get")
    def test_long_trip_place_batches(self, get):
        pages = [{"title": f"Art Museum {i}", "pageid": i, "pageprops": {"wikibase_item": f"Q{i}"},
                  "coordinates": [{"lat": 37.78, "lon": -122.4}]} for i in range(112)]
        get.side_effect = [{"query": {"pages": pages}}, {"entities": {}}, {"entities": {}}, {"entities": {}}]
        self.assertEqual(len(planner.find_places(self.city, extended=True)), 112)
        self.assertEqual([len(c.kwargs["ids"].split("|")) for c in get.call_args_list[1:]], [50, 50, 12])

    @patch("agent.planner._get")
    def test_partial_weather(self, get):
        get.return_value = {"daily": {"time": ["2026-12-15", "2026-12-16"], "temperature_2m_max": [13, None],
                                     "temperature_2m_min": [5, 3], "precipitation_probability_max": [0, None]}}
        forecast = planner.forecast(self.city)
        self.assertEqual(forecast, {"2026-12-15": {"high": 13, "low": 5, "rain": 0}})
        self.assertEqual(get.call_args.kwargs["timezone"], self.city["timezone"])


if __name__ == "__main__":
    unittest.main()
