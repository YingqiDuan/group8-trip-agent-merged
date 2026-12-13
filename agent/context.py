"""Builds the per-turn <state> block: the short-term context the app adds to each message."""
import json
from datetime import datetime

from . import store

REQUIRED = {"city": "city", "start_date": "dates", "end_date": "dates", "travelers": "travelers", "budget_usd": "budget"}


def trip_missing(t: dict) -> list:
    out = []
    for key, label in REQUIRED.items():
        if not t.get(key) and label not in out:
            out.append(label)
    return out


def known_fields(t: dict) -> str:
    parts = [f"city={t.get('city') or '?'}",
             f"dates={t.get('start_date') or '?'} to {t.get('end_date') or '?'}",
             f"travelers={t.get('travelers') or '?'}",
             f"budget={t.get('budget_usd') or '?'}",
             f"orders={len(t.get('orders', []))}"]
    return ", ".join(parts)


def fmt_now(now: str) -> str:
    try:
        return datetime.strptime(now, "%Y-%m-%dT%H:%M").strftime("%a %Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(now)


def on_trip(t: dict, now: str) -> bool:
    day = (now or "")[:10]
    return bool(t.get("start_date") and t.get("end_date") and t["start_date"] <= day <= t["end_date"])


def profile_line(p: dict) -> str:
    bits = []
    if p.get("party_size"):
        bits.append(f"usual party {p['party_size']}")
    if p.get("walking_limit_min"):
        bits.append(f"walks at most {p['walking_limit_min']} min at a time")
    if p.get("diet"):
        bits.append(f"diet {p['diet']}")
    if p.get("accessibility"):
        bits.append("accessibility: " + ", ".join(p["accessibility"]))
    if p.get("refundable_preferred"):
        bits.append("prefers refundable bookings")
    if p.get("language"):
        bits.append(f"language {p['language']}")
    return "; ".join(bits) or "none saved"


def trip_view(t: dict) -> dict:
    keep = ("trip_id", "city", "start_date", "end_date", "travelers", "budget_usd")
    view = {k: t.get(k) for k in keep}
    view["orders"] = [{k: o.get(k) for k in ("confirmation", "provider", "item", "date", "time", "check_in",
                                               "check_out", "total_usd", "cancellation", "status", "created_at",
                                               "booked_via")}
                      for o in t.get("orders", [])]
    view["itinerary"] = [{k: s.get(k) for k in ("date", "time", "activity", "place_id", "cost_usd", "status")}
                         for s in t.get("itinerary", [])][-30:]
    return view


def state_block(stage_hint: str, pending: dict | None = None) -> str:
    t, p, s = store.trip(), store.profile(), store.session()
    budget, spent, remaining = store.budget_summary(t)
    loc = s.get("location") if s.get("share_location") else None
    lines = ["<state>",
             f"now: {fmt_now(s.get('now'))} local time" + (" (during the trip)" if on_trip(t, s.get("now")) else ""),
             ("location: shared, " + f"{loc.get('label')} ({loc['lat']:.4f}, {loc['lon']:.4f}); use origin \"current\""
              if loc else "location: not shared"),
             f"stage_hint: {stage_hint}"]
    if budget is not None:
        lines.append(f"budget: total ${float(budget):,.2f}; spent ${spent:,.2f} on confirmed orders; remaining ${remaining:,.2f}")
    else:
        lines.append("budget: not set")
    lines.append("profile (long-term memory, from the traveler's own words): " + profile_line(p))
    lines.append("trip_record: " + json.dumps(trip_view(t), separators=(",", ":")))
    lines.append("pending_approval: " + (pending.get("summary", "yes") if pending else "none"))
    lines.append("</state>")
    return "\n".join(lines)
