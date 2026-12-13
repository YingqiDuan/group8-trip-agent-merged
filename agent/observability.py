"""Logging, tracing and metrics for the trip agent (Assignment 6).

One record per graph run ("turn"): a new traveler message, or the answer to an approval card.
Each record holds the trace id, release (app + prompt version), router stage, every node span
with its duration, every model call (model, tokens, cost, latency, fallback), every tool call
(server, tool, latency, ok), the validator result, the outcome and any error.

Records go to two places:
  * stdout as one JSON line (severity, message, trace id), which Cloud Run ships to Cloud
    Logging; a log sink can route them to BigQuery for long-term metrics;
  * LOG_DIR/turns.jsonl on the instance, which the Ops metrics page and the failure report read.
Feedback (thumbs up/down + comment) goes to LOG_DIR/feedback.jsonl and stdout, keyed by trace id.

User text is redacted (card numbers, emails, phone numbers) and truncated before it is logged,
or left out entirely with LOG_USER_TEXT=off.
"""
import contextvars
import hashlib
import json
import logging
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone

from . import config
from .guard import mask_pii

log = logging.getLogger("trip_agent")
if not log.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

# USD per million tokens: (input, output, cache read, cache write 5 min).
# Source: Anthropic list prices effective 2026-11-09 (platform.claude.com/docs/en/about-claude/pricing).
# Haiku 5.5 uses the <=100K-token prompt tier. Override with PRICES_JSON if prices change.
PRICES = {
    # Standard text, https://ai.google.dev/gemini-api/docs/pricing (2026-12-13).
    "gemini-3.1-flash-lite": (0.25, 1.50, 0.025, 0.0),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
if os.environ.get("PRICES_JSON"):
    PRICES.update({k: tuple(v) for k, v in json.loads(os.environ["PRICES_JSON"]).items()})

_CURRENT = contextvars.ContextVar("trip_agent_turn", default=None)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---------- redaction ----------------------------------------------------------------

_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


def redact(text: str, limit: int = 300) -> str | None:
    if config.LOG_USER_TEXT == "off" or text is None:
        return None
    text = _CARD.sub(lambda m: "[card]" if _luhn_ok(re.sub(r"\D", "", m.group())) else m.group(), str(text))
    text, _ = mask_pii(text)
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return text if len(text) <= limit else text[:limit] + "…"


def session_hash(session_id: str | None) -> str | None:
    return hashlib.sha256(session_id.encode()).hexdigest()[:12] if session_id else None


# ---------- cost ---------------------------------------------------------------------

def usage_of(msg) -> dict:
    u = msg if isinstance(msg, dict) else getattr(msg, "usage_metadata", None) or {}
    details = u.get("input_token_details") or {}
    return {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
            "cache_read": int(details.get("cache_read") or 0), "cache_write": int(details.get("cache_creation") or 0)}


def cost_usd(model: str, usage: dict) -> float:
    p = PRICES.get(model)
    if not p:
        return 0.0
    # LangChain's input_tokens includes cached tokens; bill them at the cache rates instead.
    fresh = max(0, usage["input"] - usage["cache_read"] - usage["cache_write"])
    return round((fresh * p[0] + usage["output"] * p[1] + usage["cache_read"] * p[2]
                  + usage["cache_write"] * p[3]) / 1e6, 6)


# ---------- one turn -----------------------------------------------------------------

class Turn:
    def __init__(self, kind: str, thread_id: str, user_text: str | None = None):
        from .prompts import PROMPT_VERSION, prompt_hash   # late import: prompts imports nothing from here
        self.started = time.perf_counter()
        self.rec = {
            "type": "turn", "ts": now_iso(), "trace_id": uuid.uuid4().hex[:16], "kind": kind,
            "session": session_hash(config.current_session() or thread_id),
            "release": {"app": config.APP_VERSION, "prompt": PROMPT_VERSION, "prompt_hash": prompt_hash(),
                        "agent_model": config.AGENT_MODEL, "router_model": config.ROUTER_MODEL,
                        "demo_mode": config.DEMO_MODE},
            "user_text": redact(user_text) if user_text else None,
            "user_chars": len(user_text or ""),
            "spans": [], "model_calls": [], "tool_calls": [], "events": [],
        }

    # spans ---------------------------------------------------------------------------
    def span(self, node: str, ms: float, status: str = "ok", **extra):
        self.rec["spans"].append({"node": node, "ms": round(ms, 1), "status": status, **extra})

    def model_call(self, model: str, role: str, ms: float, ok: bool, msg=None, error: str | None = None,
                   fallback: bool = False):
        usage = usage_of(msg) if msg is not None else {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.rec["model_calls"].append({"model": model, "role": role, "ms": round(ms, 1), "ok": ok,
                                        "fallback": fallback, "tokens": usage,
                                        "cost_usd": cost_usd(model, usage) if ok else 0.0,
                                        **({"error": redact(error)} if error else {})})

    def tool_call(self, server: str, tool: str, ms: float, ok: bool, error: str | None = None):
        self.rec["tool_calls"].append({"server": server, "tool": tool, "ms": round(ms, 1), "ok": ok,
                                       **({"error": redact(error, 200)} if error else {})})

    def event(self, name: str, **info):
        self.rec["events"].append({"name": name, **info})

    # finish --------------------------------------------------------------------------
    def finish(self, result: dict | None = None, error: BaseException | None = None) -> dict:
        r = self.rec
        r["latency_ms"] = round((time.perf_counter() - self.started) * 1000, 1)
        r["tokens"] = {k: sum(c["tokens"][k] for c in r["model_calls"]) for k in ("input", "output", "cache_read", "cache_write")}
        r["cost_usd"] = round(sum(c["cost_usd"] for c in r["model_calls"]), 6)
        r["fallbacks"] = sum(1 for c in r["model_calls"] if c["fallback"])
        r["tool_errors"] = sum(1 for t in r["tool_calls"] if not t["ok"])
        if result:
            route = result.get("route") or {}
            check = result.get("check") or {}
            trace = [t for t in (result.get("trace") or []) if t.get("turn") == result.get("turn")]
            sent_back = [t for t in trace if t.get("node") == "validate" and not t.get("ok")]
            r["stage"] = route.get("stage")
            r["react_steps"] = result.get("steps")
            r["validator"] = {"ok": check.get("ok"), "first_try": bool(check.get("ok")) and not sent_back,
                              "send_backs": len(sent_back), "facts_checked": check.get("facts_checked"),
                              "problems": [redact(str(p), 160) or "validation failed" for p in sent_back[0].get("problems", [])] if sent_back
                              else [redact(str(p), 160) or "validation failed" for p in check.get("problems", []) or []]}
            booked = any(t.get("node") == "trip_record" for t in trace)
            if result.get("__interrupt__"):
                r["outcome"] = "awaiting_approval"
            elif booked:
                r["outcome"] = "booked"
            elif route.get("stage") == "other":
                r["outcome"] = "redirected"
            else:
                r["outcome"] = "replied"
            if any(t.get("node") == "approval_gate" for t in trace):
                r["approval"] = next(t.get("decision") for t in trace if t.get("node") == "approval_gate")
        if error is not None:
            r["outcome"] = "degraded" if type(error).__name__ == "ModelUnavailable" else "error"
            r["error"] = {"type": type(error).__name__, "message": redact(str(error))}
        severity = "ERROR" if error is not None else ("WARNING" if r["fallbacks"] or r["tool_errors"] else "INFO")
        emit({"severity": severity, "message": f"turn {r.get('outcome')} {r['latency_ms']:.0f}ms", **r})
        return r


def emit(record: dict, filename: str = "turns.jsonl") -> None:
    line = json.dumps(record, default=str)
    log.info(line)                                    # stdout -> Cloud Logging (structured JSON)
    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.LOG_DIR / filename, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass                                          # logging must never break a turn


def start_turn(kind: str, thread_id: str, user_text: str | None = None) -> Turn:
    t = Turn(kind, thread_id, user_text)
    _CURRENT.set(t)
    return t


def current() -> Turn | None:
    return _CURRENT.get()


def traced(node: str, fn):
    """Wrap a graph node so each run records a span (duration, status)."""
    async def wrapper(state):
        t0 = time.perf_counter()
        try:
            out = await fn(state)
        except BaseException as exc:
            turn = current()
            if turn:
                status = "interrupted" if "Interrupt" in type(exc).__name__ else "error"
                turn.span(node, (time.perf_counter() - t0) * 1000, status,
                          **({} if status == "interrupted" else {"error": type(exc).__name__}))
            raise
        turn = current()
        if turn:
            turn.span(node, (time.perf_counter() - t0) * 1000)
        return out
    wrapper.__name__ = getattr(fn, "__name__", node)
    return wrapper


def record_feedback(trace_id: str, score: int, comment: str = "", stage: str | None = None) -> None:
    emit({"severity": "INFO", "message": f"feedback {'up' if score else 'down'}", "type": "feedback",
          "ts": now_iso(), "trace_id": trace_id, "score": int(score), "stage": stage,
          "comment": redact(comment, 500) if comment else None,
          "session": session_hash(config.current_session())}, "feedback.jsonl")


# ---------- metrics ------------------------------------------------------------------

def load(filename: str, path=None) -> list[dict]:
    p = (path or config.LOG_DIR) / filename
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _pct(values, q):
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(q / 100 * (len(values) - 1))))
    return values[k]


def _rate(num, den):
    return round(num / den, 3) if den else None


def compute_metrics(turns: list[dict], feedback: list[dict]) -> dict:
    """Health metrics over a window of turn records (see docs/OPERATIONS.md for the definitions)."""
    msg_turns = [t for t in turns if t.get("kind") == "message"]
    lat = [t["latency_ms"] for t in turns if "latency_ms" in t and t.get("outcome") not in ("awaiting_approval",)]
    checked = [t for t in turns if (t.get("validator") or {}).get("ok") is not None]
    tools = [c for t in turns for c in t.get("tool_calls", [])]
    models = [c for t in turns for c in t.get("model_calls", [])]
    approvals = [t for t in turns if t.get("approval")]
    approved = [t for t in approvals if "approved" in str(t.get("approval")) and "not" not in str(t.get("approval"))]
    # Task success: of the approvals that reached a result, how many ended in a confirmed booking.
    # An approval that brings the card back (price rose at re-check) is still waiting, not a failure.
    settled = [t for t in approved if t.get("outcome") != "awaiting_approval"]
    booked = [t for t in settled if t.get("outcome") == "booked"]
    ups = [f for f in feedback if f.get("score") == 1]
    by_stage = {}
    for t in turns:
        s = t.get("stage") or "n/a"
        b = by_stage.setdefault(s, {"turns": 0, "checked": 0, "first_try_ok": 0, "lat": []})
        b["turns"] += 1
        v = t.get("validator") or {}
        if v.get("ok") is not None:          # turns that paused for approval have no reply to check yet
            b["checked"] += 1
            b["first_try_ok"] += 1 if v.get("first_try") else 0
        if t.get("outcome") != "awaiting_approval":
            b["lat"].append(t.get("latency_ms", 0))
    tool_err = {}
    for c in tools:
        e = tool_err.setdefault(c["tool"], [0, 0])
        e[0] += 1
        e[1] += 0 if c["ok"] else 1
    return {
        "turns": len(turns), "sessions": len({t.get("session") for t in turns}),
        "latency_p50_ms": _pct(lat, 50), "latency_p95_ms": _pct(lat, 95),
        "model_latency_p95_ms": _pct([c["ms"] for c in models if c["ok"]], 95),
        "tool_latency_p95_ms": _pct([c["ms"] for c in tools], 95),
        "validator_first_try_rate": _rate(sum(1 for t in checked if t["validator"]["first_try"]), len(checked)),
        "validator_final_pass_rate": _rate(sum(1 for t in checked if t["validator"]["ok"]), len(checked)),
        "tool_error_rate": _rate(sum(1 for c in tools if not c["ok"]), len(tools)),
        "model_error_rate": _rate(sum(1 for c in models if not c["ok"]), len(models)),
        "fallback_rate": _rate(sum(1 for t in turns if t.get("fallbacks")), len(turns)),
        "error_rate": _rate(sum(1 for t in turns if t.get("outcome") in ("error", "degraded")), len(turns)),
        "cost_per_turn_usd": round(statistics.mean([t.get("cost_usd", 0) for t in msg_turns]), 5) if msg_turns else None,
        "cost_total_usd": round(sum(t.get("cost_usd", 0) for t in turns), 4),
        "tokens_per_turn": round(statistics.mean([t["tokens"]["input"] + t["tokens"]["output"] for t in msg_turns if "tokens" in t]), 0) if msg_turns else None,
        "cache_hit_rate": _rate(sum(t["tokens"]["cache_read"] for t in turns if "tokens" in t),
                                sum(t["tokens"]["input"] for t in turns if "tokens" in t)),
        "approval_to_booking_rate": _rate(len(booked), len(settled)),
        "feedback_count": len(feedback), "thumbs_up_rate": _rate(len(ups), len(feedback)),
        "by_stage": {s: {"turns": b["turns"], "first_try_rate": _rate(b["first_try_ok"], b["checked"]),
                         "latency_p95_ms": _pct(b["lat"], 95)} for s, b in by_stage.items()},
        "tool_errors": {k: {"calls": v[0], "errors": v[1]} for k, v in tool_err.items()},
    }


def release_of(t: dict) -> str:
    """Release label for a turn: app version, prompt version, agent model (demo mode marked)."""
    r = t.get("release") or {}
    model = "demo stand-in" if r.get("demo_mode") else r.get("agent_model", "?")
    return f"{r.get('app', '?')}, prompt {r.get('prompt', '?')}, {model}"


def day_of(t: dict) -> str:
    return (t.get("ts") or "")[:10]


def hour_of(t: dict) -> str:
    return (t.get("ts") or "")[:13].replace("T", " ") + ":00"


def metrics_by(turns: list[dict], feedback: list[dict], key) -> dict:
    """compute_metrics per group (per day, hour or release), so metrics can be tracked over time and
    a new prompt or model can be compared with the one before it. Feedback joins on trace id."""
    groups: dict = {}
    for t in turns:
        groups.setdefault(key(t), []).append(t)
    fb_by_trace: dict = {}
    for f in feedback:
        fb_by_trace.setdefault(f.get("trace_id"), []).append(f)
    return {g: compute_metrics(ts, [f for t in ts for f in fb_by_trace.get(t.get("trace_id"), [])])
            for g, ts in sorted(groups.items())}


# name, metric key, warn threshold, page threshold, direction ("max": higher is worse)
HEALTH_RULES = [
    ("Turn latency p95", "latency_p95_ms", 30000, 60000, "max"),
    ("Validator first-try pass rate", "validator_first_try_rate", 0.85, 0.70, "min"),
    ("Tool error rate", "tool_error_rate", 0.05, 0.15, "max"),
    ("Turns with model fallback", "fallback_rate", 0.05, 0.20, "max"),
    ("Errored or degraded turns", "error_rate", 0.02, 0.05, "max"),
    ("Cost per message turn (USD)", "cost_per_turn_usd", 0.05, 0.10, "max"),
    ("Thumbs-up rate", "thumbs_up_rate", 0.80, 0.60, "min"),
    ("Task success: approval → booking", "approval_to_booking_rate", 0.95, 0.85, "min"),
    ("Validator final pass rate", "validator_final_pass_rate", 0.95, 0.90, "min"),
]


def health(metrics: dict) -> list[dict]:
    rows = []
    for name, key, warn, page, direction in HEALTH_RULES:
        v = metrics.get(key)
        if v is None:
            status = "no data"
        elif direction == "max":
            status = "page" if v >= page else "warn" if v >= warn else "ok"
        else:
            status = "page" if v <= page else "warn" if v <= warn else "ok"
        rows.append({"signal": name, "key": key, "value": v, "warn_at": warn, "page_at": page, "status": status})
    return rows
