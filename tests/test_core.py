"""Tests that need no API key or extra packages:  python -m pytest -q   (or  python tests/test_core.py)"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="trip-agent-test-")
os.environ["TRIP_AGENT_STATE_DIR"] = TMP
sys.path[:0] = [str(ROOT), str(ROOT / "servers")]

import booking_core  # noqa: E402
import travel_core  # noqa: E402
from agent import context, store, validator  # noqa: E402
from agent.text import strip_analysis  # noqa: E402

AQUARIUM = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}


def setup(preset="boston", **session):
    store.reset_demo(preset, {"now": "2026-11-21T13:05", "share_location": True, "location": AQUARIUM,
                              "provider_scenario": "normal", **session})


def test_places_filter_then_rank():
    setup()
    res = travel_core.places_search("museum", near="current", open_at="2026-11-21T13:05", indoor_only=True,
                                    max_walk_min=10)
    ids = [r["place_id"] for r in res["results"]]
    assert "teaparty" not in ids          # 12 min walk: dropped by the hard filter
    assert "oldstate" in ids and all(r["walk_min_from_origin"] <= 10 for r in res["results"])
    assert res["filters_dropped"]["too_far"] > 0


def test_map_says_open_but_official_page_says_closed():
    setup()
    hits = travel_core.places_search("aquarium", near="current", open_at="2026-11-21T13:05")
    assert hits["results"][0]["place_id"] == "neaq"            # the index still lists it as open
    page = travel_core.venue_status("neaq", "2026-11-21")
    assert page["open_on_date"] is False and "maintenance" in page["notice"]
    assert page["open_now"] is False


def test_route_latest_departure_protects_booking():
    setup()
    r = travel_core.route("current", "mfa", "taxi", arrive_by="15:35", buffer_min=20)
    assert r["minutes"] > 0 and r["fare_usd"] > 0
    h, m = map(int, r["latest_departure"].split(":"))
    assert h * 60 + m == 15 * 60 + 35 - r["minutes"] - 20


def test_price_change_scenario():
    setup(provider_scenario="price_change")
    first = booking_core.offer_get("off_h1")["offer"]["total_usd"]
    second = booking_core.offer_get("off_h1")["offer"]["total_usd"]
    assert first == 912.40 and second > first


def test_timeout_then_lookup_prevents_double_booking():
    setup(provider_scenario="timeout")
    key = "BOS-2026-11-off_h1-1"
    try:
        booking_core.purchase("off_h1", 1, key, 912.40)
        raise AssertionError("expected TIMEOUT")
    except booking_core.ToolFailure as exc:
        assert "TIMEOUT" in str(exc)
    found = booking_core.order_lookup(idempotency_key=key, trip_id="BOS-2026-11")["orders"]
    assert len(found) == 1                                     # the order exists despite the timeout
    again = booking_core.purchase("off_h1", 1, key, 912.40)   # a retry with the same key is a replay
    assert again.get("replayed") and len(booking_core.order_lookup(offer_id="off_h1", trip_id="BOS-2026-11")["orders"]) == 1


def test_purchase_refuses_unapproved_total():
    setup(provider_scenario="price_change")
    booking_core.offer_get("off_h1")
    booking_core.offer_get("off_h1")  # price has now risen
    try:
        booking_core.purchase("off_h1", 1, "k-1", 912.40)
        raise AssertionError("expected PRICE_CHANGED")
    except booking_core.ToolFailure as exc:
        assert "PRICE_CHANGED" in str(exc)


def test_validator_grounding_and_format():
    evidence = ['{"route": {"minutes": 21, "fare_usd": 19.54, "latest_departure": "14:54"}}',
                '{"hours": "10:00-17:00", "ticket_price_adult_usd": 15.0}', "budget: total $2,000.00"]
    good = ("1. Old State House, 10 min walk, $15.00 each, open until 17:00.\n2. Taxi to the MFA: 21 min, $19.54."
            "\nWhich one?\nVerified: demo venue page 13:02; demo router 13:03")
    assert validator.check_reply(good, evidence)["ok"]
    bad = "Taxi is about $35 and takes 25 min. Shall we go? Or stay?"
    report = validator.check_reply(bad, evidence)
    assert not report["ok"] and "$35" in report["unverified"] and "25 min" in report["unverified"]
    assert any("questions" in p for p in report["problems"]) and any("Verified" in p for p in report["problems"])
    labelled = "Lunch is around $25 (not verified). Want me to check?\nVerified: none"
    assert validator.check_reply(labelled, evidence)["ok"]


def test_validator_catches_unbacked_booking_claim():
    report = validator.check_reply("Done! I've booked the hotel for you.", ["no orders"])
    assert not report["ok"] and any("booked" in p for p in report["problems"])


def test_state_block_has_budget_profile_and_bookings():
    setup()
    block = context.state_block("onsite")
    assert "remaining $1,940.00" in block and "walks at most 10 min" in block and "MFA-7Q2K9" in block
    assert "location: shared" in block


def test_store_dedupes_orders_and_keeps_booked_stops():
    setup()
    order = json.loads((ROOT / "data/presets/trip_boston.json").read_text())["orders"][0]
    store.add_order(order)
    assert len(store.trip()["orders"]) == 1
    store.save_itinerary([{"date": "2026-11-21", "time": "15:35", "activity": "something else"}])
    assert any(s.get("status") == "booked" and s["time"] == "15:35" for s in store.trip()["itinerary"])


def test_strip_analysis():
    assert strip_analysis("<analysis>stage onsite</analysis>\nHello") == "Hello"


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok ", fn.__name__)
    print(f"{len(tests)} tests passed")
