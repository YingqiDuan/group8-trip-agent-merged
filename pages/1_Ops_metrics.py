"""Ops metrics: health signals, quality, latency, cost and feedback from the turn logs.

Reads planner.jsonl, turns.jsonl and feedback.jsonl on this instance. In production the same JSON lines
are in Cloud Logging (and BigQuery through a log sink), which covers every instance.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

import streamlit as st  # noqa: E402

from agent import config  # noqa: E402
from agent import observability as obs  # noqa: E402
from agent import planner_metrics  # noqa: E402
from agent import ui_theme  # noqa: E402
from agent.text import public_text  # noqa: E402

st.set_page_config(page_title="Ops metrics · Trip Agent", page_icon="📈", layout="wide")
ui_theme.apply()
ui_theme.hero("Ops metrics", "Health, quality, latency, cost and traveler feedback from this instance's logs.",
              eyebrow="Operations")

if config.ADMIN_PASSWORD and st.session_state.get("admin_ok") is not True:
    pw = st.text_input("Admin password", type="password")
    if pw != config.ADMIN_PASSWORD:
        if pw:
            st.error("Wrong password.")
        st.stop()
    st.session_state.admin_ok = True


def fmt_ms(v):
    return f"{v / 1000:.1f} s" if v is not None else "n/a"


def fmt_pct(v):
    return f"{v:.0%}" if v is not None else "n/a"


def show_planner(records, hours):
    m = planner_metrics.summarize(records)
    st.caption(f"Sessions · {m['sessions']}   ·   Times in UTC   ·   Release {config.APP_VERSION}")
    if not records:
        st.info("No planner activity in this window. Build or adjust an itinerary, then refresh this page.")
        return

    requests = [r for r in records if r["type"] == "planner_request"]
    totals = m["outcomes"]
    c = st.columns(4)
    c[0].metric("Requests", m["requests"], help="Submitted builds and adjustments. A page refresh never adds a request.")
    c[1].metric("AI calls", m["ai_calls"] + m["comparisons"], help=f"Responses checked for itinerary errors · {m['checked']}")
    c[2].metric("Local fallbacks", totals["Local fallback"],
                help="A local plan was used after AI planning failed. Intentional local builds are excluded.")
    c[3].metric("Failed requests", totals["Failed"], help="No new itinerary was delivered. A fallback still delivers a local plan.")
    c = st.columns(4)
    c[0].metric("AI call error rate", fmt_pct(m["ai_error_rate"]),
                help="Share of AI planning calls that failed before a schedule could be checked. Offer comparisons are separate.")
    c[1].metric("Valid AI schedules", fmt_pct(m["valid_rate"]),
                help="Share of returned schedules that passed all itinerary checks. Includes valid unchanged schedules.")
    c[2].metric("AI latency p95", fmt_ms(m["ai_p95_ms"]))
    c[3].metric("Thumbs up", fmt_pct(m["up_rate"]), help=f"Ratings in this window · {m['ratings']}")
    st.caption(f"End-to-end latency · p50 {fmt_ms(m['p50_ms'])} · p95 {fmt_ms(m['p95_ms'])}   "
               f"·   Fallback rate for completed AI builds · {fmt_pct(m['fallback_rate'])}")
    st.subheader("AI usage")
    c = st.columns(3)
    c[0].metric("Input tokens", f"{m['input']:,}" if m["input"] or m["output"] else "n/a")
    c[1].metric("Output tokens", f"{m['output']:,}" if m["input"] or m["output"] else "n/a")
    c[2].metric("Estimated cost", f"${m['cost_usd']:.5f}" if m["cost_usd"] is not None else "n/a")
    st.caption(f"Calls with known usage and pricing · {m['priced']} of {m['ai_calls'] + m['comparisons']}. "
               "Rejected schedules count toward usage. Actual charges may vary.")

    def operation(r):
        if r["action"] == "Adjust":
            return "AI adjustment"
        return "AI build" if r["ai"] else "Local build"

    if requests:
        groups = defaultdict(list)
        by_time = defaultdict(Counter)
        bucket = obs.hour_of if hours <= 72 else obs.day_of
        for r in requests:
            groups[operation(r)].append(r)
            by_time[bucket(r)][r["outcome"]] += 1
        st.subheader("By operation")
        rows = []
        for name, group in sorted(groups.items()):
            metrics = planner_metrics.summarize(group)
            counts = metrics["outcomes"]
            rows.append({"Operation": name, "Requests": len(group), "Success": counts["Success"],
                         "No change": counts["No change"], "Local fallback": counts["Local fallback"],
                         "Failed": counts["Failed"], "p95": fmt_ms(metrics["p95_ms"])})
        st.table(rows)
        if len(by_time) > 1:
            import pandas as pd
            outcomes = ("Success", "No change", "Local fallback", "Failed")
            trend = {k: {name: group[name] for name in outcomes} for k, group in sorted(by_time.items())}
            st.subheader("Requests over time")
            st.bar_chart(pd.DataFrame.from_dict(trend, orient="index"), stack=True)

    left, right = st.columns(2)
    with left:
        st.subheader("Fallbacks and failures")
        if m["reasons"]:
            st.table([{"Reason": reason, "Requests": count} for reason, count in m["reasons"].most_common()])
        else:
            st.caption("No fallbacks or failures in this window.")
    with right:
        st.subheader("Data lookups")
        if m["tools"]:
            st.table([{"Source": name, "Calls": stats["calls"], "Errors": stats["errors"],
                       "p95": fmt_ms(stats["p95_ms"])} for name, stats in m["tools"].items()])
        st.caption("Includes uncached lookups and user-triggered offer comparisons.")
    if m["actions"]:
        actions = m["actions"]
        external = ("Live offer reviewed", "Provider opened", "External booking recorded", "External record removed")
        if any(actions[k] for k in external):
            st.subheader("External bookings")
            cols = st.columns(4)
            for col, name, key in zip(cols, ("Offers reviewed", "Provider links opened", "Recorded by travelers", "Records removed"), external):
                col.metric(name, actions[key])
            st.caption("An opened link does not confirm a purchase. Booking counts are self-reported.")
        confirmed, blocked = actions["Booking confirmed"], actions["Approval blocked"]
        if actions["Booking reviewed"] or confirmed or blocked or actions["Booking cancelled"]:
            st.subheader("Simulated bookings")
            cols = st.columns(4)
            cols[0].metric("Quotes reviewed", actions["Booking reviewed"])
            cols[1].metric("Confirmed", confirmed)
            cols[2].metric("Approval → booking", fmt_pct(obs._rate(confirmed, confirmed + blocked)),
                           help="Confirmed orders divided by explicit purchase attempts. Leaving a review does not count.")
            cols[3].metric("Cancelled", actions["Booking cancelled"])
        other = {k: v for k, v in actions.items() if k not in
                 (*external, "Booking reviewed", "Booking confirmed", "Booking cancelled")}
    else:
        other = {}
    if other:
        st.subheader("Other activity")
        st.caption(" · ".join(f"{name} ({count})" for name, count in other.items()))
    if requests:
        st.subheader("Recent requests")
        issues = st.checkbox("Only show fallbacks and failures")
        recent = [r for r in requests if not issues or r["reason"]]
        if recent:
            st.dataframe([{"Time (UTC)": r["ts"][:19].replace("T", " "), "Operation": operation(r),
                           "Outcome": r["outcome"], "Reason": r["reason"] or "—", "Days": r["days"],
                           "Stops": r["stops"], "Total": fmt_ms(r["latency_ms"]), "AI": fmt_ms(r["ai_ms"]),
                           "Trace": r["trace_id"]} for r in reversed(recent[-100:])], hide_index=True)
        else:
            st.caption("No matching requests.")


picker, refresh = st.columns([5, 1], vertical_alignment="bottom")
workspace = picker.radio("Workspace", ["Trip planner", "Boston demo"], horizontal=True, key="metrics_workspace")
refresh.button("Refresh", use_container_width=True)
hours = st.select_slider("Window", options=[1, 6, 24, 72, 168, 720], value=24,
                         format_func=lambda h: f"last {h} h" if h < 48 else f"last {h // 24} days")
since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
if workspace == "Trip planner":
    show_planner([r for r in obs.load(planner_metrics.LOG) if r.get("ts", "") >= since], hours)
    st.stop()

turns = [t for t in obs.load("turns.jsonl") if t.get("ts", "") >= since]
feedback = [f for f in obs.load("feedback.jsonl") if f.get("ts", "") >= since]
m = obs.compute_metrics(turns, feedback)

st.caption(f"{m['turns']} turns from {m['sessions']} sessions on this instance · release {config.APP_VERSION}")
if not turns:
    st.info("No turns logged in this window yet.")
    st.stop()

def fmt_signal(key, v):
    if v is None:
        return "no data"
    if key.endswith("_ms"):
        return fmt_ms(v)
    if key.endswith("_usd"):
        return f"${v:.4f}"
    return fmt_pct(v)


ICON = {"ok": "🟢", "warn": "🟡", "page": "🔴", "no data": "⚪"}
st.subheader("Health signals")
st.table([{"": ICON[r["status"]], "Signal": r["signal"], "Value": fmt_signal(r["key"], r["value"]),
           "Warn at": fmt_signal(r["key"], r["warn_at"]), "Page at": fmt_signal(r["key"], r["page_at"]),
           "Status": r["status"]} for r in obs.health(m)])


c = st.columns(4)
c[0].metric("Latency p50 / p95", f"{fmt_ms(m['latency_p50_ms'])} / {fmt_ms(m['latency_p95_ms'])}")
c[1].metric("Validator first-try pass", fmt_pct(m["validator_first_try_rate"]))
c[2].metric("Cost per message turn", f"${m['cost_per_turn_usd'] or 0:.4f}")
c[3].metric("Thumbs-up rate", fmt_pct(m["thumbs_up_rate"]), help=f"{m['feedback_count']} ratings")
c = st.columns(4)
c[0].metric("Tool error rate", fmt_pct(m["tool_error_rate"]))
c[1].metric("Turns with fallback model", fmt_pct(m["fallback_rate"]))
c[2].metric("Approval → booking", fmt_pct(m["approval_to_booking_rate"]))
c[3].metric("Prompt-cache hit rate", fmt_pct(m["cache_hit_rate"]))

left, right = st.columns(2)
with left:
    st.subheader("By stage")
    st.table([{"Stage": s, "Turns": v["turns"], "First-try pass": fmt_pct(v["first_try_rate"]),
               "p95": fmt_ms(v["latency_p95_ms"])} for s, v in sorted(m["by_stage"].items())])
with right:
    st.subheader("Tools")
    st.table([{"Tool": k, "Calls": v["calls"], "Errors": v["errors"]} for k, v in sorted(m["tool_errors"].items())])

st.subheader("Over time")
by_time = obs.metrics_by(turns, feedback, obs.hour_of if hours <= 72 else obs.day_of)
trend = {k: {"p95 latency (s)": (v["latency_p95_ms"] or 0) / 1000,
             "first-try pass rate": v["validator_first_try_rate"],
             "tool error rate": v["tool_error_rate"],
             "thumbs-up rate": v["thumbs_up_rate"]} for k, v in by_time.items()}
if len(trend) > 1:
    import pandas as pd
    df = pd.DataFrame.from_dict(trend, orient="index")
    a, b = st.columns(2)
    a.caption("p95 turn latency, seconds")
    a.line_chart(df[["p95 latency (s)"]])
    b.caption("Rates (0 to 1)")
    b.line_chart(df[["first-try pass rate", "tool error rate", "thumbs-up rate"]])
else:
    st.caption("One time bucket so far; the trend appears once there is more than one.")

def release_label(turn):
    release = turn.get("release") or {}
    mode = "Offline" if release.get("demo_mode") else "AI"
    return f"{release.get('app', '?')} · prompt {release.get('prompt', '?')} · {mode}"


st.subheader("By release")
st.caption("Compare performance by app version, prompt version and chat mode.")
st.table([{"Release": k, "Turns": v["turns"], "First-try pass": fmt_pct(v["validator_first_try_rate"]),
           "p50 / p95": f"{fmt_ms(v['latency_p50_ms'])} / {fmt_ms(v['latency_p95_ms'])}",
           "Cost per turn": f"${v['cost_per_turn_usd'] or 0:.4f}", "Tool errors": fmt_pct(v["tool_error_rate"]),
           "Approval → booking": fmt_pct(v["approval_to_booking_rate"]), "Thumbs up": fmt_pct(v["thumbs_up_rate"])}
          for k, v in obs.metrics_by(turns, feedback, release_label).items()])

st.subheader("Turns needing review")
flagged = [t for t in turns if t.get("outcome") in ("error", "degraded") or t.get("fallbacks") or t.get("tool_errors")
           or (t.get("validator") or {}).get("send_backs")]
down = {f["trace_id"] for f in feedback if f.get("score") == 0}
flagged += [t for t in turns if t["trace_id"] in down and t not in flagged]
st.dataframe([{"time": t["ts"][:19], "trace": t["trace_id"], "stage": t.get("stage"), "outcome": t.get("outcome"),
               "latency s": round(t.get("latency_ms", 0) / 1000, 1), "validator": public_text("; ".join((t.get("validator") or {}).get("problems", []))),
               "thumbs down": t["trace_id"] in down, "prompt": t["release"]["prompt"]} for t in flagged[-200:]],
             use_container_width=True)
st.caption("Run `python ops/failure_report.py` for the weekly failure review (groups these into patterns).")
