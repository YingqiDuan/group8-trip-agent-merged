# Operating the trip agent · A5 and A6

The performance measurements and historical verification table below came from the A6 build. They do not establish performance for the merged code. Run the real transport and load tests again before deployment.

What is built and tested is marked **[built]**. What is designed but not yet built is marked **[next]**.

## 1. Deployment

| Piece | Where it runs | Notes |
|---|---|---|
| Container | Google Cloud Run, `us-east1`, 1 vCPU / 1 GiB, concurrency 20, 1 to 5 instances | `Dockerfile`, `deploy/deploy_cloud_run.sh` **[built]** |
| Entry point | HTTPS URL from Cloud Run → Streamlit (`app.py`) over a WebSocket | Session affinity keeps a browser on one instance **[built]** |
| Ops page | Same URL, `/Ops_metrics`, behind `ADMIN_PASSWORD` | `pages/1_Ops_metrics.py` **[built]** |
| Orchestration | LangGraph state graph in the app process | router → context → ReAct loop ⇄ tools → approval gate → re-check → purchase → validator |
| Tools | Two FastMCP servers (`travel`, `booking`), started once per instance as HTTP services on 127.0.0.1 (not exposed); each request carries the session id in a header, so a tool only touches that session's folder (`agent/mcp_pool.py`, `servers/session_scope.py`) | **[built]**; `MCP_TRANSPORT=stdio` brings back one server pair per turn. Separate Cloud Run services **[next]** |
| Models | Claude Sonnet 5.5 (agent), Haiku 5.5 (router, and fallback for the agent) | Anthropic API, key in Secret Manager **[built]** |
| State | Per-session folder under `/tmp` (trip record, profile, provider sandbox, audit.jsonl); LangGraph in-memory checkpointer | **[built]**. Postgres checkpointer + Firestore trip records **[next]** |
| Logs | JSON lines to stdout → Cloud Logging; copy in `logs/turns.jsonl`, `logs/feedback.jsonl` | Log sink to BigQuery **[next]** |
| Secrets | `ANTHROPIC_API_KEY`, `ADMIN_PASSWORD` from Secret Manager | Nothing secret in the image or repo |
| Health | Cloud Run startup probe on Streamlit's `/_stcore/health` (set in the deploy script; Cloud Run ignores the Dockerfile `HEALTHCHECK`, which is for local Docker), so a new revision gets traffic only after it answers; the script then smoke-tests the public URL | **[built]** |

Core use cases on the deployed URL: plan a trip (UC1), buy after approval with re-check and idempotent purchase (UC3), help on site (UC5). Without an API key the same deployment runs in demo mode.

```bash
# local
docker build -t trip-agent --build-arg GIT_SHA=$(git rev-parse --short HEAD) .
docker run -p 8080:8080 --env-file .env trip-agent        # open http://localhost:8080
# cloud
PROJECT_ID=<your-project> ./deploy/deploy_cloud_run.sh
```

## 2. Scaling, load and failures

**What limits throughput.** A message turn is 1 router call (Haiku) plus 2 to 5 agent calls (Sonnet) and their tool calls, so turns are I/O-bound: an instance mostly waits on the model. The ceilings are (1) the Anthropic organisation rate limits (requests and tokens per minute), (2) CPU for the app's own work per turn, and (3) instance-local state.

**Measured (`ops/load_test.py`, one CPU, details in `docs/LOAD_TEST.md`).** Starting the two MCP servers on every turn cost 2.2 CPU-seconds, so one vCPU served about 0.45 turns per second and 20 concurrent users waited 45 s per turn before any model time. Keeping one server pair alive per instance cut that to 0.12 CPU-seconds per turn: about 7.7 turns per second per vCPU, and a p95 of 3.3 s at 20 users, with no errors, double bookings or session mixing. CPU is no longer the limit at concurrency 20; the Anthropic rate limits are.

| Concern | Now **[built]** | Next **[next]** |
|---|---|---|
| More users | Cloud Run adds instances (max 5); 20 concurrent sessions per instance; per-session state folders so users never share a trip | Postgres checkpointer + Firestore trip store → stateless instances, no session affinity, higher max instances |
| More requests | Per-session cap (40 turns), 4,000-char input cap, optional access code on the public URL | Per-user daily quotas in the database; Cloud Armor rate limiting |
| Latency | Long-lived MCP servers (2.2 → 0.12 CPU-s per turn); prompt caching on tools + system prompt; Haiku for routing; max 8 ReAct rounds; `AGENT_EFFORT` setting | Stream tokens to the UI; parallel tool calls in one round |
| Larger data | Places index is a file in the image | Places index in Postgres with full-text search; weekly refresh job |
| Model errors, 429s | SDK retries with backoff (2 retries, 60 s timeout) → fallback model (Haiku, separate rate-limit bucket) → fixed reply that accounts for saved orders and attempted updates | Circuit breaker that skips the primary for a few minutes after repeated failures |
| Tool errors | 20 s timeout per tool; the model gets the error and must label the fact "not verified"; a dead MCP server is restarted on the next turn | Retry idempotent reads once; cached last-known value with its timestamp |
| Purchase timeout | Look up the order by idempotency key before any retry, so no double booking | Same, against real provider APIs |
| Router down | Falls back to stage "plan"; the agent still answers | |
| Bad release | Startup probe keeps a revision that does not start from getting traffic; Cloud Run keeps old revisions; roll back with one `update-traffic` command | Canary: 10% traffic to the new revision, compare metrics, then 100% |

## 3. MLOps: versions, changes, dependencies

* **Version control.** Git for code, prompts (`agent/prompts.py`), tool schemas and test scenarios. Every turn log carries the release: app version (git SHA), `PROMPT_VERSION`, a hash of the prompt text, and the model ids.
* **Release gate (CI, `.github/workflows/ci.yml`).** On every push: 11 core checks, 12 validation checks, 8 scripted scenarios, 8 production checks, 8 integration checks and 10 demo scenarios with local test doubles. Then, with the real libraries from the lock file: demo mode end to end over both MCP transports, 4 HTTP-server tests (session isolation, bad session ids refused, dead server restarted) and a load gate (10 concurrent users, no errors, p95 under 5 s). On main, deploy. A pull request that edits the prompt without bumping `PROMPT_VERSION` fails.
* **Prompt and model changes.** Change one thing at a time; re-run the S1–S10 prompt tests from Assignment 2 and the scripted scenarios; deploy as a new revision; compare its metrics with the previous prompt version on the Ops page before moving all traffic. Model ids are environment variables, so a model upgrade is a config change that goes through the same gate.
* **Dependencies.** `requirements.txt` lists the direct dependencies with minimum versions; `requirements.lock.txt` pins all 103 packages to exact versions (generated on Python 3.11, the image's version, with `pip freeze`). The image and the CI end-to-end job install the lock file, so tests and production run the same versions. Refresh it monthly through a pull request so CI runs against the update. The MCP adapter is in beta, which is one more reason to pin it.
* **Integrations.** Each external source (map data, venue pages, offers, weather) sits behind an MCP tool with a fixed schema; provider changes are fixed in `servers/*_core.py` without touching prompts.

## 4. Metrics and health signals

Computed by `agent/observability.compute_metrics` from the turn logs; thresholds in `HEALTH_RULES`. The thresholds are starting targets, to be reset after the first week of real traffic.

| Metric | How it is measured | Warn | Page |
|---|---|---|---|
| Quality | Validator first-try pass rate (every number in the reply matched a tool result, ≤ 1 question, Verified line, no unbacked booking claim) | < 85% | < 70% |
| Task success | Approval → confirmed booking (approvals that ended in a booking, of those that reached a result; a price-rise card that comes back is not counted as a failure) | < 95% | < 85% |
| Final quality | Validator final pass rate (after at most one send-back) | < 95% | < 90% |
| Latency | Turn p50 / p95; model and tool p95 | p95 > 30 s | p95 > 60 s |
| Cost | Tokens and USD per turn from `usage_metadata` × list prices; cache-hit rate | > $0.05 | > $0.10 |
| Reliability | Tool error rate; turns with model fallback; errored or degraded turns | 5% / 5% / 2% | 15% / 20% / 5% |
| User satisfaction | Thumbs-up rate per reply (with optional comment) | < 80% | < 60% |

**Signs of degradation:** first-try pass rate falling after a prompt or model change; one tool's error rate rising (provider change); p95 latency or ReAct steps per turn creeping up; cost per turn rising (cache misses, longer histories); thumbs-down clustering on one stage.

## 5. Observability

* **Logging [built].** One JSON record per turn: trace id, session hash, release, redacted user text (cards, emails and phone numbers removed; `LOG_USER_TEXT=off` logs lengths only), router stage, outcome (replied, awaiting approval, booked, redirected, degraded, error), validator result, tokens, cost, latency, error type. Feedback records join on trace id. User text is kept only in redacted, truncated form (300 characters). Retention 30 days, as set in Assignment 3.
* **Tracing [built].** Each graph node run is a timed span; each model call records model, role, latency, tokens and fallback flag; each tool call records server, tool, latency and status. The in-app panel "How the agent got here" shows the decision path (router decision, each ReAct step, tool results, approval path, output check), and every reply shows its trace id so a user report can be matched to its log record. **[next]** Export the same spans to Cloud Trace / LangSmith via OpenTelemetry.
* **Monitoring [built + next].** The Ops page shows nine health signals (ok, warn, page), metrics by stage and per tool, trends over time (per hour or day), a comparison by release (app version, prompt version, model) and a list of turns needing review. Log-based metrics in Cloud Logging (degraded turns, validator send-backs, thumbs-down) created by the deploy script; Cloud Monitoring alert policies on those metrics plus Cloud Run's request latency, 5xx and instance count **[next]**.

## 6. Feedback loop

1. **Collect.** Every turn is logged; travelers rate replies with thumbs up/down and an optional comment.
2. **Find patterns (weekly).** `python ops/failure_report.py --days 7` groups failures (unverified numbers, missing Verified line, too many questions, booking claims, tool errors by tool, fallbacks, slow turns, thumbs-down) with counts, stages, prompt versions, the layer that usually owns the fix and example trace ids.
3. **Turn failures into tests.** `--export tests/regressions/candidates.jsonl` saves the redacted inputs of failing turns as candidates; the team reviews them and writes the real failures as scripted scenarios in `tests/offline/`, so a fix stays fixed.
4. **Fix the right layer.** System prompt (format, questions, tone), RAG / tools (missing or stale facts, a new filter), memory (wrong default, profile field), workflow (extra graph step, timeout, routing rule).
5. **Ship and compare.** Bump the version, pass the gate, deploy as a new revision, compare its metrics with the previous version (Ops page, "By release"; failure report, "By release"), keep or roll back.

**One pass through the loop (2026-12-13).** *Signal:* the turn spans showed every turn paying for MCP server start-up, and each start printed two banner boxes into the logs. *Pattern:* latency grew with every concurrent user (load test: p95 45 s at 20 users). *Layer:* workflow / infrastructure, not the prompt. *Fix:* long-lived MCP servers with the session id in a header, banner and update check off. *Check:* the same load test (p95 3.3 s at 20 users, 0.12 CPU-s per turn), new tests for session isolation, and a load gate in CI so it stays fixed.

## 7. Original A6 verification history before the merge (2026-12-13)

| Check | Result |
|---|---|
| Offline tests: 11 unit, 8 scripted graph scenarios, 8 production | Pass |
| Demo mode end to end with the real LangGraph and MCP servers, Python 3.11 and the lock file, both MCP transports | Pass |
| HTTP-server tests (isolation, bad session id, restart) | 4 pass |
| Load test, 1 to 20 concurrent users on one CPU | No errors; results in `docs/LOAD_TEST.md` |
| Streamlit app and Ops page | Ran locally in demo mode |
| `docker build` and the Cloud Run deploy | Not run in this environment (no Docker daemon or GCP project). Run `deploy/deploy_cloud_run.sh` with the team's project; the build runs the same tests. |
