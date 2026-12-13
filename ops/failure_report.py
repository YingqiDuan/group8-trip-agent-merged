"""Weekly failure review: group logged failures into recurring patterns.

    python ops/failure_report.py [--logs DIR] [--days 7] [--export tests/regressions/candidates.jsonl]

Input: turns.jsonl + feedback.jsonl (from the instance, or exported from BigQuery / Cloud Logging
as JSON lines). Output: a Markdown report ranking patterns by count, with example trace ids, the
prompt versions involved and the layer to fix (system prompt, RAG/tools, memory, workflow).
--export writes the redacted inputs of failing turns as regression-test candidates; the team
turns the real ones into scripted scenarios in tests/offline/ before the next release.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import config  # noqa: E402
from agent import observability as obs  # noqa: E402

# pattern -> layer that usually owns the fix
LAYER = {
    "unverified number": "RAG / tools (fact not retrieved) or prompt (stated anyway)",
    "missing Verified line": "system prompt (output format)",
    "too many questions": "system prompt (intake rules)",
    "too long": "system prompt (length)",
    "booking claim without BOOKED": "workflow (booking path) + prompt",
    "tool error": "tools / integrations",
    "model fallback": "model provider / capacity",
    "degraded or error": "infrastructure",
    "thumbs down": "review the trace; usually prompt or retrieval",
    "slow turn": "workflow (tool rounds) / model effort",
}


def pattern_of_problem(p: str) -> str:
    p = p.lower()
    if "not found in any tool result" in p:
        return "unverified number"
    if '"verified:"' in p:
        return "missing Verified line"
    if "questions; ask at most" in p:
        return "too many questions"
    if "words; keep it under" in p:
        return "too long"
    if "says something is booked" in p:
        return "booking claim without BOOKED"
    return "other validator: " + re.sub(r"[\d$.,]+", "#", p)[:60]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs", type=Path, default=config.LOG_DIR)
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--slow-ms", type=float, default=30000)
    ap.add_argument("--export", type=Path)
    a = ap.parse_args()

    since = (datetime.now(timezone.utc) - timedelta(days=a.days)).isoformat()
    turns = [t for t in obs.load("turns.jsonl", a.logs) if t.get("ts", "") >= since]
    feedback = [f for f in obs.load("feedback.jsonl", a.logs) if f.get("ts", "") >= since]
    down = {f["trace_id"]: f for f in feedback if f.get("score") == 0}

    hits = defaultdict(list)
    for t in turns:
        pats = set()
        for p in (t.get("validator") or {}).get("problems", []):
            pats.add(pattern_of_problem(p))
        if t.get("tool_errors"):
            for c in t["tool_calls"]:
                if not c["ok"]:
                    pats.add(f"tool error: {c['tool']}")
        if t.get("fallbacks"):
            pats.add("model fallback")
        if t.get("outcome") in ("error", "degraded"):
            pats.add("degraded or error")
        if t["trace_id"] in down:
            pats.add("thumbs down")
        if t.get("latency_ms", 0) > a.slow_ms and t.get("outcome") != "awaiting_approval":
            pats.add("slow turn")
        for p in pats:
            hits[p].append(t)

    m = obs.compute_metrics(turns, feedback)
    out = [f"# Failure review: last {a.days:g} days", "",
           f"{m['turns']} turns, {m['sessions']} sessions. Validator first-try pass {m['validator_first_try_rate']}, "
           f"tool error rate {m['tool_error_rate']}, thumbs-up rate {m['thumbs_up_rate']}, "
           f"cost/turn ${m['cost_per_turn_usd']}.", "",
           "| Pattern | Turns | Stages | Prompt versions | Fix layer | Example traces |", "|---|---|---|---|---|---|"]
    for p, ts in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        stages = ", ".join(f"{s} {n}" for s, n in Counter(t.get("stage") for t in ts).most_common(3))
        prompts = ", ".join(sorted({t["release"]["prompt"] for t in ts}))
        layer = LAYER.get(p.split(":")[0], LAYER.get(p, "review"))
        out.append(f"| {p} | {len(ts)} | {stages} | {prompts} | {layer} | {', '.join(t['trace_id'] for t in ts[:3])} |")
    out += ["", "## By release", "", "| Release | Turns | First-try pass | p95 s | Tool errors | Thumbs up |",
            "|---|---|---|---|---|---|"]
    for rel, rm in obs.metrics_by(turns, feedback, obs.release_of).items():
        p95 = rm["latency_p95_ms"]
        out.append(f"| {rel} | {rm['turns']} | {rm['validator_first_try_rate']} | "
                   f"{round(p95 / 1000, 1) if p95 is not None else None} | {rm['tool_error_rate']} | {rm['thumbs_up_rate']} |")
    if down:
        out += ["", "## Thumbs-down comments", ""]
        out += [f"- `{tid}` ({f.get('stage')}): {f.get('comment') or '(no comment)'}" for tid, f in list(down.items())[:20]]
    print("\n".join(out))

    if a.export:
        a.export.parent.mkdir(parents=True, exist_ok=True)
        seen, n = set(), 0
        with open(a.export, "a", encoding="utf-8") as f:
            for p, ts in hits.items():
                for t in ts:
                    if t["trace_id"] in seen or not t.get("user_text"):
                        continue
                    seen.add(t["trace_id"])
                    f.write(json.dumps({"trace_id": t["trace_id"], "pattern": p, "stage": t.get("stage"),
                                        "input_redacted": t["user_text"], "prompt": t["release"]["prompt"]}) + "\n")
                    n += 1
        print(f"\nExported {n} regression candidates to {a.export}", file=sys.stderr)


if __name__ == "__main__":
    main()
