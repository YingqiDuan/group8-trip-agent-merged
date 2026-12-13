"""Trip-scoped booking simulation and local, time-preserving on-site changes."""
import math
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from servers import booking_core, travel_core

from . import planner, store


def confirmed(trip):
    return [o for o in trip.get("orders", []) if o["status"] == "confirmed"]


def budget(trip):
    limit, reserved, _ = store.budget_summary(trip)
    expenses = round(sum(trip["expenses"].values()), 2)
    return expenses, reserved, round(limit - expenses - reserved, 2) if limit else None


def offers(trip, place_id=None):
    """All rates and providers are fictional. A stay spans the trip, a tour follows one visit."""
    if any(o["place_id"] == place_id and o["kind"] != "activity" for o in confirmed(trip)):
        return []
    common = {"city": trip["city"], "place_id": place_id, "guests": trip["travelers"],
              "cancellation": "Cancel in Bookings for a full simulated refund."}
    if place_id is None:
        check_in = date.fromisoformat(trip["start_date"])
        nights = max(1, (date.fromisoformat(trip["end_date"]) - check_in).days)
        common.update(kind="hotel", check_in=trip["start_date"], nights=nights,
                      check_out=(check_in + timedelta(days=nights)).isoformat())
        options = [("StayLink", "Cedar House · Standard room", 119),
                   ("RoomHub", "Parkside Lodge · Breakfast included", 149),
                   ("StayLink", "Atlas Suites · Studio", 189)]
    else:
        stop = next((s for s in trip["itinerary"] if s["place_id"] == place_id), None)
        if not stop:
            return []
        common.update(kind="ticket", date=stop["date"], time=stop["time"], end=stop["end"])
        options = [("CityPassage", "Audio tour", 12), ("LocalWalks", "Guided visit", 32)]
        if stop["kind"] == "Museums":
            options.insert(1, ("CityPassage", "Admission ticket", 20))
        elif stop["kind"] == "Food":
            options = [("CityPassage", "Food tasting", 16), ("LocalWalks", "Guided food tour", 38)]
        options = [(provider, f"{label} · {stop['activity']}", rate) for provider, label, rate in options]
    result = []
    for i, (provider, item, rate) in enumerate(options):
        base = rate * common.get("nights", 1)
        fees = round(base * 0.12, 2)
        result.append({**common, "offer_id": f"{place_id or 'stay'}_{i}", "provider": provider,
                       "item": item, "rate_usd": rate, "taxes_fees_usd": fees, "total_usd": round(base + fees, 2)})
    return result


def _quote(trip, place_id, offer_id, quantity):
    offer = next((o for o in offers(trip, place_id) if o["offer_id"] == offer_id), None)
    if not offer:
        raise ValueError("This option is no longer available. Check your existing bookings.")
    if type(quantity) is not int or not 1 <= quantity <= trip["travelers"]:
        raise ValueError("Choose a quantity within your group size.")
    if offer["kind"] == "hotel" and quantity != math.ceil(trip["travelers"] / 2):
        raise ValueError("Room count has changed. Review the stay again.")
    return {"trip_id": trip["trip_id"], "offer": offer, "quantity": quantity,
            "total_usd": round(offer["total_usd"] * quantity, 2)}


def review(trip, place_id, offer_id, quantity):
    return {**_quote(trip, place_id, offer_id, quantity), "token": uuid.uuid4().hex, "issued": time.time()}


def with_orders(trip, orders):
    booked = {o["place_id"] for o in orders if o["status"] == "confirmed" and o["kind"] == "ticket"}
    stops = [{**s, "status": "booked" if s["place_id"] in booked else "planned"} for s in trip["itinerary"]]
    return {**trip, "orders": orders, "itinerary": stops}


def purchase(trip, pending, *, approved):
    """Approval comes exclusively from the second, explicit UI action. No network or payment."""
    if approved is not True or not pending or pending["trip_id"] != trip["trip_id"]:
        raise ValueError("Review and confirm a booking for this trip first.")
    key = f"{trip['trip_id']}-{pending['token']}"
    if any(o["idempotency_key"] == key for o in trip.get("orders", [])):
        return trip
    if not 0 <= time.time() - pending["issued"] <= 900:
        raise ValueError("This quote expired. Review a new quote before confirming.")
    old = pending["offer"]
    fresh = _quote(trip, old["place_id"], old["offer_id"], pending["quantity"])
    if any(pending[k] != value for k, value in fresh.items()):
        raise ValueError("The price or visit details changed. Review the updated offer before confirming.")
    offer = fresh["offer"]
    order = booking_core.approved_order(offer, fresh["quantity"], key, pending["total_usd"],
                                        datetime.now(timezone.utc).isoformat(timespec="seconds"))
    order.update(simulated=True, place_id=offer["place_id"], end=offer.get("end"),
                 confirmation="SIM-" + order["confirmation"],
                 taxes_fees_usd=round(offer["taxes_fees_usd"] * fresh["quantity"], 2))
    return with_orders(trip, [*trip.get("orders", []), order])


def cancel(trip, order_id):
    if not any(o["order_id"] == order_id and o.get("simulated") for o in confirmed(trip)):
        raise ValueError("No active simulated booking matches this request.")
    orders = [{**o, "status": "cancelled"} if o["order_id"] == order_id else o for o in trip["orders"]]
    return with_orders(trip, orders)


def walking_minutes(origin, destination):
    return travel_core.walk_minutes(planner.distance(origin["point"], destination["point"]))


def nearby(trip, origin, max_walk, indoor=False):
    """Walk estimates from the selected stop, never device GPS or live opening information."""
    taken = {s["place_id"] for s in trip["itinerary"]}
    candidates = []
    for p in trip["places"]:
        if p["id"] in taken or (indoor and p["kind"] not in ("Museums", "Shopping", "Food")):
            continue
        km = planner.distance(origin["point"], p["point"])
        walk = travel_core.walk_minutes(km)
        if walk <= max_walk:
            candidates.append({**p, "walk": walk, "km": km})
    return sorted(candidates, key=lambda p: (p["walk"], p["kind"] not in trip["interests"], p["km"]))


def _editable(trip, pid):
    stop = next((s for s in trip["itinerary"] if s["place_id"] == pid), None)
    if not stop:
        raise ValueError("Select a stop on this trip.")
    if pid in planner.fixed_visits(trip):
        raise ValueError("This visit is booked. Check its booking record before changing it.")
    return stop


def replace_stop(trip, pid, replacement):
    target = _editable(trip, pid)
    plan = planner.day_plan(trip)
    day = plan[target["date"]]
    day[day.index(pid)] = replacement
    return planner.apply_plan(trip, plan)


def skip(trip, pid):
    _editable(trip, pid)
    if len(trip["itinerary"]) == 1:
        raise ValueError("Keep at least one stop on this trip.")
    return {**trip, "itinerary": [s for s in trip["itinerary"] if s["place_id"] != pid]}


def delay(trip, pid, minutes):
    target = _editable(trip, pid)
    if type(minutes) is not int or not 1 <= minutes <= 180:
        raise ValueError("Choose a delay of 1–180 minutes.")
    booked = planner.fixed_visits(trip)
    stops = [dict(s) for s in trip["itinerary"]]
    end = None
    for s in stops:
        if s["date"] != target["date"] or s["time"] < target["time"]:
            continue
        if s["place_id"] in booked:
            appointment = datetime.fromisoformat(s["date"] + "T" + s["time"])
            if end and end + timedelta(minutes=15) > appointment:
                raise ValueError("This would leave less than 15 minutes before a booking. Try a shorter delay or skip a stop.")
            break
        start = datetime.fromisoformat(s["date"] + "T" + s["time"]) + timedelta(minutes=minutes)
        end = datetime.fromisoformat(s["date"] + "T" + s["end"]) + timedelta(minutes=minutes)
        if end.date().isoformat() != s["date"]:
            raise ValueError("This delay would move a stop past midnight. Try a shorter delay.")
        s.update(time=start.strftime("%H:%M"), end=end.strftime("%H:%M"))
    return {**trip, "itinerary": stops}
