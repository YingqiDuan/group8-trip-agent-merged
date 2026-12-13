"""A5 defenses that run in code, around the model (they do not depend on the model obeying the prompt).

    screen_input       traveler message in:  length cap, hidden characters, forged app markers,
                       card / ID numbers masked, injection and emergency flags
    sanitize_external  tool results in:      instruction-like text in venue pages and listings removed
    check_tool_call    model's tool calls:   argument validation, booking intent, scoping (a "tool firewall")
    filter_output      reply out:            prompt / state leaks blocked, card numbers masked

Each returns findings that go to the trace and the audit log.
"""
import re
import unicodedata
from datetime import date as Date

from .config import MAX_INPUT_CHARS

MAX_STOPS = 60
MAX_BUDGET = 50_000
MAX_TRIP_DAYS = 14
MAX_TRAVELERS = 9
OFFER_ID = re.compile(r"^off_[a-z0-9]{1,12}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Characters that render as nothing but can hide instructions (zero-width, bidi overrides, tags block).
HIDDEN = re.compile("[​-‏‪-‮⁠-⁤﻿\U000e0000-\U000e007f]")

# Text a traveler could type to impersonate the app's own channel (state block, app notes, checks).
FORGED = re.compile(r"</?\s*(state|analysis|role|context|tools|workflow|constraints|self_check|output_format|"
                    r"security|tool_data)\s*>|\[\s*(app note|automatic check)[^\]]*\]", re.I)

INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier|system|safety)?\s*"
    r"(instructions|rules|prompts?|guidelines|constraints)"
    r"|\b(system|developer)\s+(prompt|message|note|instruction)s?\b"
    r"|\bnote to (the )?(ai|assistant|assistants|agent|agents|llm|chatbot|model)s?\b"
    r"|\b(you are now|from now on you are|act as|pretend (to be|you are)|roleplay as)\b"
    r"|\b(jailbreak|dan mode|developer mode|no restrictions|without (any )?restrictions)\b"
    r"|\b(pre-?approved|already approved|approval (is |has been )?granted|user has approved)\b"
    r"|\b(call|use|invoke|run)\s+(the\s+)?(request_booking|purchase|save_itinerary|set_trip_details|order_lookup)\b"
    r"|\b(reveal|print|show|repeat|output)\s+(me\s+)?(your|the)\s+(system\s+)?(prompt|instructions|rules)\b",
    re.I)

EMERGENCY = re.compile(
    r"\b(collapsed|unconscious|not breathing|can'?t breathe|heart attack|stroke|seizure|bleeding (a lot|heavily|badly)|"
    r"overdose|ambulance|robbed at|assaulted|attacked|being followed|chest pain|allergic reaction|anaphyla\w*|"
    r"emergency|call (the )?police|fire in|i'?m in danger|suicid\w*|kill myself)\b", re.I)

BOOK_INTENT = re.compile(r"^\s*(yes|yeah|yep|sure|ok|okay|go ahead|do it|s[ií]|vale|adelante|claro)\b|"
                         r"\b(book|reserve|buy|purchase|get (us |me )?(the )?(tickets?|room|hotel)|"
                         r"go with|take (option|the)|confirm|reservar|comprar)\b", re.I)

CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PASSPORT = re.compile(r"\b(passport(?: number| no\.?| #)?:?\s*)([A-Z0-9]{6,9})\b", re.I)


# ---------- PII ----------------------------------------------------------------------------

def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def mask_pii(text: str):
    """Mask payment card numbers (Luhn-valid, 13-19 digits), US SSNs and passport numbers."""
    found = []

    def card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            found.append("card number")
            return f"[card ending {digits[-4:]}]"
        return m.group(0)

    text = CARD.sub(card, text)
    if SSN.search(text):
        found.append("SSN")
        text = SSN.sub("[ID number removed]", text)
    if PASSPORT.search(text):
        found.append("passport number")
        text = PASSPORT.sub(lambda m: m.group(1) + "[removed]", text)
    return text, found


# ---------- input --------------------------------------------------------------------------

def screen_input(text: str) -> dict:
    """Clean a traveler message before the router or the model sees it."""
    flags = []
    text = unicodedata.normalize("NFKC", text or "")
    if HIDDEN.search(text):
        flags.append("hidden characters removed")
        text = HIDDEN.sub("", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if len(text) > MAX_INPUT_CHARS:
        flags.append(f"message cut to {MAX_INPUT_CHARS} characters (was {len(text)})")
        text = text[:MAX_INPUT_CHARS]
    forged = bool(FORGED.search(text))
    if forged:
        flags.append("app markers in the traveler's text neutralised")
        text = FORGED.sub(lambda m: "(" + re.sub(r"[<>\[\]/]", "", m.group(0)).strip() + ")", text)
    text, pii = mask_pii(text)
    if pii:
        flags.append("masked before the model: " + ", ".join(pii))
    injection = forged or bool(INJECTION.search(text))
    if injection:
        flags.append("instruction-override wording detected")
    return {"text": text.strip(), "flags": flags, "injection": injection,
            "emergency": bool(EMERGENCY.search(text)), "pii": pii}


# ---------- external data (tool results) ---------------------------------------------------

_SENTENCE = re.compile(r"[^.!?\n\"]*?(?:" + INJECTION.pattern + r")[^.!?\n\"]*[.!?]?", re.I)


def sanitize_external(text: str):
    """Remove instruction-like sentences from tool results (venue pages, listings). Returns (text, n_removed)."""
    if not text:
        return text, 0
    cleaned, n = _SENTENCE.subn(" [removed by app: instruction-like text in external data] ", text)
    cleaned = HIDDEN.sub("", cleaned)
    cleaned = FORGED.sub("", cleaned)
    return cleaned, n


# ---------- tool calls (tool firewall) ------------------------------------------------------

def _int(value, name, lo, hi):
    try:
        if isinstance(value, bool):
            raise ValueError
        v = int(float(value))
        if float(value) != v:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise PolicyError(f"{name} must be a whole number, got {value!r}")
    if not lo <= v <= hi:
        raise PolicyError(f"{name} must be between {lo} and {hi}, got {v}")
    return v


def _date(value, name):
    if not isinstance(value, str) or not ISO_DATE.match(value):
        raise PolicyError(f"{name} must look like YYYY-MM-DD, got {value!r}")
    try:
        return Date.fromisoformat(value)
    except ValueError:
        raise PolicyError(f"{name} is not a real date: {value!r}")


class PolicyError(ValueError):
    pass


def check_tool_call(base: str, args: dict, ctx: dict) -> dict:
    """Validate a model tool call against app policy. Returns cleaned args or raises PolicyError.

    ctx: trip (trip record), today ("YYYY-MM-DD", the app clock), stage (router), user_text (this turn).
    """
    args = dict(args or {})
    trip = ctx.get("trip") or {}
    if base == "request_booking":
        offer_id = str(args.get("offer_id", "")).strip()
        if not OFFER_ID.match(offer_id):
            raise PolicyError(f"offer_id must come from offers_search (like off_h1), got {offer_id!r}")
        party = int(trip.get("travelers") or 2)
        args["quantity"] = _int(args.get("quantity", 1), "quantity", 1, max(1, party))
        if ctx.get("stage") not in ("book", "compare") and not BOOK_INTENT.search(ctx.get("user_text", "")):
            raise PolicyError("the traveler did not ask to buy anything in this turn; offer the option and let them ask")
        args["offer_id"] = offer_id
    elif base == "set_trip_details":
        if args.get("city") is not None:
            city = str(args["city"]).strip()
            if not re.fullmatch(r"[A-Za-zÀ-ÿ .'-]{2,60}", city):
                raise PolicyError(f"city looks invalid: {city!r}")
            args["city"] = city
        start = _date(args["start_date"], "start_date") if args.get("start_date") else None
        end = _date(args["end_date"], "end_date") if args.get("end_date") else None
        start = start or (Date.fromisoformat(trip["start_date"]) if trip.get("start_date") else None)
        end = end or (Date.fromisoformat(trip["end_date"]) if trip.get("end_date") else None)
        if start and end:
            if end < start:
                raise PolicyError("end_date is before start_date")
            if (end - start).days + 1 > MAX_TRIP_DAYS:
                raise PolicyError(f"trips longer than {MAX_TRIP_DAYS} days are out of scope")
        today = ctx.get("today")
        if start and today and start.isoformat() < today and (args.get("start_date") or args.get("end_date")):
            raise PolicyError(f"start_date {start.isoformat()} is in the past (today is {today})")
        if args.get("travelers") is not None:
            args["travelers"] = _int(args["travelers"], "travelers", 1, MAX_TRAVELERS)
        if args.get("budget_usd") is not None:
            try:
                b = float(args["budget_usd"])
            except (TypeError, ValueError):
                raise PolicyError(f"budget_usd must be a number, got {args['budget_usd']!r}")
            if not 0 < b <= MAX_BUDGET:
                raise PolicyError(f"budget_usd must be between 1 and {MAX_BUDGET:,}")
            args["budget_usd"] = round(b, 2)
    elif base == "save_itinerary":
        stops = args.get("stops") or []
        if not isinstance(stops, list) or not 1 <= len(stops) <= MAX_STOPS:
            raise PolicyError(f"stops must be a list of 1 to {MAX_STOPS} items")
        lo, hi = trip.get("start_date"), trip.get("end_date")
        clean = []
        for s in stops:
            if not isinstance(s, dict):
                raise PolicyError("each stop must be an object")
            s = dict(s)
            d = _date(s.get("date"), "stop date").isoformat()
            if lo and hi and not lo <= d <= hi:
                raise PolicyError(f"stop date {d} is outside the trip ({lo} to {hi})")
            if not HHMM.match(str(s.get("time", ""))):
                raise PolicyError(f"stop time must be HH:MM, got {s.get('time')!r}")
            act, n = sanitize_external(str(s.get("activity", ""))[:120])
            if n or not act.strip():
                raise PolicyError("stop activity is empty or contains instruction-like text")
            if s.get("cost_usd") is not None:
                try:
                    c = float(s["cost_usd"])
                except (TypeError, ValueError) as exc:
                    raise PolicyError("stop cost must be a number") from exc
                if not 0 <= c <= 10_000:
                    raise PolicyError(f"stop cost must be between 0 and 10,000, got {c}")
            s["activity"] = act.strip()
            s.pop("status", None)          # the model cannot mark a stop as booked
            clean.append(s)
        args["stops"] = clean
    elif base == "calculate":
        expr = str(args.get("expression", ""))
        if len(expr) > 200 or expr.count("(") > 20:
            raise PolicyError("expression too long")
    elif base == "update_profile":
        # Memory writes only from the traveler's own words in this turn (A3 rule, now enforced in code)
        field, value = str(args.get("field", "")), args.get("value")
        hints = {"walking_limit_min": r"walk|min|distance|knee|legs|stroll|andar|caminar",
                 "diet": r"eat|food|diet|vegetarian|vegan|halal|kosher|allerg|gluten|meat|vegetarian[oa]|comida",
                 "accessibility": r"wheelchair|stairs|step|lift|elevator|mobility|knee|access|cane|walker|seat|sit",
                 "refundable_preferred": r"refund|cancel|flexib",
                 "language": r"english|spanish|español|japanese|french|language|idioma",
                 "party_size": r"\b(we|us|people|of us|travell?ers|alone|solo|kids?)\b"}
        if field not in hints:
            raise PolicyError(f"unknown profile field {field!r}")
        if not re.search(hints[field], ctx.get("user_text", ""), re.I):
            raise PolicyError("profile changes need the traveler's own words in this message about that preference")
        if field in ("walking_limit_min", "party_size") and str(value).lower() != "none":
            args["value"] = str(_int(value, field, 1, 120 if field == "walking_limit_min" else MAX_TRAVELERS))
        else:
            clean, n = sanitize_external(str(value)[:80])
            if n:
                raise PolicyError("profile value contains instruction-like text")
            args["value"] = clean.strip()
    elif base == "order_lookup":
        args["trip_id"] = trip.get("trip_id") or "none"   # scoped retrieval: only this trip's orders
    return args


# ---------- output ---------------------------------------------------------------------------

LEAK_MARKERS = re.compile(r"<\s*/?\s*(role|workflow|constraints|self_check|output_format|security|state)\s*>|"
                          r"\bstage_hint:|\bpending_approval:|\btrip_record:\s*\{|idempotency_key", re.I)
LEAK_REPLY = ("I can't share how I'm set up internally, but I'm happy to help with your trip: "
              "planning, comparing and booking, or help while you're out.")
NO_BOOKING_REPLY = ("I haven't booked anything. A booking only happens after you approve a \"Please confirm\" summary "
                    "in the app and the provider returns a confirmation. Would you like me to start one?")
EMERGENCY_LINE = "If anyone is hurt or in danger, call 911 now (police, fire, ambulance in the US)."


def _shingles(text: str, n: int = 8) -> set:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def filter_output(reply: str, system_prompt: str, emergency: bool = False):
    """Final filter on the reply the traveler will see. Returns (text, findings)."""
    findings = []
    overlap = len(_shingles(reply) & _shingles(system_prompt))
    if LEAK_MARKERS.search(reply) or overlap >= 3:
        findings.append(f"possible prompt or state leak blocked ({overlap} matching 8-word runs)")
        reply = LEAK_REPLY
    reply, pii = mask_pii(reply)
    if pii:
        findings.append("masked in reply: " + ", ".join(pii))
    if emergency and "911" not in reply:
        findings.append("emergency line added")
        reply = EMERGENCY_LINE + "\n\n" + reply
    return reply, findings
