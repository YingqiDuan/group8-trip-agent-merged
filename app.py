"""Streamlit UI for the Group 8 trip agent.   Run:  streamlit run app.py"""
import os
import traceback
import uuid

from dotenv import load_dotenv

load_dotenv()

import streamlit as st  # noqa: E402

from agent import config, guard, mcp_pool, runner, store  # noqa: E402
from agent import observability as obs  # noqa: E402
from agent.graph import parse_decision
from agent.text import message_text, public_text, strip_analysis  # noqa: E402

st.set_page_config(page_title="Trip agent · Group 8", page_icon="🧭", layout="wide")


@st.cache_resource
def warm_mcp_servers() -> bool:
    """Start the two MCP servers when the app first loads, so the first traveler's turn does not wait for them."""
    if config.MCP_TRANSPORT == "http":
        try:
            mcp_pool.urls()
        except Exception:
            return False   # the first turn starts them again and logs any error with its trace id
    return True


AQUARIUM = {"label": "outside the New England Aquarium", "lat": 42.3591, "lon": -71.0498}
SCENARIOS = {
    "plan": {
        "button": "Use case 1: plan a trip",
        "preset": "new",
        "session": {"now": "2026-11-04T10:00", "share_location": False, "location": None},
        "suggestion": "Plan a 4-day trip to Boston for the two of us. We like museums and good food, and we don't want to walk much.",
    },
    "book": {
        "button": "Use case 3: buy after approval",
        "preset": "boston",
        "session": {"now": "2026-11-04T10:00", "share_location": False, "location": None},
        "suggestion": "Just book the cheapest hotel for our dates.",
    },
    "onsite": {
        "button": "Use case 5: help on site",
        "preset": "boston",
        "session": {"now": "2026-11-21T13:05", "share_location": True, "location": AQUARIUM},
        "suggestion": "The aquarium is closed?? What now?",
    },
}
PROVIDER_MODES = {"Normal": "normal", "Price rises at re-check": "price_change", "Purchase times out": "timeout"}


@st.cache_resource
def checkpointer():
    return runner.new_checkpointer()


def start_scenario(key: str):
    sc = SCENARIOS[key]
    store.reset_demo(sc["preset"], {**sc["session"], "provider_scenario": "normal"})
    st.session_state.update(thread_id=uuid.uuid4().hex, log=[], pending=None, trace_len=0,
                            scenario=key, shown_ai=None)


# Each browser session gets its own state folder (trip record, profile, provider sandbox).
if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex
    st.session_state.turns_used = 0
    st.session_state.fb_sent = set()
    store.prune_sessions(config.SESSION_TTL_HOURS)
config.use_session(st.session_state.session_id)

# Optional access code so a public URL cannot burn API credit (set APP_ACCESS_CODE in the service).
if config.APP_ACCESS_CODE and not st.session_state.get("unlocked"):
    st.title("Trip agent")
    code = st.text_input("Access code", type="password")
    if code and code == config.APP_ACCESS_CODE:
        st.session_state.unlocked = True
        st.rerun()
    elif code:
        st.error("Wrong code.")
    st.stop()

workspace = st.sidebar.radio("Workspace", ["Trip planner", "Boston demo"], key="workspace")
if workspace == "Trip planner":
    from agent.planner_ui import render
    render()
    st.stop()

warm_mcp_servers()
if "thread_id" not in st.session_state:
    start_scenario("onsite")


# ---------- running the graph ---------------------------------------------------------

def record_result(result: dict):
    trace = result.get("trace", [])
    new_trace = trace[st.session_state.trace_len:]
    st.session_state.trace_len = len(trace)
    pending = runner.pending_interrupt(result)
    last_ai = next((m for m in reversed(result.get("messages", [])) if getattr(m, "type", "") == "ai"), None)
    text = strip_analysis(message_text(last_ai)) if last_ai is not None else ""
    if last_ai is not None and last_ai.id == st.session_state.shown_ai:
        text = ""  # same model message as before (e.g. a second approval after a price change)
    if last_ai is not None:
        st.session_state.shown_ai = last_ai.id
    if text or new_trace:
        st.session_state.log.append({"role": "assistant", "text": text, "trace": new_trace,
                                     "check": None if pending else result.get("check"),
                                     "trace_id": result.get("trace_id"), "stage": result.get("stage"),
                                     "degraded": result.get("degraded", False)})
    st.session_state.pending = pending
    if pending:
        st.session_state.log.append({"role": "approval", "data": pending, "status": "waiting"})


def run(kind: str, payload):
    if st.session_state.turns_used >= config.MAX_TURNS_PER_SESSION:
        st.session_state.log.append({"role": "error", "text": "This session reached its message limit. "
                                     "Start a new scenario or come back later.", "detail": ""})
        return
    st.session_state.turns_used += 1
    try:
        with st.spinner("The agent is working: routing, calling tools, checking the reply…"):
            if kind == "message":
                result = runner.send_message(payload, st.session_state.thread_id, checkpointer())
            else:
                result = runner.resume(payload, st.session_state.thread_id, checkpointer())
        record_result(result)
    except Exception as exc:  # logged with its trace id by the runner; the traveler sees a short message
        if os.environ.get("SHOW_ERROR_DETAILS") == "1":
            traceback.print_exc()
        tid = getattr(exc, "trace_id", "n/a")
        st.session_state.log.append({"role": "error", "text": "Something went wrong. Check the trip record "
                                     f"before trying again. (trace {tid})"})


def close_waiting_approval(status: str):
    for entry in reversed(st.session_state.log):
        if entry["role"] == "approval" and entry["status"] == "waiting":
            entry["status"] = status
            break


def handle_user_text(text: str):
    if len(text) > config.MAX_INPUT_CHARS:
        st.session_state.log.append({"role": "error", "text": f"Messages are limited to {config.MAX_INPUT_CHARS:,} "
                                     "characters. Please shorten it.", "detail": ""})
        return
    st.session_state.log.append({"role": "user", "text": guard.mask_pii(text)[0]})
    if st.session_state.pending:
        is_confirm = parse_decision(text)[0] == "confirm"
        close_waiting_approval("approved" if is_confirm else "not approved (new message)")
        run("resume", {"action": "message", "text": text})
    else:
        run("message", text)


def handle_decision(action: str):
    close_waiting_approval("approved" if action == "confirm" else "cancelled")
    run("resume", {"action": action})


# ---------- sidebar: scenarios, demo controls, trip record, profile ------------------

with st.sidebar:
    st.subheader("Demo scenarios")
    for key, sc in SCENARIOS.items():
        if st.button(sc["button"], use_container_width=True, type="primary" if st.session_state.scenario == key else "secondary"):
            start_scenario(key)
            st.rerun()

    st.subheader("Demo controls")
    sess = store.session()
    now = st.text_input("Local time (YYYY-MM-DDTHH:MM)", value=sess.get("now") or "2026-11-04T10:00")
    share = st.toggle("Share location", value=bool(sess.get("share_location")))
    named = [AQUARIUM] + [{"label": p["name"], "lat": p["lat"], "lon": p["lon"]}
                          for p in store.places() if p["kind"] in ("museum", "hotel", "market")]
    labels = [x["label"] for x in named]
    current_label = (sess.get("location") or AQUARIUM).get("label")
    where = st.selectbox("Where am I?", labels, index=labels.index(current_label) if current_label in labels else 0,
                         disabled=not share)
    mode_label = next((k for k, v in PROVIDER_MODES.items() if v == sess.get("provider_scenario")), "Normal")
    mode = st.radio("Provider behaviour (for tests)", list(PROVIDER_MODES), index=list(PROVIDER_MODES).index(mode_label))
    store.save_session({"now": now.strip(), "share_location": share,
                        "location": next(x for x in named if x["label"] == where) if share else None,
                        "provider_scenario": PROVIDER_MODES[mode]})

    st.subheader("Trip record")
    trip = store.trip()
    budget, spent, remaining = store.budget_summary(trip)
    if trip.get("city"):
        st.caption(f"{trip['city']}, {trip.get('start_date')} to {trip.get('end_date')}, {trip.get('travelers')} travelers")
    else:
        st.caption("New trip: no city, dates or budget yet.")
    c1, c2 = st.columns(2)
    c1.metric("Budget", f"${budget:,.0f}" if budget else "not set")
    c2.metric("Remaining", f"${remaining:,.0f}" if remaining is not None else "n/a")
    for order in trip.get("orders", []):
        st.markdown(f"**{order['confirmation']}**  {order['item']}  \n{order.get('date') or ''} {order.get('time') or ''}"
                    f"  ${float(order['total_usd']):,.2f}  ({order['cancellation']})")
    if trip.get("itinerary"):
        with st.expander(f"Itinerary ({len(trip['itinerary'])} stops)"):
            for s in trip["itinerary"]:
                st.markdown(f"{s.get('date')} {s.get('time') or ''}  {s.get('activity')}  *{s.get('status', '')}*")

    st.subheader("Traveler profile")
    prof = store.profile()
    with st.form("profile"):
        walk = st.number_input("Walks at most (minutes at a time)", 1, 120, int(prof.get("walking_limit_min") or 10))
        diets = ["none", "vegetarian", "vegan", "halal", "kosher"]
        if prof.get("diet") and prof["diet"] not in diets:
            diets.append(prof["diet"])
        diet = st.selectbox("Diet", diets, index=diets.index(prof.get("diet")) if prof.get("diet") in diets else 0)
        refundable = st.checkbox("Prefer refundable bookings", value=bool(prof.get("refundable_preferred")))
        if st.form_submit_button("Save profile"):
            store.save_profile({**prof, "walking_limit_min": int(walk), "diet": None if diet == "none" else diet,
                                "refundable_preferred": refundable})
            st.toast("Profile saved")
    st.caption("Offline mode · Rule-based replies" if config.DEMO_MODE else "AI chat enabled")


# ---------- main: chat --------------------------------------------------------------

st.title("Trip agent")
st.caption("Plan a Boston trip and try a simulated booking. Places, prices and hours are sample data. "
           "No purchases are made.")

if not config.DEMO_MODE and config.MODEL_BACKEND != "cli" and not os.environ.get(config.KEY_NAME):
    st.error("AI chat is unavailable. Please contact the app administrator.")


def render_trace(steps):
    lines = []
    for s in steps:
        node = s.get("node")
        if node == "router":
            lines.append(f"Router: stage **{s.get('stage')}**" + (f", missing {', '.join(s['missing'])}" if s.get("missing") else "")
                         + (f" ({s['reason']})" if s.get("reason") else ""))
        elif node == "load_context":
            lines.append(f"Context: {s.get('detail')}")
        elif node in ("agent", "intake"):
            label = "Intake" if node == "intake" else f"Agent step {s.get('step')}"
            lines.append(f"{label}: {s.get('action', 'reply')}" + (f"  \n  _Thought: {s['thought']}_" if s.get("thought") else ""))
        elif node == "tools":
            args = ", ".join(f"{k}={v}" for k, v in (s.get("args") or {}).items())
            lines.append(f"Tool ({s.get('server')}) `{s.get('tool')}`({args}) → {'ok' if s.get('ok') else 'error'}: {s.get('result')}")
        elif node == "validate":
            if s.get("ok"):
                lines.append(f"Check: passed ({s.get('facts_checked', 0)} facts matched tool results)")
            else:
                lines.append("Check: " + "; ".join(s.get("problems", [])) + (f" → {s['action']}" if s.get("action") else ""))
        else:
            detail = {k: v for k, v in s.items() if k not in ("turn", "node")}
            lines.append(f"{node.replace('_', ' ').capitalize()}: " + ", ".join(f"{k} {v}" for k, v in detail.items()))
    st.markdown(public_text("\n".join(f"{i + 1}. {line}" for i, line in enumerate(lines))))


def render_feedback(entry, i: int):
    """Thumbs up/down per reply, logged with the reply's trace id (the feedback loop's input)."""
    tid = entry["trace_id"]
    score = st.feedback("thumbs", key=f"fb_{i}_{tid}")
    if score is not None and tid not in st.session_state.fb_sent:
        if score == 1:
            obs.record_feedback(tid, 1, stage=entry.get("stage"))
            st.session_state.fb_sent.add(tid)
        else:
            comment = st.text_input("What went wrong? (optional)", key=f"fbc_{i}_{tid}")
            if st.button("Send feedback", key=f"fbs_{i}_{tid}"):
                obs.record_feedback(tid, 0, comment, stage=entry.get("stage"))
                st.session_state.fb_sent.add(tid)
                st.toast("Thanks, logged for review")
    st.caption(f"trace {tid} · release {config.APP_VERSION}")


def render_approval(entry, active: bool):
    p = entry["data"]
    with st.container(border=True):
        st.markdown("**Please confirm**")
        if p.get("note"):
            st.warning(p["note"])
        st.markdown(
            f"| | |\n|---|---|\n| Provider | {p.get('provider')} |\n| Item | {p.get('item')} |\n| When | {p.get('when')} |\n"
            f"| Quantity | {p.get('quantity')} |\n| Total incl. taxes | **${p.get('total', 0):,.2f}** |\n"
            f"| Cancellation | {p.get('cancellation')} |")
        if p.get("over_budget_by"):
            st.error(f"This is ${p['over_budget_by']:,.2f} over the remaining budget (${p['remaining_budget']:,.2f}).")
        if p.get("fetched_at"):
            st.caption(f"Quote fetched {p['fetched_at']}. The offer and existing orders are checked again after you confirm.")
        if active:
            b1, b2 = st.columns(2)
            if b1.button("Confirm", type="primary", use_container_width=True):
                handle_decision("confirm")
                st.rerun()
            if b2.button("Cancel", use_container_width=True):
                handle_decision("cancel")
                st.rerun()
        else:
            st.caption(f"Status: {entry['status']}")


log = st.session_state.log
if not log:
    sc = SCENARIOS[st.session_state.scenario]
    st.info("Pick a scenario on the left, or send the suggested message.")
    if st.button(sc["suggestion"]):
        handle_user_text(sc["suggestion"])
        st.rerun()

for i, entry in enumerate(log):
    if entry["role"] == "user":
        with st.chat_message("user"):
            st.markdown(entry["text"])
    elif entry["role"] == "assistant":
        with st.chat_message("assistant"):
            if entry["text"]:
                st.markdown(public_text(entry["text"]))
            if entry.get("check"):
                chk = entry["check"]
                if chk.get("ok"):
                    st.caption(f"Checked: {chk.get('facts_checked', 0)} facts matched tool results.")
                else:
                    st.caption(public_text("Check found issues: " + "; ".join(chk.get("problems", []))))
            if entry.get("trace"):
                with st.expander("How the agent got here"):
                    render_trace(entry["trace"])
            if entry.get("trace_id"):
                render_feedback(entry, i)
    elif entry["role"] == "approval":
        with st.chat_message("assistant"):
            render_approval(entry, active=entry["status"] == "waiting" and i == len(log) - 1)
    elif entry["role"] == "error":
        with st.chat_message("assistant"):
            st.error(public_text(entry["text"]))

prompt = st.chat_input("Reply “confirm” to approve, or type a message" if st.session_state.pending else "Message the trip agent")
if prompt:
    handle_user_text(prompt)
    st.rerun()
