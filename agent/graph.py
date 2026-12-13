"""LangGraph orchestration for the Group 8 trip agent.

    START -> router -> load_context -> { redirect | intake | agent }
    agent <-> tools                      (ReAct loop over MCP + app tools)
    agent -> prepare_approval -> approval_gate (interrupt) -> recheck -> purchase -> agent
    agent / intake -> validate -> { agent (send back once) | END }

The model can only *request* a purchase (request_booking). The side-effecting MCP tool
(booking purchase) is never bound to the model; only the purchase node calls it, after
the traveler approves and the offer has been re-checked.
"""
import asyncio
import json
import re
import time
import uuid
from datetime import date

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import audit, config, guard, store
from . import observability as obs
from .resilience import ResilientModel
from .app_tools import APP_TOOLS
from .context import known_fields, on_trip, state_block, trip_missing
from .prompts import (BUDGET_NOTE, CHECK_NOTE, EMERGENCY_NOTE, EMERGENCY_TEXT, INJECTION_NOTE, INTAKE_NOTE,
                      REDIRECT_TEXT, ROUTER_PROMPT, SYSTEM_PROMPT)
from .state import TripState
from .text import analysis_of, message_text, parse_json_object, short, strip_analysis
from .validator import check_reply, collect_evidence


def sanitize_tool_message(msg):
    """A5: strip instruction-like text from external tool results before the model reads them."""
    removed = 0
    if isinstance(msg.content, str):
        msg.content, removed = guard.sanitize_external(msg.content)
    elif isinstance(msg.content, list):
        blocks = []
        for b in msg.content:
            if isinstance(b, dict) and b.get("type") == "text":
                text, n = guard.sanitize_external(b.get("text", ""))
                removed += n
                b = {**b, "text": text}
            blocks.append(b)
        msg.content = blocks
    art = getattr(msg, "artifact", None)
    if removed and art is not None:   # keep the structured copy in step with what the model saw
        msg.artifact = None
    return msg, removed


def trip_id() -> str:
    return store.trip().get("trip_id") or "none"


STAGES = {"intake", "plan", "compare", "book", "monitor", "onsite", "other"}
GRAPH_ONLY = {"offer_get", "purchase"}      # never given to the model
CONFIRM_WORDS = {"confirm", "confirmed", "i confirm", "yes confirm",
                 # Spanish (tester finding U5: a typed "sí" on the card was treated as a new message)
                 "confirmar", "confirmo", "sí", "si", "sí confirmo", "si confirmo", "sí, confirmo", "si, confirmo"}


def _decision_text(text: str) -> str:
    return text.lower().strip(" .!¡")


PREFIX = re.compile(r"^(travel|booking)_+")


# ---------- prompt caching -----------------------------------------------------------

def system_message():
    """System prompt with a cache breakpoint: tool definitions + system prompt are identical on every
    call, so later calls in a turn (and later turns within 5 minutes) read them from the prompt cache
    at a tenth of the input price. The per-turn state rides in the traveler message instead."""
    if config.DEMO_MODE or config.MODEL_BACKEND in ("cli", "gemini"):
        return SystemMessage(content=SYSTEM_PROMPT)
    return SystemMessage(content=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}])


# ---------- tool helpers -------------------------------------------------------------

def base_name(name: str) -> str:
    return PREFIX.sub("", name or "")


def server_of(name: str) -> str:
    m = PREFIX.match(name or "")
    return m.group(1) if m else "app"


def find_tool(tools, base: str):
    for t in tools:
        if base_name(t.name) == base:
            return t
    raise KeyError(f"MCP tool '{base}' not found. Loaded: {[t.name for t in tools]}")


def tool_text(msg) -> str:
    if isinstance(msg, str):
        return msg
    return message_text(msg)


def tool_data(msg):
    """Structured MCP content (artifact) if present, else JSON parsed from the text."""
    art = getattr(msg, "artifact", None)
    sc = art.get("structured_content") if isinstance(art, dict) else getattr(art, "structured_content", None)
    if isinstance(sc, dict):
        if set(sc) == {"result"} and isinstance(sc["result"], (dict, list)):
            return sc["result"]
        return sc
    return parse_json_object(tool_text(msg))


async def call_tool(tool, args: dict):
    """Call a tool from a graph node (not via the model). Returns (ok, data, text)."""
    call = {"name": tool.name, "args": args, "id": "app_" + uuid.uuid4().hex[:10], "type": "tool_call"}
    t0 = time.perf_counter()

    def done(ok, error=None):
        turn = obs.current()
        if turn:
            turn.tool_call(server_of(tool.name), base_name(tool.name), (time.perf_counter() - t0) * 1000, ok, error)

    try:
        msg = await asyncio.wait_for(tool.ainvoke(call), timeout=config.TOOL_TIMEOUT_S)
    except asyncio.TimeoutError:  # "TIMEOUT" in the text sends purchase() to order_lookup before any retry
        done(False, "TIMEOUT")
        return False, None, f"TIMEOUT: no answer from {base_name(tool.name)} within {config.TOOL_TIMEOUT_S:.0f}s"
    except Exception as exc:  # transport or session failure
        done(False, type(exc).__name__)
        return False, None, f"{type(exc).__name__}: {exc}"
    if not isinstance(msg, ToolMessage):
        text = msg if isinstance(msg, str) else json.dumps(msg, default=str)
        done(True)
        return True, parse_json_object(text), text
    ok = getattr(msg, "status", "success") != "error"
    done(ok, None if ok else short(tool_text(msg), 120))
    return ok, tool_data(msg), tool_text(msg)


def as_tool_call(call: dict) -> dict:
    return {"name": call["name"], "args": call.get("args", {}), "id": call["id"], "type": "tool_call"}


def model_window(messages, turns: int = config.HISTORY_TURNS):
    """Keep the last N traveler turns. Cuts only at a turn start, so tool_use/tool_result pairs stay intact."""
    starts = [i for i, m in enumerate(messages)
              if getattr(m, "type", "") == "human" and (getattr(m, "additional_kwargs", {}) or {}).get("turn_start")]
    if len(starts) > turns:
        return messages[starts[-turns]:]
    return messages


def offer_when(o: dict) -> str:
    if o.get("check_in"):
        nights = o.get("nights")
        if not nights:  # orders carry dates but not the night count
            try:
                nights = (date.fromisoformat(o["check_out"]) - date.fromisoformat(o["check_in"])).days
            except (KeyError, TypeError, ValueError):
                nights = "?"
        return f"{o['check_in']} to {o['check_out']} ({nights} nights)"
    return f"{o.get('date')} {o.get('time') or ''}".strip()


def make_pending(offer: dict, qty: int, tool_call_id: str, fetched_at=None, note=None) -> dict:
    t = store.trip()
    _, _, remaining = store.budget_summary(t)
    total = round(float(offer["total_usd"]) * qty, 2)
    over = round(total - remaining, 2) if remaining is not None and total > remaining else None
    when = offer_when(offer)
    summary = (f"Please confirm: {offer['provider']} · {offer['item']} · {when} · quantity {qty} · "
               f"${total:,.2f} incl. taxes · {offer['cancellation']}")
    return {"offer_id": offer["offer_id"], "quantity": qty, "tool_call_id": tool_call_id,
            "idempotency_key": f"{t.get('trip_id', 'trip')}-{offer['offer_id']}-{qty}",
            "provider": offer["provider"], "item": offer["item"], "when": when, "total": total,
            "cancellation": offer["cancellation"], "summary": summary, "note": note,
            "over_budget_by": over, "remaining_budget": remaining, "fetched_at": fetched_at}


def parse_decision(d):
    if d is True:
        return "confirm", ""
    if isinstance(d, str):
        text = d.strip()
        return ("confirm" if _decision_text(text) in CONFIRM_WORDS else "message"), text
    if isinstance(d, dict):
        action, text = d.get("action"), (d.get("text") or "").strip()
        if action == "message" and _decision_text(text) in CONFIRM_WORDS:
            return "confirm", text
        if action in ("confirm", "cancel", "message"):
            return action, text
    return "cancel", ""


# ---------- graph ----------------------------------------------------------------------

def build_graph(mcp_tools, checkpointer=None):
    agent_tools = [t for t in mcp_tools if base_name(t.name) not in GRAPH_ONLY] + APP_TOOLS
    by_name = {t.name: t for t in agent_tools}
    offer_get = find_tool(mcp_tools, "offer_get")
    purchase_tool = find_tool(mcp_tools, "purchase")
    order_lookup = find_tool(mcp_tools, "order_lookup")

    if config.DEMO_MODE:   # no API key: a rule-based stand-in plays both models (agent/demo_model.py)
        from .demo_model import DemoChat as ChatModel
    elif config.IS_GEMINI:
        from .gemini_model import GeminiChat as ChatModel
    elif config.MODEL_BACKEND == "cli":   # Claude via the logged-in CLI (tests without an API key)
        from .cli_model import CLIChat as ChatModel
    else:
        from langchain_anthropic import ChatAnthropic as ChatModel
    # Production: the SDK retries 429/5xx with backoff and times out each request (Assignment 6).
    net = {} if config.DEMO_MODE else {"timeout": config.MODEL_TIMEOUT_S, "max_retries": config.MODEL_MAX_RETRIES}
    if config.ANTHROPIC_WORKSPACE_ID and not config.DEMO_MODE and config.MODEL_BACKEND == "api":
        net["default_headers"] = {"anthropic-workspace-id": config.ANTHROPIC_WORKSPACE_ID}
    llm_kwargs = {"model": config.AGENT_MODEL, "max_tokens": config.AGENT_MAX_TOKENS, **net}
    if config.AGENT_EFFORT:
        llm_kwargs["effort"] = config.AGENT_EFFORT
    agent_llm = ChatModel(**llm_kwargs)          # no temperature: Claude 5.5 models reject it
    router_llm = ChatModel(model=config.ROUTER_MODEL, max_tokens=4000, **net)
    use_fallback = not config.DEMO_MODE and config.FALLBACK_MODEL and config.FALLBACK_MODEL != config.AGENT_MODEL
    fb_llm = ChatModel(model=config.FALLBACK_MODEL, max_tokens=config.AGENT_MAX_TOKENS, **net) if use_fallback else None

    def bind(llm, **kw):
        try:  # final-answer mode: tools stay declared (history has tool blocks) but cannot be called
            return llm.bind_tools(agent_tools, **kw)
        except Exception:
            return llm.bind_tools(agent_tools)

    fb_name = config.FALLBACK_MODEL if fb_llm else None
    with_tools = ResilientModel(bind(agent_llm), config.AGENT_MODEL, "agent", bind(fb_llm) if fb_llm else None, fb_name)
    no_tool_calls = ResilientModel(bind(agent_llm, tool_choice={"type": "none"}), config.AGENT_MODEL, "agent_final",
                                   bind(fb_llm, tool_choice={"type": "none"}) if fb_llm else None, fb_name)
    router_model = ResilientModel(router_llm, config.ROUTER_MODEL, "router")

    async def answer_only(messages):
        return await no_tool_calls.ainvoke(messages)

    def tr(state, node, **info):
        return {"turn": state.get("turn", 0), "node": node, **info}

    # -- routing and context ----------------------------------------------------------

    async def router(state: TripState):
        turn = state.get("turn", 0) + 1
        t, s = store.trip(), store.session()
        screen = guard.screen_input(state.get("user_text", ""))     # A5 input validation, before any model call
        state = {**state, "user_text": screen["text"]}
        if screen["flags"]:
            audit.log("input_flagged", actor="traveler", flags=screen["flags"])
        recent = [m.additional_kwargs.get("display", "") for m in state.get("messages", [])
                  if getattr(m, "type", "") == "human" and (m.additional_kwargs or {}).get("turn_start")][-4:]
        prompt = ROUTER_PROMPT.format(
            known=known_fields(t), missing=", ".join(trip_missing(t)) or "none", now=s.get("now"),
            location="shared" if s.get("share_location") else "not shared",
            recent="\n".join(f"- {short(r, 160)}" for r in recent) or "- (none)",
            latest=state.get("user_text", ""))
        try:
            reply = await router_model.ainvoke([HumanMessage(content=prompt)])
            data = parse_json_object(message_text(reply)) or {}
        except Exception as exc:  # degrade: the agent still answers, routed as "plan"
            data = {"stage": "plan", "reason": f"router unavailable ({type(exc).__name__}); default plan"}
            if obs.current():
                obs.current().event("router_default", reason=type(exc).__name__)
        stage = data.get("stage") if data.get("stage") in STAGES else "plan"
        if stage == "plan" and on_trip(t, s.get("now")) and s.get("share_location") and not data.get("stage"):
            stage = "onsite"
        missing = [m for m in data.get("missing", []) if isinstance(m, str)] if stage == "intake" else []
        route = {"stage": stage, "missing": missing, "reason": short(str(data.get("reason", "")), 120)}
        flags = {"injection": screen["injection"], "emergency": screen["emergency"], "input": screen["flags"]}
        trace = [{"turn": turn, "node": "router", "stage": stage, "missing": missing, "reason": route["reason"]}]
        if screen["flags"] or screen["emergency"]:
            trace.insert(0, {"turn": turn, "node": "input_guard", "flags": screen["flags"],
                             "emergency": screen["emergency"]})
        return {"turn": turn, "route": route, "steps": 0, "retries": 0, "check": None, "pending": None,
                "decision": None, "next_hop": None, "user_text": screen["text"], "flags": flags,
                "trace": trace}

    async def load_context(state: TripState):
        stage = (state.get("route") or {}).get("stage", "plan")
        text = state.get("user_text", "")
        flags = state.get("flags") or {}
        notes = (["\n\n" + INJECTION_NOTE] if flags.get("injection") else []) + \
                (["\n\n" + EMERGENCY_NOTE] if flags.get("emergency") else [])
        msg = HumanMessage(content=f"{state_block(stage)}\n\n{text}" + "".join(notes),
                           additional_kwargs={"turn_start": True, "display": text})
        return {"messages": [msg],
                "trace": [tr(state, "load_context", detail="state block: time, location, budget, profile, trip record")]}

    def after_context(state: TripState):
        route = state.get("route") or {}
        if route.get("stage") == "other":
            return "redirect"
        if route.get("stage") == "intake" and route.get("missing"):
            return "intake"
        return "agent"

    async def redirect(state: TripState):
        text = EMERGENCY_TEXT if (state.get("flags") or {}).get("emergency") else REDIRECT_TEXT
        return {"messages": [AIMessage(content=text)],
                "check": {"ok": True, "problems": [], "facts_checked": 0, "note": "fixed scope reply"},
                "trace": [tr(state, "redirect", detail="out of scope; fixed reply, no tools")]}

    async def intake(state: TripState):
        missing = (state.get("route") or {}).get("missing") or []
        note = HumanMessage(content=INTAKE_NOTE.format(missing=", ".join(missing)),
                            additional_kwargs={"app_note": True})
        reply = await answer_only([system_message()] + model_window(state["messages"] + [note]))
        return {"messages": [note, reply],
                "trace": [tr(state, "intake", missing=missing, thought=analysis_of(reply))]}

    # -- ReAct loop --------------------------------------------------------------------

    async def agent(state: TripState):
        steps = state.get("steps", 0)
        new = []
        if steps >= config.MAX_TOOL_ROUNDS:
            new.append(HumanMessage(content=BUDGET_NOTE, additional_kwargs={"app_note": True}))
            reply = await answer_only([system_message()] + model_window(state["messages"] + new))
        else:
            reply = await with_tools.ainvoke([system_message()] + model_window(state["messages"]))
        new.append(reply)
        calls = [base_name(c["name"]) for c in (getattr(reply, "tool_calls", None) or [])]
        return {"messages": new, "steps": steps + 1,
                "trace": [tr(state, "agent", step=steps + 1, action=("call " + ", ".join(calls)) if calls else "reply",
                             thought=analysis_of(reply))]}

    def after_agent(state: TripState):
        calls = getattr(state["messages"][-1], "tool_calls", None) or []
        if not calls:
            return "validate"
        if any(base_name(c["name"]) == "request_booking" for c in calls):
            return "prepare_approval"
        return "tools"

    async def tools(state: TripState):
        out, steps = [], []
        ctx = {"today": (store.session().get("now") or "")[:10],
               "stage": (state.get("route") or {}).get("stage"), "user_text": state.get("user_text", "")}
        for call in state["messages"][-1].tool_calls:
            t0 = time.perf_counter()
            ctx["trip"] = store.trip()  # A preceding call in this round may have saved a new trip.
            tool = by_name.get(call["name"])
            base, removed, blocked = base_name(call["name"]), 0, None
            if tool is None:
                blocked = f"unknown tool {call['name']}"
                msg = ToolMessage(content=f"Unknown tool: {call['name']}", tool_call_id=call["id"], status="error")
            else:
                try:   # A5 tool firewall: validate and scope the arguments before anything runs
                    call = {**call, "args": guard.check_tool_call(base, call.get("args", {}), ctx)}
                except guard.PolicyError as exc:
                    blocked = str(exc)
                    msg = ToolMessage(content=f"Blocked by app policy: {exc}", tool_call_id=call["id"], status="error")
            if tool is not None and blocked is None:
                try:
                    msg = await asyncio.wait_for(tool.ainvoke(as_tool_call(call)), timeout=config.TOOL_TIMEOUT_S)
                    if not isinstance(msg, ToolMessage):
                        msg = ToolMessage(content=str(msg), tool_call_id=call["id"])
                except asyncio.TimeoutError:  # the model sees the error and can answer without this fact
                    msg = ToolMessage(content=f"Tool error: no answer within {config.TOOL_TIMEOUT_S:.0f}s. "
                                              "Say this fact is not verified.", tool_call_id=call["id"], status="error")
                except Exception as exc:
                    msg = ToolMessage(content=f"Tool error: {type(exc).__name__}: {exc}",
                                      tool_call_id=call["id"], status="error")
                if server_of(call["name"]) != "app":
                    msg, removed = sanitize_tool_message(msg)
            if blocked or removed:
                if obs.current():
                    obs.current().event("tool_blocked" if blocked else "tool_output_sanitized", tool=base)
                audit.log("tool_blocked" if blocked else "tool_output_sanitized", actor="model", tool=base,
                          args=call.get("args", {}), reason=blocked or f"{removed} instruction-like passage(s) removed")
            ok = getattr(msg, "status", "success") != "error"
            if obs.current():
                obs.current().tool_call(server_of(call["name"]), base_name(call["name"]),
                                        (time.perf_counter() - t0) * 1000, ok, None if ok else short(tool_text(msg), 120))
            out.append(msg)
            steps.append(tr(state, "tools", server=server_of(call["name"]), tool=base,
                            args=call.get("args", {}), ok=getattr(msg, "status", "success") != "error",
                            result=short(tool_text(msg)), **({"blocked": blocked} if blocked else {}),
                            **({"sanitized": removed} if removed else {})))
        return {"messages": out, "trace": steps}

    # -- booking path: approval gate, re-check, idempotent purchase ---------------------

    async def prepare_approval(state: TripState):
        calls = state["messages"][-1].tool_calls
        first = next(c for c in calls if base_name(c["name"]) == "request_booking")
        msgs = [ToolMessage(content="Not run: the purchase request is handled on its own first. Call again if still needed.",
                            tool_call_id=c["id"], status="error") for c in calls if c["id"] != first["id"]]
        ctx = {"trip": store.trip(), "stage": (state.get("route") or {}).get("stage"),
               "user_text": state.get("user_text", "")}
        try:   # A5: a well-formed offer id, a quantity within the party size, and a traveler who asked to buy
            args = guard.check_tool_call("request_booking", first.get("args") or {}, ctx)
        except guard.PolicyError as exc:
            if obs.current():
                obs.current().event("tool_blocked", tool="request_booking")
            audit.log("tool_blocked", actor="model", tool="request_booking", args=first.get("args") or {}, reason=str(exc))
            msgs.append(ToolMessage(content=f"NOT REQUESTED. Blocked by app policy: {exc}", tool_call_id=first["id"],
                                    status="error"))
            return {"messages": msgs, "pending": None, "next_hop": "agent",
                    "trace": [tr(state, "prepare_approval", result="blocked by policy", blocked=str(exc))]}
        offer_id, qty = args["offer_id"], args["quantity"]
        ok, data, text = await call_tool(offer_get, {"offer_id": offer_id})
        offer = (data or {}).get("offer") if ok else None
        if not offer:
            msgs.append(ToolMessage(content=f"NOT PURCHASED: offer {offer_id!r} could not be loaded ({short(text, 160)}).",
                                    tool_call_id=first["id"], status="error"))
            return {"messages": msgs, "pending": None, "next_hop": "agent",
                    "trace": [tr(state, "prepare_approval", result="offer not found")]}
        lookup_ok, found, _ = await call_tool(order_lookup, {"offer_id": offer_id, "trip_id": trip_id()})
        if not lookup_ok or not isinstance((found or {}).get("orders"), list):
            msgs.append(ToolMessage(content="NOT PURCHASED: could not check the trip's existing orders.",
                                    tool_call_id=first["id"], status="error"))
            return {"messages": msgs, "pending": None, "next_hop": "agent",
                    "trace": [tr(state, "prepare_approval", result="order lookup unavailable")]}
        confirmed = [o for o in (found or {}).get("orders", []) if o.get("status") == "confirmed"]
        if confirmed:
            msgs.append(ToolMessage(content=f"NOT PURCHASED: already booked, confirmation {confirmed[0].get('confirmation')}. "
                                            "Nothing new was bought.", tool_call_id=first["id"]))
            return {"messages": msgs, "pending": None, "next_hop": "agent",
                    "trace": [tr(state, "prepare_approval", result="existing order found; no second purchase")]}
        pending = make_pending(offer, qty, first["id"], fetched_at=(data or {}).get("fetched_at"))
        audit.log("approval_shown", actor="system", summary=pending["summary"], total=pending["total"])
        return {"messages": msgs, "pending": pending, "next_hop": "approval_gate",
                "trace": [tr(state, "prepare_approval", result="summary built from a fresh quote",
                             total=pending["total"], over_budget_by=pending["over_budget_by"])]}

    async def approval_gate(state: TripState):
        pending = state.get("pending") or {}
        decision = interrupt({"type": "approval", **pending})   # pauses here until the traveler answers
        action, text = parse_decision(decision)
        audit.log("approval_decision", actor="traveler", decision=action, summary=pending.get("summary", ""))
        if action == "confirm":
            return {"decision": "confirm", "trace": [tr(state, "approval_gate", decision="approved by the traveler")]}
        msgs = [ToolMessage(content="NOT PURCHASED: the traveler did not approve this summary. " + pending.get("summary", ""),
                            tool_call_id=pending.get("tool_call_id"))]
        extra = {}
        if action == "message" and text:
            screen = guard.screen_input(text)
            text = screen["text"]
            if screen["flags"]:
                audit.log("input_flagged", actor="traveler", flags=screen["flags"])
            notes = [note for flag, note in (("injection", INJECTION_NOTE), ("emergency", EMERGENCY_NOTE))
                     if screen[flag]]
            extra = {"user_text": text, "flags": {"injection": screen["injection"],
                                                  "emergency": screen["emergency"], "input": screen["flags"]}}
            msgs.append(HumanMessage(content="\n\n".join([state_block("book"), text, *notes]),
                                     additional_kwargs={"turn_start": False, "display": text}))
        return {**extra, "decision": "decline", "pending": None, "messages": msgs,
                "trace": [tr(state, "approval_gate", decision="not approved" + (": new message" if text else ""))]}

    def after_gate(state: TripState):
        return "recheck" if state.get("decision") == "confirm" else "agent"

    async def recheck(state: TripState):
        p = state.get("pending") or {}
        ok, data, text = await call_tool(offer_get, {"offer_id": p["offer_id"]})
        offer = (data or {}).get("offer") if ok else None
        if not offer or not offer.get("available", True):
            return {"messages": [ToolMessage(content=f"NOT PURCHASED: at re-check the offer was unavailable ({short(text, 160)}).",
                                             tool_call_id=p["tool_call_id"], status="error")],
                    "pending": None, "next_hop": "agent", "trace": [tr(state, "recheck", result="offer unavailable")]}
        lookup_ok, found, _ = await call_tool(order_lookup, {"offer_id": p["offer_id"], "trip_id": trip_id()})
        if not lookup_ok or not isinstance((found or {}).get("orders"), list):
            msg = ToolMessage(content="NOT PURCHASED: could not re-check the trip's existing orders.",
                              tool_call_id=p["tool_call_id"], status="error")
            return {"messages": [msg], "pending": None, "next_hop": "agent",
                    "trace": [tr(state, "recheck", result="order lookup unavailable")]}
        confirmed = [o for o in (found or {}).get("orders", []) if o.get("status") == "confirmed"]
        if confirmed:
            return {"messages": [ToolMessage(content=f"NOT PURCHASED: already booked, confirmation {confirmed[0].get('confirmation')}.",
                                             tool_call_id=p["tool_call_id"])],
                    "pending": None, "next_hop": "agent", "trace": [tr(state, "recheck", result="already booked")]}
        new_total = round(float(offer["total_usd"]) * p["quantity"], 2)
        if abs(new_total - p["total"]) > 0.005 or offer.get("cancellation") != p.get("cancellation"):
            note = f"Changed at re-check: total was ${p['total']:,.2f}, now ${new_total:,.2f}."
            if offer.get("cancellation") != p.get("cancellation"):
                note += f" Terms now: {offer.get('cancellation')}."
            newp = make_pending(offer, p["quantity"], p["tool_call_id"], fetched_at=(data or {}).get("fetched_at"), note=note)
            return {"pending": newp, "next_hop": "approval_gate",
                    "trace": [tr(state, "recheck", result="changed; asking again", note=note)]}
        return {"next_hop": "purchase", "trace": [tr(state, "recheck", result="unchanged; no existing order")]}

    async def purchase(state: TripState):
        p = state.get("pending") or {}
        args = {"offer_id": p["offer_id"], "quantity": p["quantity"],
                "idempotency_key": p["idempotency_key"], "approved_total": p["total"]}
        steps = []
        ok, data, text = await call_tool(purchase_tool, args)
        steps.append(tr(state, "purchase", attempt=1, ok=ok, result=short(text)))
        if not ok and "TIMEOUT" in text.upper():
            ok_l, found, _ = await call_tool(order_lookup, {"idempotency_key": p["idempotency_key"], "trip_id": trip_id()})
            if not ok_l or not isinstance((found or {}).get("orders"), list):
                msg = ToolMessage(content="The provider timed out and order status is unknown. "
                                          "Check the order before trying to buy again.",
                                  tool_call_id=p["tool_call_id"], status="error")
                steps.append(tr(state, "order_lookup", reason="timeout", result="order status unknown"))
                return {"messages": [msg], "pending": None, "next_hop": "agent", "trace": steps}
            orders = found["orders"]
            steps.append(tr(state, "order_lookup", reason="timeout: look up before any retry", found=len(orders)))
            if orders:
                ok, data, text = True, {"order": orders[0]}, "order found by order_lookup"
            else:
                ok, data, text = await call_tool(purchase_tool, args)   # same key, so a retry cannot double-book
                steps.append(tr(state, "purchase", attempt=2, ok=ok, result=short(text)))
        if not ok and "PRICE_CHANGED" in text.upper():
            ok_o, d_o, _ = await call_tool(offer_get, {"offer_id": p["offer_id"]})
            offer = (d_o or {}).get("offer") if ok_o else None
            if offer:
                newp = make_pending(offer, p["quantity"], p["tool_call_id"], fetched_at=(d_o or {}).get("fetched_at"),
                                    note="The provider reported a new price at purchase time. Nothing was charged.")
                return {"pending": newp, "next_hop": "approval_gate", "trace": steps}
        order = (data or {}).get("order") if ok else None
        if order:
            store.add_order(order)
            if obs.current():
                obs.current().event("order_saved")
            audit.log("purchase", actor="system", provider=order.get("provider"), item=order.get("item"),
                      total=order.get("total_usd"), confirmation=str(order.get("confirmation", ""))[:4] + "***")
            when = offer_when(order) if order.get("check_in") else f"{order.get('date')} {order.get('time') or ''}".strip()
            content = (f"BOOKED. Confirmation {order['confirmation']}. {order['provider']} · {order['item']} · {when} · "
                       f"quantity {order['quantity']} · ${float(order['total_usd']):,.2f} incl. taxes · {order['cancellation']}. "
                       "Saved to the trip record.")
            return {"messages": [ToolMessage(content=content, tool_call_id=p["tool_call_id"])], "pending": None,
                    "next_hop": "agent", "trace": steps + [tr(state, "trip_record", update=f"order {order['confirmation']} saved")]}
        return {"messages": [ToolMessage(content=f"NOT PURCHASED: {short(text, 300)}", tool_call_id=p["tool_call_id"],
                                         status="error")],
                "pending": None, "next_hop": "agent", "trace": steps}

    def hop(state: TripState):
        return state.get("next_hop") or "agent"

    # -- output check ------------------------------------------------------------------

    async def validate(state: TripState):
        reply = strip_analysis(message_text(state["messages"][-1]))
        stage = (state.get("route") or {}).get("stage", "plan")
        report = check_reply(reply, collect_evidence(state["messages"][:-1]), stage=stage,
                             booking_evidence=collect_evidence(state["messages"][:-1], tools_only=True))
        retries = state.get("retries", 0)
        if not report["ok"] and retries < config.MAX_CHECK_RETRIES:
            feedback = HumanMessage(content=CHECK_NOTE.format(problems="; ".join(report["problems"])),
                                    additional_kwargs={"app_feedback": True})
            return {"messages": [feedback], "retries": retries + 1, "check": report, "next_hop": "agent",
                    "trace": [tr(state, "validate", ok=False, problems=report["problems"], action="sent back to the agent")]}
        out = {"check": report, "next_hop": "end",
               "trace": [tr(state, "validate", ok=report["ok"], facts_checked=report["facts_checked"],
                            problems=report["problems"])]}
        # A5 output filter: last step before the traveler sees the reply
        last = state["messages"][-1]
        if any("claims a booking" in pr or "confirmation code" in pr for pr in report["problems"]):
            reply = ("I couldn't verify the booking details in my reply. Please check the trip record "
                     "for confirmed orders before trying again." if store.trip().get("orders") else guard.NO_BOOKING_REPLY)
            audit.log("output_filtered", actor="system", findings=["unsupported booking claim replaced"])
            out["messages"] = [AIMessage(content=reply, id=last.id)]
        shown, findings = guard.filter_output(reply, SYSTEM_PROMPT, (state.get("flags") or {}).get("emergency", False))
        if findings:
            if obs.current():
                obs.current().event("output_filtered")
            audit.log("output_filtered", actor="system", findings=findings)
            out["messages"] = [AIMessage(content=shown, id=last.id)]
            out["trace"].append(tr(state, "output_filter", findings=findings))
        return out

    def after_validate(state: TripState):
        return "agent" if state.get("next_hop") == "agent" else "end"

    g = StateGraph(TripState)
    for name, fn in [("router", router), ("load_context", load_context), ("redirect", redirect),
                     ("intake", intake), ("agent", agent), ("tools", tools),
                     ("prepare_approval", prepare_approval), ("approval_gate", approval_gate),
                     ("recheck", recheck), ("purchase", purchase), ("validate", validate)]:
        g.add_node(name, obs.traced(name, fn))
    g.add_edge(START, "router")
    g.add_edge("router", "load_context")
    g.add_conditional_edges("load_context", after_context, {"redirect": "redirect", "intake": "intake", "agent": "agent"})
    g.add_edge("redirect", END)
    g.add_edge("intake", "validate")
    g.add_conditional_edges("agent", after_agent, {"tools": "tools", "prepare_approval": "prepare_approval",
                                                   "validate": "validate"})
    g.add_edge("tools", "agent")
    g.add_conditional_edges("prepare_approval", hop, {"approval_gate": "approval_gate", "agent": "agent"})
    g.add_conditional_edges("approval_gate", after_gate, {"recheck": "recheck", "agent": "agent"})
    g.add_conditional_edges("recheck", hop, {"approval_gate": "approval_gate", "purchase": "purchase", "agent": "agent"})
    g.add_conditional_edges("purchase", hop, {"approval_gate": "approval_gate", "agent": "agent"})
    g.add_conditional_edges("validate", after_validate, {"agent": "agent", "end": END})
    return g.compile(checkpointer=checkpointer)
