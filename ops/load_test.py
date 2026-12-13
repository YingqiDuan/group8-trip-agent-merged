"""Load test in demo mode: concurrent sessions through the real graph and both MCP servers.

    taskset -c 0 python ops/load_test.py --users 1 5 10 20 --rounds 2        # pin to 1 CPU, like Cloud Run --cpu 1

Each simulated user is a thread with its own session (own state folder and LangGraph thread), the
same way Streamlit serves browser sessions on one Cloud Run instance. Each round, a user sends the
on-site message (use case 5), then books the cheapest hotel and confirms the approval card (use
case 3), which is three turns.

Demo mode needs no API key and costs nothing, and its model time is close to zero. So the numbers
are the app's own work per turn: graph, MCP server start-up, tool calls and output checks. That is
the CPU-bound part of a turn. A real turn adds the Claude calls, which mostly wait on the network.

Prints, per concurrency level: turns, errors, throughput, latency p50 / p95 and CPU seconds per
turn. Every round must end with exactly one new booking in that user's own trip record, so lost
turns, double bookings or sessions leaking into each other count as errors. MCP_TRANSPORT=stdio
measures the per-turn server start of Assignment 4 for comparison. --log-dir keeps the turn logs (point it at the app's log dir to fill the Ops page);
--json saves the results.
"""
import argparse
import json
import os
import resource
import sys
import tempfile
import threading
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--users", type=int, nargs="+", default=[1, 5, 10, 20], help="concurrency levels to run")
ap.add_argument("--rounds", type=int, default=2, help="rounds per user (3 turns each)")
ap.add_argument("--log-dir", type=Path, help="where turn logs go (default: a temp folder)")
ap.add_argument("--timeout-every", type=int, default=0,
                help="make every Nth booking time out at the provider (tests the order-lookup path)")
ap.add_argument("--json", type=Path, help="save the results as JSON")
ap.add_argument("--max-p95", type=float, help="release gate: exit 1 if any level's p95 (seconds) is above this "
                                               "or any turn failed")
args = ap.parse_args()

# Settings must be in place before the agent package is imported.
os.environ["DEMO_MODE"] = "1"
os.environ.setdefault("TRIP_AGENT_STATE_DIR", tempfile.mkdtemp(prefix="load-state-"))
os.environ["TRIP_AGENT_LOG_DIR"] = str(args.log_dir or tempfile.mkdtemp(prefix="load-logs-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logging  # noqa: E402
import warnings  # noqa: E402

warnings.filterwarnings("ignore")
from agent import config, runner, store  # noqa: E402

logging.getLogger("trip_agent").setLevel(logging.WARNING)   # keep the JSON lines in the log file only

AQ = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}
CHECKPOINTER = runner.new_checkpointer()   # shared, as in the app (st.cache_resource)


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[max(0, min(len(values) - 1, round(q / 100 * (len(values) - 1))))]


def cpu_seconds():
    me, kids = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return me.ru_utime + me.ru_stime + kids.ru_utime + kids.ru_stime


def user(level: int, idx: int, out: list, lock: threading.Lock, counter: list):
    config.use_session(f"load-{level}-{idx}")
    for rnd in range(args.rounds):
        with lock:
            counter[0] += 1
            n = counter[0]
        scenario = "timeout" if args.timeout_every and n % args.timeout_every == 0 else "normal"
        store.reset_demo("boston", {"now": "2026-11-21T13:05", "share_location": True, "location": AQ,
                                    "provider_scenario": scenario})
        thread = f"load-{level}-{idx}-{rnd}"
        steps = [("message", "The aquarium is closed?? What now?"),
                 ("message", "Just book the cheapest hotel for our dates."),
                 ("resume", {"action": "confirm"})]
        for kind, payload in steps:
            t0 = time.perf_counter()
            ok = True
            try:
                if kind == "message":
                    r = runner.send_message(payload, thread, CHECKPOINTER)
                else:
                    r = runner.resume(payload, thread, CHECKPOINTER)
                ok = not r.get("degraded") and bool((r.get("check") or {}).get("ok", True))
            except Exception:
                ok = False
            with lock:
                out.append({"ms": (time.perf_counter() - t0) * 1000, "ok": ok, "kind": kind})
        # Each round must end with exactly one new booking in this user's own trip record:
        # catches lost turns, double bookings and sessions leaking into each other.
        if len(store.trip().get("orders", [])) != 2:
            with lock:
                out.append({"ms": 0.0, "ok": False, "kind": "isolation"})


def run_level(level: int) -> dict:
    out, lock, counter = [], threading.Lock(), [0]
    cpu0, t0 = cpu_seconds(), time.perf_counter()
    threads = [threading.Thread(target=user, args=(level, i, out, lock, counter)) for i in range(level)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall, cpu = time.perf_counter() - t0, cpu_seconds() - cpu0
    turns = [o for o in out if o["kind"] != "isolation"]
    ms = [o["ms"] for o in turns]
    return {"users": level, "mcp": config.MCP_TRANSPORT, "turns": len(turns), "errors": sum(1 for o in out if not o["ok"]),
            "wall_s": round(wall, 1), "turns_per_s": round(len(turns) / wall, 2),
            "p50_s": round(pct(ms, 50) / 1000, 2), "p95_s": round(pct(ms, 95) / 1000, 2),
            "cpu_s_per_turn": round(cpu / max(1, len(turns)), 2)}


def main():
    print(f"Demo-mode load test, MCP servers over {config.MCP_TRANSPORT}, {args.rounds} rounds x 3 turns per user, CPUs available: "
          f"{len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count()}", flush=True)
    results = []
    for level in args.users:
        res = run_level(level)
        results.append(res)
        print(json.dumps(res), flush=True)
    print("\n| Users | Turns | Errors | Turns/s | p50 s | p95 s | CPU s per turn |\n|---|---|---|---|---|---|---|")
    for r in results:
        print(f"| {r['users']} | {r['turns']} | {r['errors']} | {r['turns_per_s']} | {r['p50_s']} | {r['p95_s']} | "
              f"{r['cpu_s_per_turn']} |")
    print(f"\nTurn logs: {config.LOG_DIR}")
    if args.json:
        args.json.write_text(json.dumps(results, indent=2))
    failed = [r for r in results if r["errors"] or (args.max_p95 is not None and r["p95_s"] > args.max_p95)]
    if args.max_p95 is not None or any(r["errors"] for r in results):
        if failed:
            print(f"LOAD GATE FAILED: {failed}", file=sys.stderr)
            sys.exit(1)
        print(f"Load gate passed: no errors, p95 within {args.max_p95} s" if args.max_p95 is not None else "")


if __name__ == "__main__":
    main()
