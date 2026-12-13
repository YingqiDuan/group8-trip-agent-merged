# Group 8 trip agent

The default **Trip planner** builds editable itineraries from nearby places. The navigation bar at the top also opens
the original **Boston demo**, which uses a separate trip record, simulated bookings and a chat workflow.

## Trip planner

Choose a destination, dates, group size, interests and **2–8 stops per day**. The default is 3.
**Build itinerary** groups nearby places by day. Days can have fewer stops if there are too few unique
places. Days with 5–8 stops allow an hour per visit and 30 minutes between visits.
**Plan with AI** is on by default when available. Clear it to use local ranking. If planning fails,
the app shows a local itinerary with a notice. Use **Edit stops & expenses** to change the order
and record group spending. The budget tracks your entries. Check actual hours and travel times before leaving.
**Export calendar** writes a timezone-aware calendar file. Google Maps displays each day’s route. **Numbered pins** provides an alternative view. The route link opens directions in a new tab.

The desktop launcher sets TRIP_AGENT_LOCAL=1 and binds to loopback. **Save trip** stores plans in
`demo_state/plans/` for the local user, separate from the temporary Boston sessions. All local browser
tabs on that server share these saved trips. Other launches keep plans scoped to each browser session.
Keep local mode off on shared deployments. Save changes before opening another trip.

- The 112 destinations in `data/destinations.json` are a snapshot of the Trip Agent cities endpoint
  (`GET /api/v1/cities`, 2026-12-13). Only public destination metadata is included.
- [Wikipedia](https://en.wikipedia.org/) supplies geotagged places around each destination center.
  [Wikidata](https://www.wikidata.org/) supplies website links and closure data where available.
  The suggestions can miss venues and include outdated entries. Check the venue before visiting.
- [Open-Meteo](https://open-meteo.com/) supplies the destination forecast. Place results are cached
  for a day and weather for one hour. The planner never substitutes Boston samples for missing data.
- Configure the planning service in a local `.env` file using `.env.example` and restart the server.
  **Plan with AI** and **Adjust itinerary** send trip preferences, the schedule and candidate places
  to the service on submission. The API key stays on the server. Adjustments must use the original
  dates and available places and can be undone. No purchase is made.
- The Boston chat uses the selected model for routing and tool calls. Its data and transactions are simulated.
  Without a model key, the main planner still works and the Boston chat uses a rule-based stand-in.
  Set DEMO_MODE=1 to disable model calls even when a key is configured.

## Bookings and help on site

Open **Bookings** for hotels or **Book a visit** on a stop for tickets and tours.
**Search live offers** runs a read-only request to the relevant provider. Hotel search sends
destination coordinates, dates, group size, rooms and any child ages to [trivago](https://mcp.trivago.com/docs).
The planner shows the lowest returned USD rate per property for the stay, with a minimum of one night.
Activity search sends the city, stop name, date and a temporary session ID to
[Viator](https://docs.viator.com/partner-api/mcp/). Group estimates multiply the advertised per-person
starting price by the ticket count. Related activities can cover other venues. Verify admission,
times, group coverage, fees and availability on the provider site. Results expire after 10 minutes.

**Compare with AI** shares pricing estimates, ratings, review counts, terms, match indicators,
distances or durations and the remaining budget with the configured AI service. The recommendation
uses only the returned options. When any titles match the venue, it compares those tickets separately
from related activities. **Review AI pick** opens the selected offer. If comparison fails you can still
choose an offer manually.

**Review offer** opens **Buy after approval**. Approving opens a provider link in a new tab.
The planner cannot pay, verify checkout, modify or cancel a reservation. Return to the same planner
tab after checkout, enter the actual group total in USD, check the confirmation box and select
**Record booking**. Only then does the budget include the cost. Avoid entering it again as an expense.
Link a ticket to a matching stop to lock its time, or record it as a separate activity on that date.
Calendar exports include recorded stays, activities and linked visits. **Remove record** only updates
the local plan. Use **Save trip** or **Save changes** to retain records across reloads. Pending
reviews, child ages and checkout links stay out of saved plans and planner metrics.

For offline development only, set `TRIP_AGENT_PRACTICE=1` to use explicitly labeled simulated offers.
A provider error in live mode never activates simulated pricing.

In **Help on site**, select a day and current stop. Find unused alternatives within an estimated
walk, filter for indoor categories, skip a stop, or preview a delay. The planner uses the selected
stop as the origin and estimates walks from distance. It cannot verify closures, access or hours.
A delay stops at the next booked visit and needs a 15-minute buffer before it. Check the actual
route in Google Maps. **Undo last change** reverses itinerary edits. Removing a booking record requires
separate confirmation.

## Planner metrics

Open **Ops metrics**, choose **Trip planner** or **Boston demo**, and select a time window.
**Refresh** reloads the logs. The planner view uses only `planner.jsonl` in the configured log
directory. The optional `ADMIN_PASSWORD` protects both views.

Each build or adjustment that passes form checks produces one request. **AI call error rate**
counts calls that failed before validation. **Valid AI schedules** counts only responses that
reached validation. A rejected schedule can still use tokens. Estimated costs use configured
rates and reported token counts, excluding unpriced calls. **Local fallback** means a local
itinerary was delivered after AI planning failed. Intentionally local builds stay separate.

The latest generated itinerary can receive one thumbs rating per request. Lookups count cache
misses. Edits, saves, undo, calendar exports, reopening a trip and on-site changes are separate
activity counts. Hotel and activity lookups, AI comparisons, reviews, provider link clicks and
traveler-reported bookings are tracked separately. Comparisons count toward AI usage while schedule
quality measures cover planning only. Simulated booking metrics are separate.
Planner logs include durations, timestamps, counts, a hashed session identifier and error
categories. They exclude trip contents, preferences, coordinates and raw error messages.
Run `python tests/test_planner_ui.py` with app dependencies installed for the isolated UI tests.

## Boston demo

LangGraph runs the workflow, two local MCP servers provide the tools, and the selected model writes the replies.

## What changed in the merged app

- Saving a day replaces planned stops on that date, keeps other days and confirmed bookings, and reports repeated activities across dates.
- The agent can save a stated preference with `update_profile`. The sidebar also supports manual changes. Resetting a demo scenario reloads the preset profile.
- The app screens traveler messages and tool arguments, checks booking claims and confirmation codes, and records approval events in each session's own `audit.jsonl`. Session cleanup also removes the local audit log.
- Order lookup uses both the session and the current trip. Approval accepts the original English and Spanish confirmations. A failed order recheck stops the purchase. If a model fails after a confirmed order was saved, the app directs the traveler to the trip record.
- The app still supports the A6 HTTP and stdio transports, prompt caching, model fallback, feedback, metrics, Docker and Cloud Run. The UI and the graph share `MAX_INPUT_CHARS`, which defaults to 4,000.
- For local testing with an already configured Claude CLI, set `MODEL_BACKEND=cli`. To force an offline model, set `DEMO_MODE=1`. The optional `ANTHROPIC_WORKSPACE_ID` setting applies to API mode.

Run `python tests/offline/run_all.py` from the project root with Python 3.10 or later to check the merged behavior without installing packages. It runs the core, validation, production, integration and scenario suites in separate processes. Its demo pass uses local test doubles for LangGraph, LangChain and MCP. For the real libraries, install dependencies and run the separate transport tests below.

## Architecture

```
Streamlit chat UI ──► LangGraph state graph ──► Claude Sonnet 5.5 (agent) + Haiku 5.5 (router)
                            │
                            └─ MCPAdapter ─► MCP server "travel":  places_search, route, weather, venue_status
                                         └─► MCP server "booking": offers_search, offer_get*, purchase*, order_lookup
                                             (* only graph nodes call these; the model never gets them)
```

The two MCP servers start once per app instance, as local HTTP services on 127.0.0.1; each request carries the
session id in a header. `MCP_TRANSPORT=stdio` starts a fresh server pair for every turn instead (the A4 design).

## Run it

Needs Python 3.10+ with timezone data. API keys are optional.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

**Demo mode (no key).** Without a configured model, the Boston chat uses demo mode. A rule-based
stand-in (`agent/demo_model.py`) plays both Claude models. Everything else is the real code: the
LangGraph graph, both MCP servers and their tools, the approval interrupt, re-check, idempotent
purchase and the output check. The stand-in chooses tool calls with fixed rules and writes every
reply from tool results, so the validator checks it like a Claude reply. It handles the demo
scenarios below; it matches keywords and does not understand free text like a model does.
The page caption and sidebar say which mode is running.

**Model configuration.** `cp .env.example .env`, put your key in `.env`, restart. `DEMO_MODE=1`
forces demo mode even with a key.

Tests that need no key or network:

* `python tests/test_core.py`: 11 unit tests for the MCP server logic, validator, stores and context.
* `python tests/offline/run_scenarios.py`: the real graph code with test doubles and a scripted model; 8 flows (book, price rise, timeout, cancel, typed reply during approval, on site, intake then plan, off-scope). It tests orchestration logic, not model quality.
* `python tests/run_demo_mode.py`: demo mode end to end with the real LangGraph and both MCP servers (long-lived HTTP servers; `MCP_TRANSPORT=stdio` for per-turn servers); use cases 1-5, price rise, timeout, cancel, typed reply during approval and off-scope. Every reply must pass the output check without a send-back.
* `python tests/test_mcp_http.py`: the long-lived servers keep sessions apart, refuse bad session ids and restart when one dies.
* `python ops/load_test.py --users 1 5 10 20`: concurrent sessions in demo mode; turns per second, p50 / p95 and CPU per turn (`docs/LOAD_TEST.md`). `--max-p95 5` makes it a release gate.

## Deploy

```bash
docker build -t trip-agent --build-arg GIT_SHA=$(git rev-parse --short HEAD) .   # build runs the offline tests
docker run -p 8080:8080 --env-file .env trip-agent                                  # http://localhost:8080
PROJECT_ID=<gcp-project> ./deploy/deploy_cloud_run.sh                               # Google Cloud Run
```

Production features: long-lived MCP servers (18x less CPU per turn, see `docs/LOAD_TEST.md`), per-session state, model retries + fallback model + safe degraded reply,
tool timeouts, input and per-session turn caps, optional access code, JSON turn logs with spans,
tokens and cost, thumbs up/down feedback, an Ops metrics page (`ADMIN_PASSWORD`) with trends and a
comparison by release, and a weekly failure report (`python ops/failure_report.py`). Details: `docs/OPERATIONS.md`.
`python tests/offline/test_production.py` tests these without a key or network.

## Demo script (the three use cases in the UI)

Select **Boston demo** in the sidebar, pick a scenario, then send the suggested message.

| Scenario | Message | What to look for |
|---|---|---|
| Use case 1: plan a trip | "Plan a 4-day trip to Boston for the two of us…" | Router sends it to **intake**: at most 3 questions, profile defaults stated. Reply with dates and budget, e.g. "Nov 19 to 22, budget $2,000". The agent saves the trip details and builds a day table with costs and a Verified line. |
| Use case 3: buy after approval | "Just book the cheapest hotel for our dates." | "The cheapest" is not approval: a **Please confirm** card appears. Confirm, then the offer is re-checked and bought; the trip record in the sidebar updates. |
| Use case 5: help on site | "The aquarium is closed?? What now?" | Clock is Sat 13:05 with location shared at the Aquarium. The agent checks the venue page (closed, although the map index says open), the rain forecast, indoor places within the 10-minute walking limit, and the latest departure that keeps the 15:35 MFA tickets. |

Tests from the sidebar ("Provider behaviour"), each with use case 3:

* **Price rises at re-check**: after you confirm, the re-check finds a higher total and the card comes back with the change. Nothing is bought until you confirm again.
* **Purchase times out**: the first purchase call times out after the provider created the order. The graph calls order_lookup, finds it and does not retry, so there is no double booking.

Every reply has a "How the agent got here" panel: router decision, each ReAct step, each tool call and result, the approval path and the output check.

## What is real and what is demo data

* Real: the LangGraph workflow, MCP servers and protocol, Claude calls (full mode), approval interrupt, re-check, idempotent purchase, output checks, trip record and profile files.
* Stand-in: in demo mode the replies come from `agent/demo_model.py`, not from Claude.
* Demo data: the Boston places index, venue pages, forecast and provider offers in `data/`. Landmark names are real, but hours and prices are sample values; hotels, restaurants and providers are fictional. Nothing is purchased. `WEATHER_LIVE=1` switches the forecast to the Open-Meteo API.

## Files

| Path | What it does |
|---|---|
| `app.py` | Streamlit entry point: session setup, access code and the top navigation bar |
| `views/boston_demo.py` | Boston demo page: scenarios, demo controls, trip record, approval card, agent trace |
| `agent/ui_theme.py`, `assets/` | Shared styling, page components and logo |
| `agent/graph.py` | The LangGraph graph: router, context, ReAct loop, approval gate, re-check, purchase, validator |
| `agent/prompts.py` | A5 system prompt v5.2, router, app notes and A6 release hash |
| `agent/context.py` | Builds the per-turn state block (time, location, budget, profile, trip record) |
| `agent/guard.py` | Message checks, data masking and tool argument validation |
| `agent/audit.py` | Per-session audit log with hash verification |
| `agent/cli_model.py` | Optional local CLI adapter |
| `agent/validator.py` | Checks each reply: numbers vs tool results, questions, length, Verified line, booking claims |
| `agent/demo_model.py` | Demo mode: rule-based stand-in for the router and agent models when there is no API key |
| `agent/app_tools.py` | In-process tools including calculate, request_booking, save_itinerary, set_trip_details and update_profile |
| `agent/store.py` | Trip record, profile and demo session (JSON files in `demo_state/`) |
| `agent/runner.py` | Connects to the MCP servers, builds the graph and runs or resumes it |
| `agent/mcp_pool.py` | Starts the two MCP servers once per instance (127.0.0.1), restarts a dead one |
| `servers/*_server.py` | FastMCP servers (stdio, or `--http PORT`); logic in `servers/*_core.py` |
| `servers/session_scope.py` | Runs each tool call against the session's own state folder (x-trip-session header) |
| `tests/offline/` | Test doubles for LangGraph, LangChain and the MCP adapter, plus the scripted runs |
| `agent/observability.py` | Turn logs, spans, model/tool calls, cost, redaction, feedback, metrics, health rules |
| `agent/resilience.py` | Model wrapper: timing, fallback model, `ModelUnavailable` for the degraded reply |
| `pages/1_Ops_metrics.py` | Ops page: health signals, latency, quality, cost, feedback, turns to review |
| `ops/failure_report.py` | Weekly failure patterns, comparison by release, regression-test candidates |
| `ops/load_test.py` | Concurrent sessions in demo mode: throughput, latency, CPU per turn; optional release gate |
| `Dockerfile`, `deploy/`, `.github/workflows/ci.yml` | Container, Cloud Run deploy, CI release gate |
| `docs/OPERATIONS.md` | Deployment, scaling, MLOps, metrics, observability, feedback loop, verification status |
| `docs/LOAD_TEST.md` | Load test method and results, before and after the long-lived MCP servers |
| `docs/graph.mmd` | Graph diagram (Mermaid); `python -m agent.export_graph` regenerates it from the code |

## If something fails

* `ImportError: langchain.mcp` → `pip install -U "langchain[mcp]"` (the MCP adapter needs langchain 1.4 or later and is in beta).
* `400` mentioning temperature → do not set temperature; Claude 5.5 models reject it.
* Slow replies → set `AGENT_EFFORT=medium` in `.env`.

## Original A6 changes and measurements (2026-12-13)

* **Long-lived MCP servers.** The app starts the two MCP servers once per instance (HTTP on 127.0.0.1) instead of on
  every turn; the session id travels in a header and each tool call runs against that session's folder. Measured:
  2.2 to 0.12 CPU-seconds per turn, p95 at 20 users 45 s to 3.3 s (`docs/LOAD_TEST.md`). `MCP_TRANSPORT=stdio` keeps
  the old mode.
* **Quiet server start-up.** FastMCP's banner and PyPI update check are off (they printed two boxes into the logs per turn).
* **Load test and release gate.** `ops/load_test.py`, also run in CI with `--max-p95 5`.
* **Metrics over time and by release.** Ops page trends per hour or day and a by-release comparison; the failure
  report has a by-release table. Fixed the per-stage first-try rate, which counted turns paused for approval.
* **Tests.** `tests/test_mcp_http.py` (isolation, bad session id, restart); production tests 7 to 8; offline tests no
  longer write logs into the repo; the image build also runs the HTTP-server tests.
