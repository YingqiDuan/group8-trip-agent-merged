"""Demo mode: a rule-based stand-in for the two Claude models, used when there is no API key.

Everything around it is the real code: the LangGraph graph, both MCP servers and their tools,
the app tools, the approval interrupt, the re-check, the idempotent purchase and the output
check. The stand-in reads what Claude would read (the <state> block, the traveler's words and
the tool results), chooses tool calls with fixed rules and writes every reply from tool
results, so the validator checks it like any Claude reply.

It covers the demo scenarios (use cases 1-5 with the demo data). It matches keywords; it
does not understand free text the way a language model does.
"""
import json
import math
import re
import uuid
from datetime import date as Date, timedelta

from langchain_core.messages import AIMessage

from .text import message_text, parse_json_object

PREFIX = re.compile(r"^(travel|booking)_+")
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
AGREE = re.compile(r"^\s*(yes|yep|yeah|sure|ok|okay|sounds good|looks good|great|perfect|do it|go ahead)\b|"
                   r"\bsave (it|this|the plan)\b", re.I)


# ---------- reading the traveler's words --------------------------------------------------

def extract_fields(text: str, year: int = 2026) -> dict:
    """City, dates, travelers and budget stated in free text (demo-level keyword parsing)."""
    t = text.lower()
    out = {}
    if "boston" in t:
        out["city"] = "Boston"
    iso = re.findall(r"\b(20\d\d-\d\d-\d\d)\b", t)
    if len(iso) >= 2:
        out["start_date"], out["end_date"] = iso[0], iso[1]
    else:
        mon = "(" + "|".join(MONTHS) + r")[a-z]*\.?"
        m = re.search(mon + r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*(?:-|–|to|through|until)\s*(?:" + mon +
                      r"\s+)?(\d{1,2}))?", t)
        if m:
            m1, d1, m2, d2 = MONTHS[m.group(1)[:3]], int(m.group(2)), m.group(3), m.group(4)
            start = Date(year, m1, d1)
            out["start_date"] = start.isoformat()
            if d2:
                out["end_date"] = Date(year, MONTHS[m2[:3]] if m2 else m1, int(d2)).isoformat()
            else:
                days = re.search(r"(\d+)[- ]day", t)
                if days:
                    out["end_date"] = (start + timedelta(days=int(days.group(1)) - 1)).isoformat()
    b = re.search(r"budget[^$\d]{0,12}\$?\s?([\d,]+(?:\.\d+)?)\s*(k\b)?", t) or re.search(r"\$\s?([\d,]+(?:\.\d+)?)\s*(k\b)?", t)
    if b:
        value = float(b.group(1).replace(",", "")) * (1000 if b.group(2) else 1)
        if value >= 50:
            out["budget_usd"] = value
    if re.search(r"\b(solo|just me|by myself|alone)\b", t):
        out["travelers"] = 1
    else:
        m = re.search(r"\b(\d+|" + "|".join(NUMBER_WORDS) + r")\s+(?:of us|people|travel+ers|adults|guests)\b", t) or \
            re.search(r"\bfor (\d+|" + "|".join(NUMBER_WORDS) + r")\b", t)
        if m:
            out["travelers"] = int(NUMBER_WORDS.get(m.group(1), m.group(1)))
        elif re.search(r"\b(couple|my (wife|husband|partner)|the two)\b", t):
            out["travelers"] = 2
    return out


def classify(latest: str, earlier: list, unknown: list) -> dict:
    """Router stand-in: stage from keywords; intake when trip basics are still unknown."""
    t = latest.lower()
    rules = [
        ("other", r"cover letter|essay|homework|resume|poem|write (me )?code|python|stock|bitcoin", "not about this trip"),
        ("onsite", r"\bclosed\b|what now|nearby|near here|around here|i'?m at|we'?re at|right now", "at a place now, needs options"),
        ("monitor", r"\blate\b|running behind|delayed|stuck|missed|off route|lost", "timing problem during the trip"),
        ("book", r"\bbook\b|reserve|\bbuy\b|purchase|get (us )?tickets", "wants to buy something"),
        ("compare", r"compare|which (hotel|one)|options|cheaper|versus|\bvs\b|difference", "wants offers side by side"),
    ]
    for stage, pattern, reason in rules:
        if re.search(pattern, t):
            return {"stage": stage, "missing": [], "reason": reason}
    found = extract_fields(" ".join(earlier + [latest]))
    labels = {"city": "city", "start_date": "dates", "end_date": "dates", "travelers": "travelers", "budget_usd": "budget"}
    have = {labels[k] for k in found}
    missing = [f for f in unknown if f not in have and not (f == "travelers")]  # travelers: profile default
    if missing and re.search(r"\bplan|trip|itinerar|visit|days?\b|weekend", t):
        return {"stage": "intake", "missing": missing, "reason": "new trip, basics missing"}
    return {"stage": "plan", "missing": [], "reason": "build or change the plan"}


# ---------- what the model sees on one call -----------------------------------------------

class Result:
    def __init__(self, name, args, msg):
        self.name, self.args = name, args or {}
        self.text = message_text(msg)
        self.ok = getattr(msg, "status", "success") != "error"
        data = parse_json_object(self.text)
        if data is None:
            art = getattr(msg, "artifact", None)
            sc = art.get("structured_content") if isinstance(art, dict) else getattr(art, "structured_content", None)
            if isinstance(sc, dict):
                data = sc["result"] if set(sc) == {"result"} else sc
        self.data = data if isinstance(data, dict) else {}


class View:
    """The latest traveler message, its <state> block and the tool results since then."""

    def __init__(self, messages, tool_names, tool_choice):
        self.messages = messages
        self.names = {PREFIX.sub("", n): n for n in tool_names}
        self.final_only = isinstance(tool_choice, dict) and tool_choice.get("type") == "none"
        self.last = messages[-1]
        idx = 0
        for i, m in enumerate(messages):
            extra = getattr(m, "additional_kwargs", {}) or {}
            if m.type == "human" and "display" in extra:
                idx = i
        anchor = messages[idx]
        extra = anchor.additional_kwargs or {}
        self.text = extra.get("display", "")
        self.typed_during_approval = extra.get("turn_start") is False
        self.history = [(m.additional_kwargs or {}).get("display", "") for m in messages[:idx]
                        if m.type == "human" and (m.additional_kwargs or {}).get("turn_start")]
        self.prior_ai = [m for m in messages[:idx] if m.type == "ai"]
        self.state = parse_state(message_text(anchor))
        calls = {}
        for m in messages:
            for c in getattr(m, "tool_calls", None) or []:
                calls[c["id"]] = c
        self.results = []
        for m in messages[idx + 1:]:
            if m.type == "tool":
                c = calls.get(m.tool_call_id, {})
                self.results.append(Result(PREFIX.sub("", c.get("name", "")), c.get("args"), m))

    def all(self, name):
        return [r for r in self.results if r.name == name]

    def one(self, name):
        found = self.all(name)
        return found[-1] if found else None

    @property
    def trip(self):
        return self.state.get("trip") or {}

    @property
    def stage(self):
        if self.typed_during_approval:
            return "compare"
        return self.state.get("stage", "plan")


def parse_state(text: str) -> dict:
    s = {}
    m = re.search(r"now: \w{3} (\d{4}-\d\d-\d\d) (\d\d:\d\d)", text)
    if m:
        s["date"], s["time"] = m.group(1), m.group(2)
    s["shared"] = "location: shared" in text
    for key, pattern in [("stage", r"stage_hint: (\w+)"), ("remaining", r"remaining \$([\d,]+\.\d\d)"),
                         ("budget", r"budget: total \$([\d,]+\.\d\d)"), ("walk", r"walks at most (\d+) min"),
                         ("party", r"usual party (\d+)"), ("diet", r"diet (\w+)")]:
        m = re.search(pattern, text)
        if m:
            s[key] = m.group(1)
    for key in ("remaining", "budget"):
        if key in s:
            s[key] = float(s[key].replace(",", ""))
    s["walk"] = int(s.get("walk", 10))
    s["party"] = int(s.get("party", 2))
    s["refundable"] = "prefers refundable" in text
    m = re.search(r"^trip_record: (\{.*\})$", text, re.M)
    if m:
        try:
            s["trip"] = json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    return s


# ---------- building replies --------------------------------------------------------------

def money(x) -> str:
    return f"${float(x):,.2f}"


def per_person(x) -> str:
    return "free" if not x else f"{money(x)} pp"


def km(a, b) -> float:
    dlat, dlon = a["lat"] - b["lat"], (a["lon"] - b["lon"]) * math.cos(math.radians(a["lat"]))
    return math.hypot(dlat, dlon) * 111.0


def reply(analysis: str, text: str, **extra) -> AIMessage:
    return AIMessage(content=f"<analysis>{analysis}</analysis>{text}", id="demo-" + uuid.uuid4().hex[:12],
                     additional_kwargs=extra)


def call(v: View, analysis: str, calls: list, text: str = "") -> AIMessage:
    tool_calls = []
    for base, args in calls:
        if base not in v.names:
            return reply("tool missing", f"I can't reach the {base} tool right now, so I can't check that.")
        tool_calls.append({"name": v.names[base], "args": args, "id": "toolu_demo_" + uuid.uuid4().hex[:10],
                           "type": "tool_call"})
    return AIMessage(content=f"<analysis>{analysis}</analysis>{text}", tool_calls=tool_calls,
                     id="demo-" + uuid.uuid4().hex[:12])


def sources(*names) -> str:
    return "Verified: " + "; ".join(n for n in names if n)


# ---------- stage flows (one call = one ReAct step) ----------------------------------------

def intake(v: View) -> AIMessage:
    note = message_text(v.last)
    m = re.search(r"missing fields: ([^.]+)\.", note)
    missing = [x.strip() for x in (m.group(1) if m else "dates, budget").split(",") if x.strip()]
    asks = {"dates": "Which dates are you going?", "budget": "What is your total budget, including the hotel?",
            "city": "Which city are you visiting?", "travelers": "How many people are going?"}
    lines = [f"{i + 1}. {asks.get(f, f'What is the {f}?')}" for i, f in enumerate(missing[:3])]
    s = v.state
    diet = f", {s['diet']} food" if s.get("diet") and s["diet"] != "none" else ""
    defaults = (f"Until you tell me otherwise I'll plan for {s['party']} travelers, walks of {s['walk']} min at most "
                f"(taxi for longer legs){diet} and refundable bookings where possible.")
    return reply(f"INTAKE: missing {', '.join(missing)}; state profile defaults; no tools",
                 "Happy to plan it. " + ("One quick question:\n" if len(lines) == 1 else "A few quick questions:\n")
                 + "\n".join(lines) + "\n\n" + defaults)


def plan(v: View) -> AIMessage:
    s, trip = v.state, v.trip
    proposed = next((m.additional_kwargs.get("demo_plan") for m in reversed(v.prior_ai)
                     if (m.additional_kwargs or {}).get("demo_plan")), None)
    if proposed and AGREE.search(v.text):
        saved = v.one("save_itinerary")
        if not saved:
            return call(v, "PLAN: traveler agreed; save the proposed stops (booked stops stay untouched)",
                        [("save_itinerary", {"stops": proposed})])
        return reply("PLAN: saved; offer the next step",
                     f"Saved {saved.data.get('saved_stops', len(proposed))} stops to your trip record (see the sidebar). "
                     "Nothing has been bought. Want me to find the cheapest hotel for your dates next?")

    year = int((s.get("date") or "2026")[:4])
    fields = extract_fields(" ".join(v.history + [v.text]), year)
    fields.setdefault("travelers", trip.get("travelers") or s["party"])
    updates = {k: val for k, val in fields.items() if val and trip.get(k) != val}
    if updates and not v.one("set_trip_details"):
        return call(v, f"PLAN: save the trip basics the traveler gave ({', '.join(updates)})",
                    [("set_trip_details", updates)])
    t = {**trip, **fields}
    need = [label for key, label in [("city", "city"), ("start_date", "dates"), ("budget_usd", "budget")] if not t.get(key)]
    if need:
        return reply("PLAN: basics still missing", f"To plan the days I still need your {' and '.join(need)}. What are they?")
    budget = float(t["budget_usd"])
    travelers = int(t.get("travelers") or s["party"])
    start, end = Date.fromisoformat(t["start_date"]), Date.fromisoformat(t.get("end_date") or t["start_date"])
    days = [(start + timedelta(days=i)).isoformat() for i in range(min(5, (end - start).days + 1))]
    veg = s.get("diet") in ("vegetarian", "vegan")

    searches = v.all("places_search")
    if not searches:
        interests = " ".join(w for w in ["art", "history", "science"] if w in " ".join(v.history + [v.text]).lower())
        return call(v, f"PLAN: constraints = {travelers} travelers, budget {money(budget)}, walks <= {s['walk']} min"
                       f"{', vegetarian' if veg else ''}. Find candidates and the hotel price",
                    [("places_search", {"query": (interests or "art history") + " museum", "kind": "museum", "limit": 12}),
                     ("places_search", {"query": "lunch", "kind": "restaurant", "vegetarian": veg, "limit": 10}),
                     ("offers_search", {"kind": "hotel", "city": t["city"], "check_in": days[0],
                                        "check_out": (end + timedelta(days=1)).isoformat() if len(days) == 1 else t["end_date"],
                                        "guests": travelers})])
    sights = [p for r in searches if r.args.get("kind") == "museum" for p in r.data.get("results", [])
              if "kids" not in p.get("tags", [])]
    food = [p for r in searches if r.args.get("kind") == "restaurant" for p in r.data.get("results", [])]
    hotels = (v.one("offers_search").data if v.one("offers_search") else {}).get("offers", [])

    status = {(r.args.get("place_id"), r.args.get("date")): r.data for r in v.all("venue_status")}
    closed = {k for k, d in status.items() if d and not d.get("open_on_date")}
    pool, schedule = list(sights), []
    for day in days:
        picks = []
        for _ in range(2):
            options = [p for p in pool if (p["place_id"], day) not in closed]
            if not options:
                break
            if picks:
                options.sort(key=lambda p: km(p, picks[0]))
            pick = options[0]
            pool.remove(pick)
            picks.append(pick)
        schedule.append((day, picks))
    to_check = [(p["place_id"], day) for day, picks in schedule for p in picks if (p["place_id"], day) not in status]
    if to_check:
        return call(v, "PLAN: the index hours can be stale; check each pick on the venue's own page for its day",
                    [("venue_status", {"place_id": pid, "date": day}) for pid, day in to_check])

    used, days_plan = set(), []
    for day, picks in schedule:
        if not picks:
            continue
        lunch_spots = sorted(food, key=lambda f: (f["place_id"] in used, km(f, picks[0])))
        lunch = lunch_spots[0] if lunch_spots else None
        if lunch:
            used.add(lunch["place_id"])
        days_plan.append((day, picks, lunch))
    legs = []
    for day, picks, lunch in days_plan:
        chain = [picks[0]] + ([lunch] if lunch else []) + picks[1:]
        legs += [(a["place_id"], b["place_id"]) for a, b in zip(chain, chain[1:])]
    routes = {(r.args.get("origin"), r.args.get("destination"), r.args.get("mode")): r.data for r in v.all("route")}
    missing_legs = [(a, b, mode) for a, b in legs for mode in ("walk", "taxi") if (a, b, mode) not in routes]
    if missing_legs:
        return call(v, f"PLAN: order the stops; get walk and taxi times for each leg (walk only if <= {s['walk']} min)",
                    [("route", {"origin": a, "destination": b, "mode": mode}) for a, b, mode in missing_legs])

    def leg(a, b):
        walk, taxi = routes[(a, b, "walk")], routes[(a, b, "taxi")]
        if walk.get("minutes", 99) <= s["walk"]:
            return f"walk {walk['minutes']} min", 0.0
        return f"taxi {taxi['minutes']} min, {money(taxi['fare_usd'])}", float(taxi["fare_usd"])

    rows_by_day, terms, stops = [], [], []
    for day, picks, lunch in days_plan:
        rows = []
        chain = [(picks[0], "sight")] + ([(lunch, "lunch")] if lunch else []) + [(p, "sight") for p in picks[1:]]
        times = ["10:00", "12:30", "14:30"]
        prev = None
        for (place, role), slot in zip(chain, times):
            info = status.get((place["place_id"], day), {})
            hours = info.get("hours")
            if role == "sight" and hours and "-" in hours and slot < hours.split("-")[0]:
                slot = hours.split("-")[0]
            how, fare = leg(prev["place_id"], place["place_id"]) if prev else ("start of day", 0.0)
            if fare:
                terms.append(f"{fare:.2f}")
            if role == "lunch":
                price = float(place.get("avg_meal_usd") or 0)
                label = f"Lunch: {place['name']}" + (" (vegetarian)" if place.get("vegetarian") else "")
                cost = f"about {per_person(price)}"
            else:
                price = float(info.get("ticket_price_adult_usd", place.get("price_adult_usd")) or 0)
                label = place["name"] + (f" (open {hours})" if hours else "")
                cost = per_person(price)
            if price:
                terms.append(f"{price:.2f}*{travelers}")
            rows.append(f"| {slot} | {label} | {how} | {cost} |")
            stops.append({"date": day, "time": slot, "activity": label.split(" (open")[0], "place_id": place["place_id"],
                          "cost_usd": round(price * travelers, 2)})
            prev = place
        rows_by_day.append((day, rows))

    hotel = None
    if hotels:
        refundable = [h for h in hotels if "free cancellation" in h.get("cancellation", "").lower()]
        hotel = (refundable if s["refundable"] and refundable else hotels)[0]
    day_total = " + ".join(terms) or "0"
    exprs = {"day": day_total}
    if hotel:
        exprs["with_hotel"] = f"{day_total} + {hotel['total_usd']:.2f}"
    exprs["left"] = f"{budget:.2f} - ({exprs.get('with_hotel', day_total)})"
    done = {r.args.get("expression"): r.data for r in v.all("calculate")}
    todo = [e for e in exprs.values() if e not in done]
    if todo:
        return call(v, "PLAN: totals with calculate, then compare with the budget",
                    [("calculate", {"expression": e}) for e in todo])
    result = {k: done[e]["result_text"] for k, e in exprs.items()}

    out = [f"Here is a {len(days_plan)}-day plan for {travelers} in {t['city']}: two indoor sights a day, short legs "
           f"(walk up to {s['walk']} min, otherwise taxi){' and vegetarian lunches' if veg else ''}."]
    for day, rows in rows_by_day:
        d = Date.fromisoformat(day)
        out += ["", f"**{d.strftime('%a %b')} {d.day}**", "", "| Time | Activity | Getting there | Cost |",
                "|---|---|---|---|", *rows]
    out += ["", f"**Totals for {travelers}** (calculate): sights, lunches and taxis ${result['day']}.", ""]
    if hotel:
        out.append(f"With the {'cheapest refundable' if s['refundable'] else 'cheapest'} hotel, {hotel['item']} "
                   f"({money(hotel['total_usd'])}, {hotel['cancellation']}): ${result['with_hotel']} of your "
                   f"{money(budget)} budget, ${result['left']} left.")
    else:
        out.append(f"Budget left after these days: ${result['left']} of {money(budget)}.")
    fetched = next((d.get("fetched_at") for d in status.values() if d.get("fetched_at")), "")
    out += ["", "Nothing has been bought yet. Want me to save this plan to your trip record?", "",
            sources(f"venue pages for hours and prices (fetched {fetched})", "demo places index", "demo router",
                    "provider sandbox" if hotel else "", "calculate")]
    return reply("PLAN: stops ordered, hours checked on venue pages, totals vs budget; ask before saving",
                 "\n".join(out), demo_plan=stops)


def offers_args(v: View, kind: str) -> dict:
    trip, s = v.trip, v.state
    args = {"kind": kind, "city": trip.get("city") or "Boston", "guests": int(trip.get("travelers") or s["party"])}
    if kind == "hotel":
        args.update({"check_in": trip.get("start_date"), "check_out": trip.get("end_date")})
    else:
        found = extract_fields(v.text, int((s.get("date") or "2026")[:4]))
        args["date"] = found.get("start_date") or trip.get("start_date")
    return {k: val for k, val in args.items() if val}


def pick_offer(v: View, offers: list):
    words = {w for w in re.findall(r"[a-z]{4,}", v.text.lower())} - {"book", "cheapest", "hotel", "just", "dates", "with",
                                                                     "that", "this", "what", "about", "room", "tickets"}
    named = [o for o in offers if words & set(re.findall(r"[a-z]{4,}", o["item"].lower()))]
    if named:
        return named[0], "the one you named"
    if re.search(r"refund|cancel", v.text, re.I):
        refundable = [o for o in offers if "free cancellation" in o.get("cancellation", "").lower()]
        if refundable:
            return refundable[0], "the cheapest refundable offer"
    return offers[0], "the cheapest offer"


def book(v: View) -> AIMessage:
    done = v.one("request_booking")
    if done:
        text = done.text
        if text.startswith("BOOKED"):
            m = re.search(r"Confirmation (\S+)\. (.*?) · (.*?) · (.*?) · quantity (\d+) · \$([\d,]+\.\d\d) incl\. taxes · (.*?)\. Saved",
                          text)
            conf, provider, item, when, _, total, terms = m.groups() if m else ("?", "", "", "", "1", "0", "")
            total_f = float(total.replace(",", ""))
            calc = v.one("calculate")
            if v.state.get("remaining") is not None and not calc:
                return call(v, "BOOKED: update the remaining budget with calculate",
                            [("calculate", {"expression": f"{v.state['remaining']:.2f} - {total_f:.2f}"})])
            left = f" Remaining budget: ${calc.data['result_text']}." if calc else ""
            return reply("BOOKED: report the confirmation and what changed",
                         f"Booked: {item} ({provider}), {when}.\n\nConfirmation {conf} · ${total} incl. taxes · {terms}."
                         f"{left} The trip record in the sidebar is updated.\n\n"
                         + sources(f"{provider} sandbox (order confirmation)", "calculate" if calc else ""))
        if "did not approve" in text:
            return reply("NOT PURCHASED: traveler cancelled", "Okay, nothing was bought. "
                                                               "Want me to compare the other options for your dates instead?")
        if "already booked" in text:
            conf = re.search(r"confirmation (\S+?)\.", text)
            return reply("NOT PURCHASED: existing order", "That one is already booked"
                         + (f" (confirmation {conf.group(1)})" if conf else "") + ", so I did not buy it again.")
        return reply("NOT PURCHASED", "Nothing was bought: the offer could not be confirmed at the provider. "
                                      "Want me to look for the next option?")
    kind = "ticket" if re.search(r"ticket|entry|admission|museum|aquarium|tour", v.text, re.I) else "hotel"
    found = v.one("offers_search")
    if not found:
        return call(v, f"BOOK: find {kind} offers for the trip; 'just book' is not approval", [("offers_search", offers_args(v, kind))])
    offers = found.data.get("offers", [])
    if not offers:
        return reply("BOOK: no offers", "I found no bookable offers for that. Want me to try other dates?")
    offer, why = pick_offer(v, offers)
    return call(v, f"BOOK: {why} is {offer['offer_id']}; request_booking on its own so the app asks first",
                [("request_booking", {"offer_id": offer["offer_id"], "quantity": 1})],
                text=f"{why.capitalize()} is {offer['item']} from {offer['provider']}. "
                     "Please check the summary; nothing is bought until you confirm.")


def compare(v: View) -> AIMessage:
    kind = "ticket" if re.search(r"ticket|entry|admission|museum|tour", v.text, re.I) else "hotel"
    found = v.one("offers_search")
    if not found:
        return call(v, f"COMPARE: get {kind} offers on the same basis (total incl. taxes, terms)",
                    [("offers_search", offers_args(v, kind))])
    offers = found.data.get("offers", [])[:3]
    if not offers:
        return reply("COMPARE: no offers", "I found no offers to compare for those dates. Want me to try other dates?")
    stops = [x for x in v.trip.get("itinerary", []) if x.get("place_id")]
    dest = next((x for x in stops if x.get("status") == "booked"), stops[0] if stops else None)
    routes = {r.args.get("origin"): r.data for r in v.all("route")}
    if dest and kind == "hotel" and not routes:
        return call(v, f"COMPARE: transport from each hotel to {dest['activity']}",
                    [("route", {"origin": o["place_id"], "destination": dest["place_id"], "mode": "taxi"}) for o in offers])
    head = "| Option | Total incl. taxes | Cancellation |" + (" Taxi to " + dest["activity"].split(" (")[0] + " |" if routes else "")
    rows = [head, "|---|---|---|" + ("---|" if routes else "")]
    for o in offers:
        r = routes.get(o["place_id"])
        rows.append(f"| {o['item']} ({o['provider']}) | {money(o['total_usd'])} | {o['cancellation']} |"
                    + (f" {r['minutes']} min, {money(r['fare_usd'])} |" if r else ""))
    refundable = [o for o in offers if "free cancellation" in o["cancellation"].lower()]
    best = (refundable if v.state["refundable"] and refundable else offers)[0]
    why = "cheapest with free cancellation, which your profile prefers" if best in refundable and v.state["refundable"] else "cheapest total"
    return reply("COMPARE: max 3 options + 1 pick",
                 "\n".join(rows) + f"\n\nRecommendation: {best['item']}, the {why}. Want me to book it?\n\n"
                 + sources("provider sandbox offers", "demo router" if routes else ""))


def onsite(v: View) -> AIMessage:
    s = v.state
    today, now = s.get("date"), s.get("time", "12:00")
    stops = [x for x in v.trip.get("itinerary", []) if x.get("date") == today]
    words = set(re.findall(r"[a-z]{4,}", v.text.lower()))
    target = next((x for x in stops if x.get("place_id") and words & set(re.findall(r"[a-z]{4,}", x["activity"].lower()))), None)
    target = target or next((x for x in reversed(stops) if x.get("place_id") and (x.get("time") or "") <= now), None)
    booked = next((x for x in stops if x.get("status") == "booked" and (x.get("time") or "") > now and x.get("place_id")), None)
    origin = "current" if s["shared"] else (target or {}).get("place_id")
    pages = {r.args.get("place_id"): r.data for r in v.all("venue_status")}
    page = pages.get(target["place_id"]) if target else None
    wx = v.one("weather")
    if not wx:
        calls = ([("venue_status", {"place_id": target["place_id"], "date": today})] if target else []) + \
                [("weather", {"date": today, "hour": int(now[:2])})]
        return call(v, "ONSITE: confirm the closure on the venue's own page; check the weather", calls)
    at = wx.data.get("at_hour") or {}
    rain = (at.get("precip_prob") or 0) >= 50 or "rain" in (at.get("conditions") or "").lower()
    search = v.one("places_search")
    if not search:
        calls = [("places_search", {"query": "museum history", "near": origin, "open_at": f"{today}T{now}",
                                    "indoor_only": rain, "max_walk_min": s["walk"], "limit": 6})]
        if booked:
            calls.append(("route", {"origin": origin, "destination": booked["place_id"], "mode": "taxi",
                                    "arrive_by": booked["time"], "buffer_min": 20}))
        return call(v, f"ONSITE: {'rain, so indoor only' if rain else 'dry'}; open now, <= {s['walk']} min walk; "
                       f"protect the booked {booked['time'] if booked else 'stops'}", calls)
    skip = {(target or {}).get("place_id"), (booked or {}).get("place_id")}
    cands = [p for p in search.data.get("results", []) if p["place_id"] not in skip and p["kind"] != "restaurant"][:3]
    unchecked = [p for p in cands if p["place_id"] not in pages]
    if unchecked:
        return call(v, "ONSITE: confirm the candidates are open now on their own pages",
                    [("venue_status", {"place_id": p["place_id"], "date": today}) for p in unchecked])
    picks = [p for p in cands if pages[p["place_id"]].get("open_now", pages[p["place_id"]].get("open_on_date"))][:2]
    out = []
    if page and target:
        if page.get("open_on_date") is False:
            notice = page.get("notice") or "closed today"
            out.append(f"{page.get('name', target['activity'])}'s own page says it is closed today: {notice} "
                       "The map index still lists it as open, so I went with the page.")
        else:
            out.append(f"{page.get('name', target['activity'])}'s own page lists it as open today ({page.get('hours')}).")
    weather_line = (f"Rain is likely ({at.get('precip_prob')}% around {at.get('hour')}:00), so I kept to indoor places"
                    if rain else "It should stay dry; here are places") + f" within your {s['walk']} min walking limit:"
    out.append(weather_line)
    items = []
    for i, p in enumerate(picks):
        pg = pages[p["place_id"]]
        hours = pg.get("hours") or ""
        price = pg.get("ticket_price_adult_usd", p.get("price_adult_usd"))
        items.append(f"{i + 1}. **{p['name']}**: {p.get('walk_min_from_origin')} min walk"
                     + (f", open until {hours.split('-')[1]}" if "-" in hours else "")
                     + (f", {money(price)} per adult" if price else ", free entry") + ".")
    if items:
        out.append("\n".join(items))
    else:
        out.append("Nothing indoor is open within that walk right now.")
    r = v.one("route")
    if booked and r:
        out.append(f"To keep your {booked['time']} {booked['activity'].split(' (')[0]} booking with a 20 min buffer, "
                   f"leave by {r.data['latest_departure']} by taxi ({r.data['minutes']} min, {money(r.data['fare_usd'])}).")
    out.append("Which one would you like?" if picks else "Want me to look a bit further away, by taxi?")
    out.append(sources(f"venue pages (fetched {now})", "demo forecast", "demo places index", "demo router" if r else ""))
    return reply("ONSITE: 2 options + leave-by time; booked slot protected", "\n\n".join(out))


def monitor(v: View) -> AIMessage:
    s = v.state
    today, now = s.get("date"), s.get("time", "12:00")
    nxt = [x for x in v.trip.get("itinerary", []) if x.get("date") == today and (x.get("time") or "") > now and x.get("place_id")]
    stop = next((x for x in nxt if x.get("status") == "booked"), nxt[0] if nxt else None)
    if not stop:
        return reply("MONITOR: nothing timed later today", "Nothing else is scheduled for later today, so you have no "
                                                           "time pressure. Want ideas for the rest of the day?")
    if not s["shared"]:
        return reply("MONITOR: need location", "Where are you now? If you share your location in the sidebar, "
                                               "I'll check the timing to your next stop.")
    routes = {r.args.get("mode"): r.data for r in v.all("route")}
    if not routes:
        return call(v, f"MONITOR: protect {stop['activity']} at {stop['time']}; latest departure with a 20 min buffer",
                    [("route", {"origin": "current", "destination": stop["place_id"], "mode": "taxi",
                                "arrive_by": stop["time"], "buffer_min": 20}),
                     ("route", {"origin": "current", "destination": stop["place_id"], "mode": "walk"})])
    taxi, walk = routes["taxi"], routes.get("walk", {})
    name = stop["activity"].split(" (")[0]
    return reply("MONITOR: report timing; ask before replanning",
                 f"To reach {name} at {stop['time']} with a 20 min buffer, leave by {taxi['latest_departure']} by taxi "
                 f"({taxi['minutes']} min, {money(taxi['fare_usd'])})."
                 + (f" Walking would take {walk['minutes']} min." if walk else "")
                 + (" It is booked, so I won't move it." if stop.get("status") == "booked" else "")
                 + " Should I rearrange the rest of today around it?\n\n" + sources("demo router"))


def revise(v: View) -> AIMessage:
    """The output check held a draft back: label what it could not match, add sources, trim questions."""
    problems = message_text(v.last)
    draft = next((message_text(m) for m in reversed(v.messages) if m.type == "ai"), "")
    draft = re.sub(r"<analysis>.*?</analysis>", "", draft, flags=re.S).strip()
    m = re.search(r"not found in any tool result or the trip record: ([^;]+)", problems)
    flagged = [x.strip() for x in m.group(1).split(",")] if m else []
    lines = [line + " (not verified)" if any(f and f in line for f in flagged) else line for line in draft.splitlines()]
    text = "\n".join(lines)
    if "questions; ask at most" in problems:
        head, _, tail = text.rpartition("?")
        text = head.replace("?", ".") + "?" + tail
    if 'add a "Verified:" line' in problems:
        text += "\n\nVerified: demo data tools (see the agent steps)"
    return reply("Check held the draft back: mark unmatched numbers, keep the rest", text)


def final_answer(v: View) -> AIMessage:
    return reply("Tool budget used up: answer without new facts",
                 "I couldn't finish every check this turn, so I won't state prices or times yet. "
                 "Could you ask again with one thing at a time?")


FLOWS = {"plan": plan, "intake": plan, "book": book, "compare": compare, "onsite": onsite, "monitor": monitor}


def agent_step(messages, tool_names, tool_choice) -> AIMessage:
    v = View(messages, tool_names, tool_choice)
    extra = getattr(v.last, "additional_kwargs", {}) or {}
    if v.last.type == "human" and extra.get("app_feedback"):
        return revise(v)
    if v.last.type == "human" and extra.get("app_note"):
        return intake(v) if "INTAKE" in message_text(v.last) else final_answer(v)
    if v.final_only:
        return final_answer(v)
    try:
        return FLOWS.get(v.stage, plan)(v)
    except Exception as exc:  # a demo rule did not fit this conversation
        return reply(f"demo rule failed: {type(exc).__name__}",
                     "In demo mode I follow fixed rules, and this request is outside them. "
                     "Try one of the scenarios in the sidebar, or add an API key for the full model.")


# ---------- the ChatAnthropic look-alike the graph uses ---------------------------------------

def route_prompt(prompt: str) -> str:
    latest = (re.search(r"^Latest message: (.*)$", prompt, re.M) or [None, ""])[1]
    unknown = (re.search(r"^Unknown in the trip record: (.*)$", prompt, re.M) or [None, "none"])[1]
    block = re.search(r"Recent traveler messages \(oldest first\):\n(.*?)\nLatest message:", prompt, re.S)
    earlier = [line[2:] for line in (block.group(1).splitlines() if block else []) if line.startswith("- ") and line != "- (none)"]
    missing = [] if unknown.strip() == "none" else [x.strip() for x in unknown.split(",")]
    return json.dumps(classify(latest, earlier, missing))


class _Bound:
    def __init__(self, tools, tool_choice):
        self.tool_names = [t.name for t in tools]
        self.tool_choice = tool_choice

    async def ainvoke(self, messages):
        return agent_step(messages, self.tool_names, self.tool_choice)


class DemoChat:
    """Same calls as ChatAnthropic in agent/graph.py: bind_tools(...).ainvoke(...) and ainvoke(...)."""

    def __init__(self, model: str = "demo", **_):
        self.model = model

    def bind_tools(self, tools, tool_choice=None):
        return _Bound(tools, tool_choice)

    async def ainvoke(self, messages):  # unbound = the router call
        prompt = message_text(messages[-1])
        return AIMessage(content=route_prompt(prompt), id="demo-" + uuid.uuid4().hex[:12])
