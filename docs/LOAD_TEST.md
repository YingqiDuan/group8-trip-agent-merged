# Load test: how many turns one vCPU can serve (Assignment 6)

**Question.** Cloud Run runs the app at concurrency 20 on 1 vCPU. Can one instance serve 20 travelers at once?

**Method.** `ops/load_test.py` in demo mode, pinned to one CPU with `taskset -c 0` (like `--cpu 1`). Each simulated
user is a thread with its own session, the way Streamlit serves browser sessions. One round per user is three turns:
the on-site message (use case 5), "book the cheapest hotel" (use case 3), then Confirm on the approval card. Every
round must end with exactly one new booking in that user's own trip record, so lost turns, double bookings and
sessions leaking into each other count as errors.

Demo mode has almost no model time, so these numbers are the app's own work per turn: LangGraph, MCP server
start-up and tool calls, and the output check. That is the CPU-bound part. A real turn also waits for Claude,
which uses little CPU.

Run on 2026-12-13, Python 3.11, versions from `requirements.lock.txt`, one CPU.

## Before: new MCP servers for every turn (Assignment 4 design, `MCP_TRANSPORT=stdio`)

| Users | Turns | Errors | Turns/s | p50 s | p95 s | CPU s per turn |
|---|---|---|---|---|---|---|
| 1 | 3 | 0 | 0.47 | 2.07 | 2.37 | 2.12 |
| 5 | 15 | 0 | 0.39 | 13.02 | 13.16 | 2.56 |
| 10 | 30 | 0 | 0.43 | 22.90 | 24.59 | 2.34 |
| 20 | 60 | 0 | 0.46 | 43.30 | 44.90 | 2.17 |

Starting one MCP server is about 0.9 CPU-seconds of Python imports, and every turn started two. Throughput is
flat at about 0.45 turns per second, so latency grows with every extra user: at 20 users each turn waits 45 s
before any model time.

## After: one long-lived server pair per instance (`MCP_TRANSPORT=http`, the default now)

| Users | Turns | Errors | Turns/s | p50 s | p95 s | CPU s per turn |
|---|---|---|---|---|---|---|
| 1 | 3 | 0 | 1.47 | 0.13 | 1.77* | 0.15 |
| 5 | 15 | 0 | 7.02 | 0.64 | 0.87 | 0.12 |
| 10 | 30 | 0 | 7.44 | 1.25 | 1.66 | 0.12 |
| 20 | 60 | 0 | 7.72 | 2.48 | 3.34 | 0.12 |

\* the first turn of the process starts the two servers once.

**Result.** About 18 times less CPU per turn (2.2 to 0.12 s) and about 17 times more turns per vCPU
(0.45 to 7.7 per second). At the deployed concurrency of 20, the app adds a p95 of 3.3 s instead of 45 s.
No errors, no double bookings and no session mixing at any level, in either mode.

**What this means for scaling.** With the fix, CPU is no longer the limit at 20 sessions per instance. The next
limits are the Anthropic rate limits (requests and tokens per minute; the fallback model has its own) and memory
for the in-memory LangGraph checkpoints. Cloud Run adds instances (max 5 today) when sessions grow.

**Release gate.** CI runs `python ops/load_test.py --users 10 --rounds 1 --max-p95 5` on every push to main,
so a change that brings back per-turn start-up cost (or any error under load) fails the build.

Reproduce:

```bash
taskset -c 0 python ops/load_test.py --users 1 5 10 20 --rounds 1                      # long-lived servers
MCP_TRANSPORT=stdio taskset -c 0 python ops/load_test.py --users 1 5 10 20 --rounds 1  # per-turn servers
```
