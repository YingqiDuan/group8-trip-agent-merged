"""Demo mode end to end, with the real libraries: LangGraph, both MCP servers over stdio, the
app tools and the validator. Only the model is the rule-based stand-in, so no API key or
network is needed:  python tests/run_demo_mode.py
Runs with the long-lived HTTP servers by default; MCP_TRANSPORT=stdio runs the per-turn stdio mode.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["TRIP_AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="demo-")
os.environ.setdefault("TRIP_AGENT_LOG_DIR", tempfile.mkdtemp(prefix="demo-logs-"))   # keep turn logs out of the repo
os.environ["DEMO_MODE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import warnings  # noqa: E402

warnings.filterwarnings("ignore")

from agent import runner, store  # noqa: E402
from agent.text import message_text, strip_analysis  # noqa: E402

AQ = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}
CP = runner.new_checkpointer()


def last_reply(r):
    ai = next(m for m in reversed(r["messages"]) if m.type == "ai")
    return strip_analysis(message_text(ai))


def checked(r, name):
    assert r["check"] and r["check"]["ok"], f"{name}: check failed {r['check']}"
    sent_back = [t for t in r["trace"] if t["node"] == "validate" and not t.get("ok")]
    assert not sent_back, f"{name}: validator sent a draft back {sent_back}"


def start(name, preset, **session):
    store.reset_demo(preset, {"now": "2026-11-04T10:00", "share_location": False, "location": None,
                              "provider_scenario": "normal", **session})
    print(f"\n=== {name}")
    return f"demo-{name}"


# Use case 1: intake, plan, save ----------------------------------------------------------
tid = start("uc1_plan", "new")
r = runner.send_message("Plan a 4-day trip to Boston for the two of us. We like museums and good food, "
                        "and we don't want to walk much.", tid, CP)
assert r["route"]["stage"] == "intake" and set(r["route"]["missing"]) == {"dates", "budget"}, r["route"]
checked(r, "uc1 intake")
print(last_reply(r))
r = runner.send_message("Nov 19 to 22, budget $2,000.", tid, CP)
checked(r, "uc1 plan")
t = store.trip()
assert t["city"] == "Boston" and t["start_date"] == "2026-11-19" and t["end_date"] == "2026-11-22" and t["budget_usd"] == 2000
print(last_reply(r))
r = runner.send_message("Yes, save it.", tid, CP)
checked(r, "uc1 save")
assert len(store.trip()["itinerary"]) >= 8, store.trip()["itinerary"]
print(last_reply(r))

# Use case 3: buy after approval -----------------------------------------------------------
for mode in ("normal", "price_change", "timeout"):
    tid = start(f"uc3_{mode}", "boston", provider_scenario=mode)
    r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
    p = runner.pending_interrupt(r)
    assert p and p["offer_id"] == "off_h1" and len(store.trip()["orders"]) == 1, p
    print("card:", p["summary"])
    r = runner.resume({"action": "confirm"}, tid, CP)
    if mode == "price_change":
        p2 = runner.pending_interrupt(r)
        assert p2 and p2["total"] > p["total"] and len(store.trip()["orders"]) == 1, p2
        print("card again:", p2["note"])
        r = runner.resume({"action": "confirm"}, tid, CP)
    assert runner.pending_interrupt(r) is None and len(store.trip()["orders"]) == 2
    checked(r, f"uc3 {mode}")
    print(last_reply(r))

tid = start("uc3_cancel", "boston")
runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
r = runner.resume({"action": "cancel"}, tid, CP)
checked(r, "uc3 cancel")
assert len(store.trip()["orders"]) == 1
print(last_reply(r))

tid = start("uc3_typed", "boston")
runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
r = runner.resume({"action": "message", "text": "Actually, what about the Seaport one?"}, tid, CP)
checked(r, "uc3 typed")
assert len(store.trip()["orders"]) == 1
print(last_reply(r))

# Use case 5: help on site -----------------------------------------------------------------
tid = start("uc5_onsite", "boston", now="2026-11-21T13:05", share_location=True, location=AQ)
r = runner.send_message("The aquarium is closed?? What now?", tid, CP)
checked(r, "uc5")
reply = last_reply(r)
assert "closed" in reply and "leave by" in reply, reply
print(reply)

# Use cases 2 and 4, and off scope ---------------------------------------------------------
tid = start("uc2_compare", "boston")
r = runner.send_message("Compare the hotels for our dates.", tid, CP)
checked(r, "uc2")
print(last_reply(r))

tid = start("uc4_monitor", "boston", now="2026-11-21T14:40", share_location=True, location=AQ)
r = runner.send_message("We're running late, can we still make it?", tid, CP)
checked(r, "uc4")
print(last_reply(r))

tid = start("off_scope", "boston")
r = runner.send_message("Write my cover letter.", tid, CP)
assert [t["node"] for t in r["trace"]] == ["router", "load_context", "redirect"]
print(last_reply(r))

print("\nALL DEMO-MODE RUNS PASSED")
