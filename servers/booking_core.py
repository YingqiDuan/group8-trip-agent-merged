"""Logic behind the booking MCP server: a fictional provider sandbox.

Scenarios (set in the UI sidebar, stored in demo_state/session.json):
  normal        offers keep their price
  price_change  from the second offer_get of an offer, its total rises by 7.5 %
  timeout       the first purchase per idempotency key creates the order but
                reports a timeout, so the caller must look it up before retrying
"""
import contextvars
import hashlib
import json
import os
from datetime import datetime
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
SOURCE = "Demo provider sandbox (fictional offers and prices)"
PRICE_RISE = 1.075


class ToolFailure(Exception):
    """Raised for errors the model or the graph should read (MCP isError results)."""


def _session():
    try:
        return json.loads((state_dir() / "session.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _now():
    return _session().get("now") or datetime.now().strftime("%Y-%m-%dT%H:%M")


def _scenario():
    return _session().get("provider_scenario", "normal")


def _state_path():
    return state_dir() / "provider_state.json"


def _load_state():
    try:
        st = json.loads(_state_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    st.setdefault("orders", [])
    st.setdefault("offer_gets", {})
    st.setdefault("timeouts_fired", [])
    return st


def _save_state(st):
    state_dir().mkdir(parents=True, exist_ok=True)
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    tmp.replace(_state_path())


def _offers():
    return json.loads((DATA / "offers.json").read_text(encoding="utf-8"))["offers"]


def _find(offer_id):
    for o in _offers():
        if o["offer_id"] == offer_id:
            return o
    return None


def _current(offer, st):
    o = dict(offer)
    if _scenario() == "price_change" and st["offer_gets"].get(o["offer_id"], 0) >= 2:
        o["total_usd"] = round(o["total_usd"] * PRICE_RISE, 2)
        o["taxes_fees_usd"] = round(o.get("taxes_fees_usd", 0) * PRICE_RISE, 2)
        o["price_changed_since_first_quote"] = True
    return o


def offers_search(kind, city="Boston", check_in=None, check_out=None, date=None, place_id=None, guests=2):
    kind = (kind or "").lower()
    if kind not in ("hotel", "ticket"):
        raise ToolFailure("kind must be 'hotel' or 'ticket'")
    st = _load_state()
    found = []
    for o in _offers():
        if o["kind"] != kind or o["city"].lower() != (city or "Boston").lower():
            continue
        if kind == "hotel" and ((check_in and o["check_in"] != check_in) or (check_out and o["check_out"] != check_out)):
            continue
        if kind == "ticket" and ((date and o["date"] != date) or (place_id and o["place_id"] != place_id)):
            continue
        if guests and o.get("guests") and int(guests) > o["guests"]:
            continue
        found.append(_current(o, st))
    found.sort(key=lambda o: o["total_usd"])
    out = {"offers": found, "count": len(found), "currency": "USD", "totals_include": "taxes and fees",
           "source": SOURCE, "fetched_at": _now()}
    if not found:
        out["note"] = "No matching offers. The demo sandbox covers Boston, Nov 19-22, 2026."
    return out


def offer_get(offer_id):
    """Fresh quote for one offer. Used by the app before and after the traveler approves."""
    st = _load_state()
    base = _find(offer_id)
    if not base:
        raise ToolFailure(f"UNKNOWN_OFFER: {offer_id}")
    st["offer_gets"][offer_id] = st["offer_gets"].get(offer_id, 0) + 1
    _save_state(st)
    return {"offer": _current(base, st), "source": SOURCE, "fetched_at": _now()}


def _confirmation(provider, key):
    prefix = "".join(c for c in provider if c.isupper())[:3] or "ORD"
    return f"{prefix}-{hashlib.sha1(key.encode()).hexdigest()[:5].upper()}"


def approved_order(cur, quantity, idempotency_key, approved_total, created_at):
    """Validate the reviewed amount against the fresh sandbox offer before creating an order."""
    quantity = max(1, int(quantity))
    total = round(cur["total_usd"] * quantity, 2)
    if abs(total - float(approved_total)) > 0.005:
        raise ToolFailure(f"PRICE_CHANGED: current total is ${total:.2f}, approved ${float(approved_total):.2f}. Nothing was charged.")
    return {
        "order_id": f"ord_{hashlib.sha1(idempotency_key.encode()).hexdigest()[:8]}",
        "confirmation": _confirmation(cur["provider"], idempotency_key),
        "provider": cur["provider"], "item": cur["item"], "offer_id": cur["offer_id"], "kind": cur["kind"],
        "date": cur.get("date") or cur.get("check_in"), "time": cur.get("time"),
        "check_in": cur.get("check_in"), "check_out": cur.get("check_out"),
        "quantity": quantity, "total_usd": total, "cancellation": cur["cancellation"],
        "status": "confirmed", "idempotency_key": idempotency_key, "created_at": created_at,
        "booked_via": "this app, approved by the traveler",
    }


def purchase(offer_id, quantity, idempotency_key, approved_total):
    """Buy an offer. Idempotent per key; refuses if the total differs from the approved one."""
    st = _load_state()
    for o in st["orders"]:
        if o.get("idempotency_key") == idempotency_key:
            return {"order": o, "replayed": True, "source": SOURCE, "fetched_at": _now()}
    base = _find(offer_id)
    if not base:
        raise ToolFailure(f"UNKNOWN_OFFER: {offer_id}")
    cur = _current(base, st)
    order = approved_order(cur, quantity, idempotency_key, approved_total, _now())
    st["orders"].append(order)
    if _scenario() == "timeout" and idempotency_key not in st["timeouts_fired"]:
        st["timeouts_fired"].append(idempotency_key)
        _save_state(st)
        raise ToolFailure("TIMEOUT: the provider did not confirm within 10 s. The order may or may not exist. "
                          "Call order_lookup with the same idempotency_key before any retry.")
    _save_state(st)
    return {"order": order, "source": SOURCE, "fetched_at": _now()}


def order_lookup(idempotency_key=None, offer_id=None, trip_id=None):
    """Look up orders for a single trip inside the active session."""
    if not trip_id:
        raise ToolFailure("trip_id is required: order lookups are scoped to one trip.")
    st = _load_state()
    orders = [o for o in st["orders"]
              if str(o.get("idempotency_key", "")).rsplit("-", 2)[0] == trip_id
              and (not idempotency_key or o.get("idempotency_key") == idempotency_key)
              and (not offer_id or o.get("offer_id") == offer_id)]
    return {"orders": orders, "count": len(orders), "trip_id": trip_id, "source": SOURCE, "fetched_at": _now()}
