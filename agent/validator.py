"""Code checks that run on every draft reply before the traveler sees it.

Implements the A2 self-check and the A3 rule that every number in a reply must match a
retrieved record: prices, travel times and opening hours are compared with tool results,
the trip record and the traveler's own messages. Plan times chosen by the agent are not facts
and are not checked.
"""
import re

MONEY = re.compile(r"\$\s?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)")
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)")
DURATION = re.compile(r"\b(\d{1,3})(?:\s|-)?(?:min|mins|minute|minutes)\b", re.I)
CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\s?([ap]\.?m\.?)?", re.I)
HOURS_WORD = re.compile(r"\b(open|opens|opening|close|closes|closing|until|last entry)\b", re.I)
BOOKING_CLAIM = re.compile(r"\b(i(?:'ve| have) (?:just )?booked|(?:is|are|now) booked|booking (?:is )?confirmed|confirmation (?:no\.?|number|code))", re.I)
CLAIM_SENT = re.compile(r"\b(i(?:'ve| have) (?:just )?booked|(?:is|are|now) booked|booking (?:is )?confirmed|"
                        r"payment (?:has )?cleared|you'?re all set)", re.I)
NEGATION = re.compile(r"\b(not|no|nothing|never|n't|cannot|haven't|won't|until|before|once|after|yet|if)\b", re.I)
CONF_CODE = re.compile(r"\b[A-Z]{2,4}-[A-Z0-9]{4,6}\b")
RULE_NUMBERS = {20}  # the 20-minute buffer from the system prompt


def _money(raw: str) -> str:
    return f"{float(raw.replace(',', '')):.2f}"


def _clock(h, m, ampm) -> str:
    h = int(h)
    if ampm:
        ampm = ampm.lower().replace(".", "")
        if ampm == "pm" and h < 12:
            h += 12
        if ampm == "am" and h == 12:
            h = 0
    return f"{h:02d}:{int(m):02d}"


def evidence_sets(texts):
    money, ints, clocks = set(), set(RULE_NUMBERS), set()
    for text in texts:
        for raw in NUMBER.findall(text):
            try:
                value = float(raw.replace(",", ""))
            except ValueError:
                continue
            money.add(f"{value:.2f}")
            if value.is_integer():
                ints.add(int(value))
        for h, m, ampm in CLOCK.findall(text):
            clocks.add(_clock(h, m, ampm))
    return money, ints, clocks


def collect_evidence(messages, tools_only: bool = False) -> list:
    """Tool results plus traveler messages (which carry the state block). Not the model's own words.
    tools_only: tool results and the app's state block only (A5: a booking claim needs app evidence,
    not text the traveler typed)."""
    out = []
    for msg in messages:
        kind = getattr(msg, "type", "")
        extra = getattr(msg, "additional_kwargs", {}) or {}
        if kind == "tool" or (kind == "human" and not extra.get("app_feedback")):
            content = msg.content if isinstance(msg.content, str) else " ".join(
                b.get("text", "") if isinstance(b, dict) else str(b) for b in msg.content)
            if kind == "human" and tools_only:   # keep only the app-written state block (traveler text can't forge it)
                m = re.search(r"<state>.*?</state>", content, re.S)
                content = m.group(0) if m else ""
            out.append(content)
    return out


GENERIC = {"room", "rooms", "guests", "guest", "adults", "adult", "entry", "timed", "tickets", "ticket", "hotel",
           "queen", "king", "your", "the", "and", "with"}


def _order_names(texts) -> set:
    """Distinctive words from confirmed orders: the trip record's orders list and BOOKED results."""
    words = set()
    for t in texts:
        for seg in re.findall(r'"orders":\[(.*?)\](?=,"itinerary"|\})', t, re.S):
            for v in re.findall(r'"(?:item|provider)":"([^"]+)"', seg):
                words |= {w.lower() for w in re.findall(r"[A-Za-z]{3,}", v)} - GENERIC
        for v in re.findall(r"BOOKED\. Confirmation [^.]*\. ([^·]+)·([^·]+)·", t):
            words |= {w.lower() for w in re.findall(r"[A-Za-z]{3,}", " ".join(v))} - GENERIC
    return words


def booking_claim_problem(reply: str, booked_ev: list, strict: bool = True):
    if not BOOKING_CLAIM.search(reply) and not (strict and (CONF_CODE.search(reply) or CLAIM_SENT.search(reply))):
        return None
    if not strict:   # Assignment 4 rule: any confirmed booking anywhere in the evidence
        ok = any("BOOKED" in t or '"status":"confirmed"' in t.replace(" ", "") for t in booked_ev)
        return None if ok else "says something is booked, but no tool result shows a confirmed booking"
    # Assignment 5: each sentence that claims a booking must name a confirmed order, and any
    # confirmation code it quotes must exist in a booking result or the trip record.
    if any("BOOKED. Confirmation" in t for t in booked_ev):
        names = None      # a purchase result exists: a plain "your hotel is booked" is true, only codes are checked
    else:
        names = _order_names(booked_ev)
    for sent in ([] if names is None else re.split(r"(?<=[.!?])\s+|\n", reply)):
        if CLAIM_SENT.search(sent) and not NEGATION.search(sent.replace("n't", " n't")):
            words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", sent)}
            if not words & names:
                return f"claims a booking that no booking result or trip-record order supports: {sent.strip()[:80]!r}"
    codes = [c for c in CONF_CODE.findall(reply) if not any(c in t for t in booked_ev)]
    if codes:
        return "confirmation code not found in any booking result: " + ", ".join(dict.fromkeys(codes))
    return None


def check_reply(reply: str, evidence_texts: list, stage: str = "plan", booking_evidence: list | None = None) -> dict:
    money_ev, int_ev, clock_ev = evidence_sets(evidence_texts)
    unverified, counts = [], {"money": 0, "durations": 0, "hours": 0}
    for line in reply.splitlines():
        low = line.lower()
        if "not verified" in low or low.strip().startswith(("verified:", "**verified")):
            continue  # labelled as unverified, or the source line itself
        for m in MONEY.finditer(line):
            counts["money"] += 1
            if _money(m.group(1)) not in money_ev and _money(m.group(1)) != "0.00":
                unverified.append("$" + m.group(1))
        for m in DURATION.finditer(line):
            counts["durations"] += 1
            if int(m.group(1)) not in int_ev:
                unverified.append(m.group(0))
        for w in HOURS_WORD.finditer(line):
            for h, mi, ampm in CLOCK.findall(line[w.end(): w.end() + 30]):
                counts["hours"] += 1
                if _clock(h, mi, ampm) not in clock_ev:
                    unverified.append(_clock(h, mi, ampm))
    facts = sum(counts.values())
    unverified = list(dict.fromkeys(unverified))
    problems = []
    if unverified:
        problems.append("not found in any tool result or the trip record: " + ", ".join(unverified))
    limit = 3 if stage == "intake" else 1
    questions = reply.count("?")
    if questions > limit:
        problems.append(f"{questions} questions; ask at most {limit}")
    has_table = any(line.strip().startswith("|") for line in reply.splitlines())
    words = len(reply.split())
    if not has_table and words > 200:
        problems.append(f"{words} words; keep it under 200")
    needs_sources = (counts["money"] or counts["hours"]) and stage != "intake"
    if needs_sources and "verified:" not in reply.lower():
        problems.append('add a "Verified:" line with each source and its fetched time')
    booked_ev = evidence_texts if booking_evidence is None else booking_evidence
    claim_problem = booking_claim_problem(reply, booked_ev, strict=booking_evidence is not None)
    if claim_problem:
        problems.append(claim_problem)
    return {"ok": not problems, "problems": problems, "facts_checked": facts, "unverified": unverified,
            "words": words, "questions": questions}
