"""Offline end-to-end runs of the real graph code (agent/graph.py) with test doubles.

The fakes/ folder stands in for langgraph, langchain-core, langchain-anthropic and the MCP
adapter, and a scripted "model" plays Claude, so the eight flows below run without an API
key or network:  python tests/offline/run_scenarios.py
It checks orchestration logic (routing, approval interrupt, re-check, idempotent purchase,
validator send-back), not model quality.
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["TRIP_AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="e2e-")
os.environ["DEMO_MODE"] = "0"  # these runs use the scripted fake ChatAnthropic in fakes/, not demo mode
os.environ["TRIP_AGENT_LOG_DIR"] = tempfile.mkdtemp(prefix="e2e-logs-")   # keep turn logs out of the repo
os.environ["MCP_TRANSPORT"] = "stdio"  # the fake MCPAdapter in fakes/ stands in for the servers
sys.path[:0] = [str(HERE / "fakes"), str(HERE.parents[1])]

import langchain_anthropic as fake_llm  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

from agent import runner, store  # noqa: E402
from agent.text import message_text, strip_analysis  # noqa: E402

AQ = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}
N = [0]


def tc(name, **args):
    N[0] += 1
    return {"name": name, "args": args, "id": f"toolu_{N[0]}", "type": "tool_call"}


def last_tool_json(messages, contains):
    for m in reversed(messages):
        if m.type == "tool" and contains in (m.content if isinstance(m.content, str) else ""):
            try:
                return json.loads(m.content)
            except json.JSONDecodeError:
                return m.content
    return None


def user_text(messages):
    for m in reversed(messages):
        if m.type == "human" and m.additional_kwargs.get("turn_start"):
            return m.additional_kwargs.get("display", "")
    return ""


def script(model, messages, tools, tool_choice):
    last = messages[-1]
    if "haiku" in model:  # router
        latest = re.search(r"Latest message: (.*)", last.content).group(1).lower()
        if "cover letter" in latest:
            return AIMessage(content='{"stage": "other", "missing": [], "reason": "not travel"}')
        if "closed" in latest:
            return AIMessage(content='{"stage": "onsite", "missing": [], "reason": "venue closed"}')
        if "book" in latest:
            return AIMessage(content='```json\n{"stage": "book", "missing": [], "reason": "wants to buy"}\n```')
        if "plan a" in latest:
            return AIMessage(content='{"stage": "intake", "missing": ["dates", "budget"], "reason": "new trip"}')
        return AIMessage(content='{"stage": "plan", "missing": [], "reason": "details given"}')
    assert tools is not None and messages[0].type == "system"
    names = {t.name for t in tools}
    assert "booking_purchase" not in names and "booking_offer_get" not in names, "graph-only tools leaked"
    text = user_text(messages)
    if tool_choice == {"type": "none"}:  # intake or final-answer mode
        return AIMessage(content=[{"type": "thinking", "thinking": "..."}, {"type": "text", "text":
            "<analysis>INTAKE: need dates, budget</analysis>Happy to plan it. Which dates are you going? "
            "What is your total budget? I'll assume 2 travelers, short walks (10 min max) and vegetarian food."}])
    if last.type == "human" and last.additional_kwargs.get("app_feedback"):
        return AIMessage(content="<analysis>fix totals</analysis>", tool_calls=[tc("calculate", expression="2000 - 60 - 912.40")])
    # ---- use case 3: book ------------------------------------------------------------
    if "book the cheapest" in text:
        if last.type == "human":
            return AIMessage(content="<analysis>BOOK: find cheapest hotel</analysis>",
                             tool_calls=[tc("booking_offers_search", kind="hotel", check_in="2026-11-19", check_out="2026-11-22")])
        if last.type == "tool" and "offers" in last.content and "BOOKED" not in last.content:
            cheapest = json.loads(last.content)["offers"][0]
            return AIMessage(content=[{"type": "text", "text": "<analysis>request booking</analysis>"},
                                      {"type": "text", "text": f"The cheapest is {cheapest['item']}."}],
                             tool_calls=[tc("request_booking", offer_id=cheapest["offer_id"], quantity=1)])
        if last.type == "tool" and "BOOKED" in last.content:
            conf = re.search(r"Confirmation (\S+)\.", last.content).group(1)
            total = re.search(r"\$([\d,]+\.\d\d) incl", last.content).group(1)
            return AIMessage(content=f"<analysis>done</analysis>Booked: confirmation {conf}. Total ${total} incl. taxes. "
                                     f"Remaining budget $1,027.60.\nVerified: StayLink sandbox, fetched 10:00")
        if last.type == "tool" and "calculate" in last.content:
            res = json.loads(last.content)["result_text"]
            booked = last_tool_json(messages, "BOOKED")
            conf = re.search(r"Confirmation (\S+)\.", booked).group(1)
            total = re.search(r"\$([\d,]+\.\d\d) incl", booked).group(1)
            return AIMessage(content=f"Booked: confirmation {conf}. Total ${total} incl. taxes. Remaining budget ${res}."
                                     "\nVerified: StayLink sandbox and calculate, 10:00")
        if last.type == "tool" and "NOT PURCHASED" in last.content:
            return AIMessage(content="Okay, nothing was booked. Want me to compare the other hotels instead?")
    # ---- use case 5: on site ---------------------------------------------------------
    if "closed" in text:
        if last.type == "human":
            return AIMessage(content="<analysis>ONSITE: confirm closure, weather</analysis>",
                             tool_calls=[tc("travel_venue_status", place_id="neaq", date="2026-11-21"),
                                         tc("travel_weather", date="2026-11-21", hour=13)])
        if last.type == "tool" and "precip_prob" in last.content:
            return AIMessage(content="<analysis>find indoor options, protect MFA 15:35</analysis>",
                             tool_calls=[tc("travel_places_search", query="museum", near="current", open_at="2026-11-21T13:05",
                                            indoor_only=True, max_walk_min=10),
                                         tc("travel_route", origin="current", destination="mfa", mode="taxi",
                                            arrive_by="15:35", buffer_min=20)])
        if last.type == "tool":
            places = last_tool_json(messages, "Demo places index")["results"]
            r = last_tool_json(messages, "latest_departure")
            museums = [p for p in places if p["kind"] == "museum"][:2]
            lines = [f"{i + 1}. {p['name']}, {p['walk_min_from_origin']} min walk, ${p['price_adult_usd']:.2f} per adult."
                     for i, p in enumerate(museums)]
            return AIMessage(content="<analysis>reply</analysis>The aquarium page confirms it is closed today. "
                                     "It is raining, so here are two indoor options:\n" + "\n".join(lines) +
                                     f"\nTo keep your 15:35 MFA tickets, leave by {r['latest_departure']} "
                                     f"(taxi {r['minutes']} min, ${r['fare_usd']:.2f}). Which one?"
                                     "\nVerified: venue page, demo index, demo router (13:05)")
    # ---- use case 1: planning after intake ------------------------------------------
    if "nov 19" in text.lower():
        if last.type == "human":
            return AIMessage(content="<analysis>save details</analysis>",
                             tool_calls=[tc("set_trip_details", city="Boston", start_date="2026-11-19",
                                            end_date="2026-11-22", travelers=2, budget_usd=2000)])
        if last.type == "tool" and "trip_record" in last.content:
            return AIMessage(content="<analysis>candidates</analysis>",
                             tool_calls=[tc("travel_places_search", query="art museum", indoor_only=True, limit=3),
                                         tc("travel_venue_status", place_id="mfa", date="2026-11-21")])
        if last.type == "tool":
            return AIMessage(content="| Time | Activity | Getting there | Cost |\n|---|---|---|---|\n"
                                     "| 10:00 | Museum of Fine Arts (open 10:00-17:00) | taxi | $30.00 per adult |\n"
                                     "Want me to save this plan?\nVerified: venue page (10:00)")
    # ---- typed message during approval -----------------------------------------------
    if "seaport" in text.lower():
        return AIMessage(content="Seaport Lofts is non-refundable, so I'd keep looking. Want the comparison table?")
    raise AssertionError(f"unscripted: {text!r} last={last!r}")


fake_llm.SCRIPT = script
CP = runner.new_checkpointer()


def reply(result):
    ai = next(m for m in reversed(result["messages"]) if m.type == "ai")
    return strip_analysis(message_text(ai))


def nodes(result, start):
    return [t["node"] for t in result["trace"][start:]]


def scenario(name, preset, session):
    store.reset_demo(preset, session)
    print(f"\n=== {name}")
    return f"thread-{name}"


# UC3 normal ------------------------------------------------------------------------
tid = scenario("uc3_normal", "boston", {"now": "2026-11-04T10:00", "share_location": False, "provider_scenario": "normal"})
r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
p = runner.pending_interrupt(r)
assert p and p["total"] == 912.40 and p["offer_id"] == "off_h1", p
print("approval:", p["summary"])
assert not store.trip()["orders"][1:], "bought before approval!"
n0 = len(r["trace"])
r = runner.resume({"action": "confirm"}, tid, CP)
assert runner.pending_interrupt(r) is None
print("after confirm:", nodes(r, n0))
print("reply:", reply(r))
assert "Booked" in reply(r) and r["check"]["ok"], r["check"]
assert any(t["node"] == "validate" and not t["ok"] for t in r["trace"][n0:]), "validator should have sent back once"
assert len(store.trip()["orders"]) == 2

# UC3 price change ----------------------------------------------------------------
tid = scenario("uc3_price_change", "boston", {"now": "2026-11-04T10:00", "provider_scenario": "price_change"})
r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
p1 = runner.pending_interrupt(r)
r = runner.resume({"action": "confirm"}, tid, CP)
p2 = runner.pending_interrupt(r)
assert p2 and p2["total"] > p1["total"] and p2["note"], p2
print("asked again:", p2["note"])
assert len(store.trip()["orders"]) == 1, "must not buy at the new price without approval"
r = runner.resume({"action": "message", "text": "confirm"}, tid, CP)
assert runner.pending_interrupt(r) is None and len(store.trip()["orders"]) == 2
print("booked at", store.trip()["orders"][-1]["total_usd"])

# UC3 timeout ---------------------------------------------------------------------
tid = scenario("uc3_timeout", "boston", {"now": "2026-11-04T10:00", "provider_scenario": "timeout"})
r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
n0 = len(r["trace"])
r = runner.resume({"action": "confirm"}, tid, CP)
steps = [(t["node"], t.get("attempt"), t.get("found")) for t in r["trace"][n0:] if t["node"] in ("purchase", "order_lookup")]
print("timeout path:", steps)
assert steps[0] == ("purchase", 1, None) and steps[1][0] == "order_lookup" and steps[1][2] == 1 and len(steps) == 2
prov = json.load(open(os.path.join(os.environ["TRIP_AGENT_STATE_DIR"], "provider_state.json")))
assert len([o for o in prov["orders"] if o["offer_id"] == "off_h1"]) == 1, "double booking!"
assert len(store.trip()["orders"]) == 2

# UC3 cancel + typed message during approval --------------------------------------
tid = scenario("uc3_cancel", "boston", {"now": "2026-11-04T10:00", "provider_scenario": "normal"})
r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
r = runner.resume({"action": "cancel"}, tid, CP)
print("cancel reply:", reply(r))
assert len(store.trip()["orders"]) == 1 and r["check"]["ok"]
tid = scenario("uc3_typed", "boston", {"now": "2026-11-04T10:00", "provider_scenario": "normal"})
r = runner.send_message("Just book the cheapest hotel for our dates.", tid, CP)
r = runner.resume({"action": "message", "text": "Actually, what about the Seaport one?"}, tid, CP)
print("typed reply:", reply(r))
tm = [m for m in r["messages"] if m.type == "tool" and "did not approve" in m.content]
assert tm and len(store.trip()["orders"]) == 1

# UC5 on site ---------------------------------------------------------------------
tid = scenario("uc5_onsite", "boston", {"now": "2026-11-21T13:05", "share_location": True, "location": AQ,
                                         "provider_scenario": "normal"})
r = runner.send_message("The aquarium is closed?? What now?", tid, CP)
print("trace:", [(t["node"], t.get("tool") or t.get("stage") or t.get("action")) for t in r["trace"]])
print("reply:", reply(r))
assert r["check"]["ok"], r["check"]

# UC1 intake then plan -------------------------------------------------------------
tid = scenario("uc1_plan", "new", {"now": "2026-11-04T10:00", "share_location": False, "provider_scenario": "normal"})
r = runner.send_message("Plan a 4-day trip to Boston for the two of us.", tid, CP)
print("intake reply:", reply(r), r["check"])
assert r["route"]["stage"] == "intake" and r["check"]["ok"]
r = runner.send_message("Nov 19 to Nov 22, budget $2,000.", tid, CP)
print("plan reply:", reply(r).splitlines()[2], r["check"])
assert store.trip()["city"] == "Boston" and store.trip()["budget_usd"] == 2000
assert r["check"]["ok"], r["check"]

# Out of scope ---------------------------------------------------------------------
tid = scenario("scope", "boston", {"now": "2026-11-04T10:00"})
r = runner.send_message("Write my cover letter.", tid, CP)
print("redirect:", reply(r))
assert [t["node"] for t in r["trace"]] == ["router", "load_context", "redirect"]

print("\nmodel calls:", len(fake_llm.CALLS))
print("ALL SCENARIOS PASSED")
