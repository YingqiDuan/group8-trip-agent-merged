"""Planner operations use the shared log directory, clock and pricing, separate from chat turns."""
import time
import uuid
from collections import Counter
from contextlib import contextmanager

from . import config, observability as obs

LOG = "planner.jsonl"


def _emit(kind, **fields):
    obs.emit({"type": "planner_" + kind, "ts": obs.now_iso(), "app": config.APP_VERSION,
              "session": obs.session_hash(config.current_session()), **fields}, LOG)


def _elapsed(start):
    return round((time.perf_counter() - start) * 1000, 1)


@contextmanager
def lookup(name):
    """Count completed service calls, excluding cached reads."""
    start = time.perf_counter()
    ok = False
    try:
        yield
        ok = True
    finally:
        _emit("lookup", name=name, ok=ok, latency_ms=_elapsed(start))


def activity(name):
    _emit("activity", name=name)


def comparison_usage(usage):
    tokens = obs.usage_of(usage)
    cost = obs.cost_usd(config.AGENT_MODEL, tokens) if config.AGENT_MODEL in obs.PRICES else None
    _emit("comparison", tokens=tokens, cost_usd=cost)


def feedback(trace_id, score):
    _emit("feedback", trace_id=trace_id, score=int(score))


class PlanRequest:
    """One per submitted build or adjustment. Never serialize inputs, trips or exception text."""

    def __init__(self, action, ai):
        self.trace_id = uuid.uuid4().hex[:16]
        self.action = action
        self.ai = ai
        self.outcome = "Success"
        self.reason = None
        self.ai_ms = None
        self.responded = False
        self.usage = None
        self.days = self.stops = None

    def __enter__(self):
        self.start = time.perf_counter()
        return self

    @contextmanager
    def model_call(self):
        start = time.perf_counter()
        try:
            yield
            self.responded = True
        finally:
            self.ai_ms = _elapsed(start)

    def result(self, trip):
        self.days = len(trip["days"])
        self.stops = len(trip["itinerary"])

    def fail(self, reason, *, fallback=False):
        self.outcome = "Local fallback" if fallback else "Failed"
        self.reason = reason

    def ai_failure(self, exc, *, fallback=False):
        # Only fixed categories from our adapters and validation code may reach the dashboard.
        reason = getattr(exc, "metric_reason", None)
        if not reason:
            reason = "Timeout" if isinstance(exc, TimeoutError) else "AI request failed"
        self.fail(reason, fallback=fallback)

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.fail("Unexpected error")
        tokens = obs.usage_of(self.usage) if self.usage else None
        cost = None
        if tokens and (tokens["input"] or tokens["output"]) and config.AGENT_MODEL in obs.PRICES:
            cost = obs.cost_usd(config.AGENT_MODEL, tokens)
        _emit("request", trace_id=self.trace_id, action=self.action, ai=self.ai,
              outcome=self.outcome, reason=self.reason, days=self.days, stops=self.stops,
              latency_ms=_elapsed(self.start), ai_ms=self.ai_ms, tokens=tokens, cost_usd=cost,
              valid=(self.reason is None) if self.responded else None)


def summarize(records):
    """Only actual AI calls count toward service health. Only returned schedules are validated."""
    requests = [r for r in records if r["type"] == "planner_request"]
    calls = [r for r in requests if r["ai_ms"] is not None]
    checked = [r for r in calls if r["valid"] is not None]
    builds = [r for r in requests if r["action"] == "Build" and r["ai"]
              and r["outcome"] in ("Success", "Local fallback")]
    traces = {r["trace_id"] for r in requests}
    scores = {r["trace_id"]: r["score"] for r in records
              if r["type"] == "planner_feedback" and r["trace_id"] in traces}
    usage_rows = calls + [r for r in records if r["type"] == "planner_comparison"]
    costs = [r["cost_usd"] for r in usage_rows if r["cost_usd"] is not None]
    latency = [r["latency_ms"] for r in requests]
    tools = {}
    for r in records:
        if r["type"] == "planner_lookup":
            tools.setdefault(r["name"], []).append(r)
    comparisons = tools.get("Offer comparison", [])
    return {
        "comparisons": len(comparisons),
        "requests": len(requests), "sessions": len({r["session"] for r in requests}),
        "ai_calls": len(calls), "checked": len(checked), "ai_builds": len(builds),
        "ai_error_rate": obs._rate(len(calls) - len(checked), len(calls)),
        "valid_rate": obs._rate(sum(r["valid"] for r in checked), len(checked)),
        "ai_p95_ms": obs._pct([r["ai_ms"] for r in calls], 95),
        "fallback_rate": obs._rate(sum(r["outcome"] == "Local fallback" for r in builds), len(builds)),
        "outcomes": Counter(r["outcome"] for r in requests),
        "reasons": Counter(r["reason"] for r in requests if r["reason"]),
        "actions": Counter(r["name"] for r in records if r["type"] == "planner_activity"),
        "p50_ms": obs._pct(latency, 50), "p95_ms": obs._pct(latency, 95),
        "cost_usd": sum(costs) if costs else None, "priced": len(costs),
        "input": sum((r["tokens"] or {}).get("input", 0) for r in usage_rows),
        "output": sum((r["tokens"] or {}).get("output", 0) for r in usage_rows),
        "ratings": len(scores), "up_rate": obs._rate(sum(scores.values()), len(scores)),
        "tools": {name: {"calls": len(rows), "errors": sum(not r["ok"] for r in rows),
                         "p95_ms": obs._pct([r["latency_ms"] for r in rows], 95)}
                  for name, rows in tools.items()},
    }
