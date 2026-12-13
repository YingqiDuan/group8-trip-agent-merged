"""Read-only searches, normalized quotes, and traveler-reported external reservations."""
import math
import json
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import planner, trip_services

HOTELS = "https://mcp.trivago.com/mcp"
ACTIVITIES = "https://exp-app-mcp.prod.ep.viator.com/mcp"
TTL = 600


class SearchError(Exception):
    pass


def _search(endpoint, tool, arguments):
    import requests
    try:
        response = requests.post(endpoint, headers={"Accept": "application/json, text/event-stream"},
                                 json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": tool, "arguments": arguments}},
                                 timeout=(4, 18), allow_redirects=False)
        if response.status_code == 429:
            raise SearchError("The provider is busy. Please try again later.")
        if response.status_code != 200:
            raise SearchError("Live search is temporarily unavailable.")
        result = response.json()["result"]
        if result.get("isError") or not isinstance(result.get("structuredContent"), dict):
            raise SearchError("The provider could not return offers for this search.")
        return result["structuredContent"]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        raise SearchError("Could not retrieve live offers. Try again shortly.") from None


def trusted_link(url, source):
    if not isinstance(url, str) or any(c.isspace() or c == "\\" for c in url):
        return False
    try:
        target = urlsplit(url)
        domain = {"trivago": "trivago.com", "Viator": "viator.com"}[source]
        return target.scheme == "https" and target.netloc.lower() in {domain, "www." + domain}
    except (KeyError, ValueError):
        return False


def _number(value, *, positive=False):
    try:
        number = float(str(value).removeprefix("$").replace(",", ""))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or (positive and number == 0):
        return None
    return number


def stay_dates(trip):
    arrival = date.fromisoformat(trip["start_date"])
    departure = max(date.fromisoformat(trip["end_date"]), arrival + timedelta(days=1))
    return arrival.isoformat(), departure.isoformat()


def hotel_offers(trip, rooms, ages):
    arrival, departure = stay_dates(trip)
    if not 1 <= rooms <= min(6, trip["adults"]) or trip["travelers"] > rooms * 8:
        raise SearchError("Select up to six rooms, with at least one adult and at most eight guests per room.")
    if len(ages) != trip["children"] or any(type(n) is not int or not 0 <= n < 18 for n in ages):
        raise SearchError("Enter each child's age at check-in to get matching rates.")
    lat, lon = planner.DESTINATIONS[trip["destination"]]["center"]
    args = dict(latitude=lat, longitude=lon, arrival=arrival, departure=departure,
                adults=trip["adults"], children=len(ages), rooms=rooms, country="US",
                currency="USD", language="EN_US")
    if ages:
        args["children_ages"] = "-".join(map(str, ages))
    data = _search(HOTELS, "trivago-accommodation-radius-search", args)
    results, seen = [], set()
    for h in data.get("accommodations") or []:
        if not isinstance(h, dict) or h.get("arrival") != arrival or h.get("departure") != departure:
            continue
        name = h.get("accommodation_name")
        if not isinstance(name, str) or not name.strip() or name in seen:
            continue
        deals = []
        for d in h.get("deals") or []:
            if not isinstance(d, dict) or d.get("currency") != "USD" or not trusted_link(d.get("deal_url"), "trivago"):
                continue
            price = _number(d.get("price_per_stay"), positive=True)
            if price is not None:
                deals.append((price, d))
        if not deals:
            continue
        price, deal = min(deals, key=lambda pair: pair[0])
        terms = {t.get("id") for t in deal.get("price_attributes") or [] if isinstance(t, dict)}
        cancellation = True if "freeCancellation" in terms else False if "nonRefundable" in terms else None
        distance = None
        if all(isinstance(h.get(k), (int, float)) for k in ("latitude", "longitude")):
            distance = round(planner.distance(trip["itinerary"][0]["point"], [h["latitude"], h["longitude"]]), 1)
        seen.add(name)
        results.append(dict(source="trivago", provider=deal.get("advertiser") or "trivago", item=name,
                            kind="hotel", place_id=None, check_in=arrival, check_out=departure,
                            price=price, estimate=price, nightly=_number(deal.get("price_per_night")),
                            free_cancel=cancellation, breakfast="breakfastIncluded" in terms,
                            rating=_number(h.get("review_rating")), reviews=_number(h.get("review_count")),
                            km=distance, area=h.get("country_city"), url=deal["deal_url"], quantity=rooms))
    return sorted(results, key=lambda x: x["price"])[:8]


def activity_offers(trip, pid, quantity, session_id):
    stop = next((s for s in trip["itinerary"] if s["place_id"] == pid), None)
    if not stop or not 1 <= quantity <= trip["travelers"]:
        raise SearchError("Choose a stop and a valid ticket quantity.")
    query = f"{stop['activity']} tickets and tours in {trip['city']}"
    data = _search(ACTIVITIES, "search_experiences",
                   dict(searchTerm=query, startDate=stop["date"], endDate=stop["date"],
                        currency="USD", locale="en-US", sessionId=session_id, limit=8))
    results, seen = [], set()
    venue = stop["activity"].split(" (")[0].casefold()
    for item in data.get("experiences") or []:
        if not isinstance(item, dict) or not trusted_link(item.get("clickOffToLander"), "Viator"):
            continue
        price = _number(item.get("fromPrice"))
        code, title = item.get("code"), item.get("title")
        if (not isinstance(title, str) or not title.strip() or price is None or
                not isinstance(code, str) or not code or code in seen or item.get("currency", "USD") != "USD"):
            continue
        seen.add(code)
        duration = item["duration"] if isinstance(item.get("duration"), dict) else {}
        minutes = duration.get("fixedDurationInMinutes") or duration.get("variableDurationToMinutes")
        results.append(dict(source="Viator", provider="Viator", item=title, kind="ticket",
                            place_id=pid, date=stop["date"], time=stop["time"], end=stop["end"],
                            price=price, estimate=round(price * quantity, 2), quantity=quantity,
                            free_cancel=item.get("freeCancellation"), rating=_number(item.get("rating")),
                            reviews=_number(item.get("reviewCount")), minutes=_number(minutes, positive=True),
                            venue_match=venue in title.casefold(), url=item["clickOffToLander"]))
    return sorted(results, key=lambda x: not x["venue_match"])[:8]


def compare(offers, remaining):
    """AI can choose only a returned option and an evidence field. All displayed facts come from quotes."""
    from .gemini_model import generate
    keys = ("estimate", "rating", "reviews", "km", "free_cancel", "breakfast", "minutes", "venue_match")
    # If there are venue matches, unrelated attractions are not cheaper substitutes.
    candidates = [i for i, o in enumerate(offers) if o.get("venue_match")] or list(range(len(offers)))
    evidence = [{k: offers[i][k] for k in keys if offers[i].get(k) is not None} for i in candidates]
    fields = [k for k in keys if any(k in e for e in evidence)]
    schema = {"type": "object", "properties": {
        "pick": {"type": "integer", "minimum": 1, "maximum": len(candidates)},
        "strength": {"type": "string", "enum": fields}},
        "required": ["pick", "strength"]}
    prompt = {"kind": offers[0]["kind"], "remaining_usd": remaining, "offers": evidence}
    system = """Choose the best value for this trip. Return a one-based pick and the strongest factual
reason from fields present on the selected offer. Prefer a venue match over unrelated experiences.
Balance group cost in USD with the budget, cancellation flexibility, ratings, review volume and proximity
to the first stop (km). Hotel scores are out of ten, activity scores out of five.
Only choose free_cancel, breakfast or venue_match as strengths if true. Do not assume missing details."""
    answer, usage = generate(system, json.dumps(prompt), as_json=True, schema=schema, max_tokens=350, retries=0)
    recommendation = json.loads(answer)
    pick = recommendation["pick"]
    field = recommendation["strength"]
    if type(pick) is not int or not 1 <= pick <= len(candidates) or field not in fields:
        raise ValueError("Invalid comparison")
    index = pick - 1
    if evidence[index].get(field) in (None, False):
        field = "estimate"
    return candidates[index], field, usage


def review(trip, offer, fetched):
    if not 0 <= time.time() - fetched < TTL or not trusted_link(offer["url"], offer["source"]):
        raise ValueError("Refresh the offers before continuing.")
    return dict(trip_id=trip["trip_id"], offer=offer, fetched=fetched,
                token=uuid.uuid4().hex, opened=False)


def matches_stop(offer, stop):
    return all(stop[k] == offer[k] for k in ("place_id", "date", "time", "end"))


def record(trip, pending, total, *, attested, link_stop=False):
    """Record only a traveler-confirmed external booking. Never contact a seller or store a checkout URL."""
    if attested is not True or not pending.get("opened") or pending["trip_id"] != trip["trip_id"]:
        raise ValueError("Confirm that you completed this booking on the provider's website.")
    if type(total) not in (float, int) or _number(total) is None:
        raise ValueError("Enter the actual total for the entire group in USD.")
    key = f"{trip['trip_id']}-{pending['token']}"
    if any(o["idempotency_key"] == key for o in trip.get("orders", [])):
        return trip
    offer = pending["offer"]
    hotel = offer["kind"] == "hotel"
    pid = offer["place_id"] if link_stop and not hotel else None
    if hotel and stay_dates(trip) != (offer["check_in"], offer["check_out"]):
        raise ValueError("The stay dates have changed. Review the booking dates.")
    if not hotel and offer["date"] not in trip["days"]:
        raise ValueError("This activity falls outside the trip dates.")
    if pid is not None and not any(matches_stop(offer, s) for s in trip["itinerary"]):
        raise ValueError("The selected stop changed. Check its time before linking this booking.")
    for existing in trip_services.confirmed(trip):
        if (hotel and existing["kind"] == "hotel") or (pid is not None and existing["place_id"] == pid) or (
                existing["item"] == offer["item"] and existing["date"] == offer.get("date")):
            raise ValueError("This trip already has a matching booking. Check My bookings.")
    order = dict(order_id="ext_" + pending["token"], idempotency_key=key,
                 status="confirmed", simulated=False, booked_via="traveler report", provider=offer["provider"],
                 item=offer["item"], kind="hotel" if hotel else "ticket" if pid is not None else "activity",
                 place_id=pid, total_usd=round(float(total), 2), quantity=offer["quantity"],
                 check_in=offer.get("check_in"), check_out=offer.get("check_out"),
                 date=offer.get("date", offer.get("check_in")), time=offer.get("time") if pid is not None else None,
                 end=offer.get("end") if pid is not None else None,
                 created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return trip_services.with_orders(trip, [*trip.get("orders", []), order])


def remove(trip, oid):
    if not any(o["order_id"] == oid and not o.get("simulated") for o in trip_services.confirmed(trip)):
        raise ValueError("Booking record not found.")
    return trip_services.with_orders(trip, [o for o in trip["orders"] if o["order_id"] != oid])
