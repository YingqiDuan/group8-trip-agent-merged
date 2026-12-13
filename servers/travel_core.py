"""Logic behind the travel MCP server: places index, routes, weather, venue pages.

Kept free of MCP imports so it can be unit-tested directly. All data is a demo
snapshot (see data/*.json); the optional live weather call uses Open-Meteo.
"""
import contextvars
import json
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_DIR = Path(os.environ.get("TRIP_AGENT_STATE_DIR", ROOT / "demo_state"))
# In HTTP mode one server serves every session: the server sets the session's folder per request.
_STATE_OVERRIDE = contextvars.ContextVar("trip_state_dir", default=None)


def state_dir() -> Path:
    return _STATE_OVERRIDE.get() or STATE_DIR


def use_state_dir(path):
    return _STATE_OVERRIDE.set(Path(path))


def reset_state_dir(token):
    _STATE_OVERRIDE.reset(token)

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
INDEX_SOURCE = "Demo places index (OpenStreetMap-style sample data)"
PAGE_SOURCE = "Demo snapshot of the venue's own page (sample data)"
ROUTER_SOURCE = "Demo router estimate (straight-line distance x detour factor)"
WEATHER_DEMO_SOURCE = "Demo forecast (sample data)"
WEATHER_LIVE_SOURCE = "Open-Meteo forecast API"

WALK_KMH, WALK_DETOUR = 4.8, 1.25
TAXI_KMH, ROAD_DETOUR = 20.0, 1.4
TRANSIT_KMH = 18.0
BOSTON = (42.3601, -71.0589)


class ToolFailure(Exception):
    """Raised for errors the model should read (converted to MCP isError results)."""


def _load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def session():
    """Simulated clock and shared location, written by the UI (demo controls)."""
    try:
        return json.loads((state_dir() / "session.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def now_local():
    return session().get("now") or datetime.now().strftime("%Y-%m-%dT%H:%M")


def places():
    return _load("boston_places.json")["places"]


def place_by_id(pid):
    pid = (pid or "").strip().lower()
    for p in places():
        if p["id"] == pid:
            return p
    for p in places():  # fall back to a name match
        if pid and (pid in p["name"].lower() or p["name"].lower().startswith(pid)):
            return p
    return None


def km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dphi, dlam = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def walk_minutes(dist_km):
    return max(1, math.ceil(dist_km * WALK_DETOUR / WALK_KMH * 60))


def _hhmm(value):
    """Accept 'HH:MM' or 'YYYY-MM-DDTHH:MM' and return 'HH:MM'."""
    if not value:
        return None
    value = str(value).strip()
    if "T" in value:
        value = value.split("T", 1)[1]
    parts = value.split(":")
    if len(parts) < 2:
        raise ToolFailure(f"Time must look like HH:MM, got {value!r}")
    return f"{int(parts[0]):02d}:{int(parts[1][:2]):02d}"


def _date(value):
    if not value:
        return now_local().split("T")[0]
    value = str(value).strip()
    return value.split("T")[0]


def _add_minutes(hhmm, minutes):
    t = datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=minutes)
    return t.strftime("%H:%M")


def hours_on(place, date_str):
    day = DAYS[datetime.strptime(date_str, "%Y-%m-%d").weekday()]
    spec = place.get("hours", {})
    return spec.get(day, spec.get("default"))


def is_open(spec, hhmm):
    if not spec or spec == "closed":
        return False
    if spec == "24h":
        return True
    start, end = spec.split("-")
    return start <= hhmm < end


def resolve(point):
    """A place_id, a name, 'lat,lon', or 'current' (the traveler's shared location)."""
    point = str(point or "").strip()
    if point.lower() in ("current", "current_location", "me", "here"):
        s = session()
        loc = s.get("location") if s.get("share_location") else None
        if not loc:
            raise ToolFailure("Location is not shared, so 'current' cannot be used. Ask the traveler where they are.")
        return loc["lat"], loc["lon"], loc.get("label", "current location")
    if "," in point:
        try:
            lat, lon = (float(x) for x in point.split(",", 1))
            return lat, lon, f"{lat:.4f},{lon:.4f}"
        except ValueError:
            pass
    p = place_by_id(point)
    if not p:
        raise ToolFailure(f"Unknown place {point!r}. Use a place_id from places_search, 'lat,lon' or 'current'.")
    return p["lat"], p["lon"], p["name"]


def _tokens(text):
    return {t for t in "".join(c.lower() if c.isalnum() else " " for c in text).split() if len(t) > 2}


def places_search(query="", near=None, open_at=None, kind=None, indoor_only=False, vegetarian=False,
                  wheelchair=False, max_walk_min=None, limit=8):
    """Filter first (hard rules), then rank (keyword match + popularity - distance)."""
    origin = resolve(near) if near else None
    date = hhmm = None
    if open_at:
        date, hhmm = _date(open_at), _hhmm(open_at)
    q = _tokens(query or "")
    kept, dropped = [], {"kind": 0, "indoor": 0, "vegetarian": 0, "wheelchair": 0, "closed": 0, "too_far": 0}
    for p in places():
        if p["kind"] == "hotel" and kind != "hotel":
            continue
        if kind and p["kind"] != kind:
            dropped["kind"] += 1
            continue
        if indoor_only and not p.get("indoor"):
            dropped["indoor"] += 1
            continue
        if vegetarian and not p.get("vegetarian"):
            dropped["vegetarian"] += 1
            continue
        if wheelchair and not p.get("wheelchair"):
            dropped["wheelchair"] += 1
            continue
        walk = walk_minutes(km(origin[0], origin[1], p["lat"], p["lon"])) if origin else None
        if max_walk_min is not None and walk is not None and walk > int(max_walk_min):
            dropped["too_far"] += 1
            continue
        spec = hours_on(p, date) if date else None
        if open_at and not is_open(spec, hhmm):
            dropped["closed"] += 1
            continue
        words = _tokens(" ".join([p["name"], p["kind"], " ".join(p.get("tags", []))]))
        score = 2 * len(q & words) + p.get("popularity", 0) / 20 - (walk or 0) / 10
        kept.append((score, p, walk, spec))
    kept.sort(key=lambda x: -x[0])
    results = []
    for score, p, walk, spec in kept[: max(1, int(limit))]:
        item = {
            "place_id": p["id"], "name": p["name"], "kind": p["kind"], "tags": p.get("tags", []),
            "address": p.get("address"), "indoor": p.get("indoor"), "wheelchair": p.get("wheelchair"),
            "vegetarian": p.get("vegetarian"), "lat": p["lat"], "lon": p["lon"],
        }
        if walk is not None:
            item["walk_min_from_origin"] = walk
        if spec:
            item["index_hours_on_date"] = spec
        if "price_adult_usd" in p:
            item["price_adult_usd"] = p["price_adult_usd"]
        if "avg_meal_usd" in p:
            item["avg_meal_usd"] = p["avg_meal_usd"]
        results.append(item)
    return {
        "query": query, "origin": origin[2] if origin else None, "open_at": open_at,
        "filters_dropped": {k: v for k, v in dropped.items() if v}, "results": results,
        "source": INDEX_SOURCE, "fetched_at": now_local(),
        "note": "Index hours can be out of date. Confirm with venue_status before relying on them.",
    }


def route(origin, destination, mode="walk", depart_at=None, arrive_by=None, buffer_min=0):
    a, b = resolve(origin), resolve(destination)
    dist = km(a[0], a[1], b[0], b[1])
    mode = (mode or "walk").lower()
    if mode == "walk":
        minutes, fare, path_km = walk_minutes(dist), 0.0, dist * WALK_DETOUR
    elif mode == "taxi":
        path_km = dist * ROAD_DETOUR
        minutes = math.ceil(3 + path_km / TAXI_KMH * 60)
        fare = round(3.00 + 2.20 * path_km / 1.609 + 0.40 * minutes, 2)
    elif mode == "transit":
        path_km = dist * 1.3
        minutes = math.ceil(8 + path_km / TRANSIT_KMH * 60)
        fare = 2.40
    else:
        raise ToolFailure("mode must be walk, taxi or transit")
    out = {
        "origin": a[2], "destination": b[2], "mode": mode, "minutes": minutes,
        "distance_km": round(path_km, 1), "fare_usd": fare,
        "source": ROUTER_SOURCE, "fetched_at": now_local(),
    }
    if depart_at:
        start = _hhmm(depart_at)
        out.update({"depart_at": start, "arrive_at": _add_minutes(start, minutes)})
    if arrive_by:
        target, buf = _hhmm(arrive_by), int(buffer_min or 0)
        out.update({"arrive_by": target, "buffer_min": buf,
                    "latest_departure": _add_minutes(target, -(minutes + buf))})
    return out


def _live_weather(date):
    params = urllib.parse.urlencode({
        "latitude": BOSTON[0], "longitude": BOSTON[1], "timezone": "America/New_York",
        "hourly": "temperature_2m,precipitation_probability", "start_date": date, "end_date": date,
    })
    with urllib.request.urlopen(f"https://api.open-meteo.com/v1/forecast?{params}", timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    hours = data["hourly"]
    hourly = []
    for t, temp, prob in zip(hours["time"], hours["temperature_2m"], hours["precipitation_probability"]):
        h = int(t[11:13])
        if h % 3 == 0 and 6 <= h <= 21:
            hourly.append({"hour": h, "temp_c": temp, "precip_prob": prob,
                           "conditions": "Rain likely" if (prob or 0) >= 60 else "Dry or light showers"})
    wet = [x["hour"] for x in hourly if (x["precip_prob"] or 0) >= 60]
    summary = f"Rain likely around {wet[0]}:00-{wet[-1]}:00" if wet else "Mostly dry"
    temps = [x["temp_c"] for x in hourly if x["temp_c"] is not None]
    return {"date": date, "summary": summary, "high_c": max(temps) if temps else None,
            "low_c": min(temps) if temps else None, "hourly": hourly}


def weather(date=None, hour=None):
    date = _date(date)
    result, source = None, WEATHER_DEMO_SOURCE
    if os.environ.get("WEATHER_LIVE") == "1":
        try:
            result, source = _live_weather(date), WEATHER_LIVE_SOURCE
        except Exception as exc:  # fall back to the demo data, and say so
            source = f"{WEATHER_DEMO_SOURCE}; live call failed ({type(exc).__name__})"
    if result is None:
        day = _load("boston_weather.json")["days"].get(date)
        if not day:
            return {"date": date, "available": False, "note": "No forecast for this date.",
                    "source": source, "fetched_at": now_local()}
        result = {"date": date, **day}
    if hour is not None and result.get("hourly"):
        result["at_hour"] = min(result["hourly"], key=lambda x: abs(x["hour"] - int(hour)))
    result.update({"source": source, "fetched_at": now_local()})
    return result


def venue_status(place_id, date=None):
    p = place_by_id(place_id)
    if not p:
        raise ToolFailure(f"Unknown place {place_id!r}. Use a place_id from places_search.")
    date = _date(date)
    page = _load("boston_venue_pages.json")["pages"].get(p["id"], {})
    notice = page.get("closures", {}).get(date)
    spec = hours_on(p, date)
    open_day = notice is None and spec not in (None, "closed")
    out = {
        "place_id": p["id"], "name": p["name"], "date": date, "open_on_date": open_day,
        "hours": "closed" if notice else spec, "notice": notice,
        "last_updated": page.get("last_updated"), "source": PAGE_SOURCE, "fetched_at": now_local(),
    }
    now = now_local()
    if now.startswith(date) and "T" in now:
        out["open_now"] = open_day and is_open(spec, _hhmm(now))
        out["checked_at"] = _hhmm(now)
    if "price_adult_usd" in page or "price_adult_usd" in p:
        out["ticket_price_adult_usd"] = page.get("price_adult_usd", p.get("price_adult_usd"))
    if "avg_meal_usd" in p:
        out["avg_meal_usd"] = p["avg_meal_usd"]
    return out
