"""Trip creation, day view, maps and calendar for Streamlit."""
import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pydeck as pdk
import streamlit as st

from . import config, guard, planner, store, trip_services, trip_tools_ui, ui_theme
from . import planner_metrics as metrics


@st.cache_data(ttl=86400, max_entries=128, show_spinner=False)
def _places(city_id, extended=False):
    with metrics.lookup("Nearby places"):
        return planner.find_places(planner.DESTINATIONS[city_id], extended=extended)


@st.cache_data(ttl=3600, max_entries=128, show_spinner=False)
def _weather(city_id):
    with metrics.lookup("Weather"):
        return planner.forecast(planner.DESTINATIONS[city_id])


def _local():
    return (os.getenv("TRIP_AGENT_LOCAL") == "1" and
            st.get_option("server.address") in {"127.0.0.1", "::1", "localhost"})


def _saved_dir() -> Path:
    # Only the single-user desktop launcher may persist across browser sessions.
    root = config.STATE_DIR if _local() else config.state_dir()
    return root / "plans"


def _open(trip, trace_id=None):
    trip_tools_ui.reset_review()
    st.session_state.pop("live_results", None)
    for key in ("plan_tool", "booking_kind", "booking_stop", "booking_qty", "plan_notice", "return_itinerary", "last_day"):
        st.session_state.pop(key, None)
    st.session_state.plan_trace = trace_id
    st.session_state.active_plan = trip
    st.session_state.previous_plan = None
    st.session_state.plan_revision = 0
    st.session_state.pop("active_day", None)
    st.rerun()


def _change(trip, trace_id=None, *, booking=False, notice=None):
    trip_tools_ui.leave_review()
    st.session_state.pop("live_results", None)
    if notice:
        st.session_state.plan_notice = notice
        if not booking:
            st.session_state.return_itinerary = True
    st.session_state.previous_trace = st.session_state.get("plan_trace")
    if not booking:
        st.session_state.plan_trace = trace_id
    # Undo must not silently remove or restore booking records.
    st.session_state.previous_plan = None if booking else st.session_state.active_plan
    st.session_state.active_plan = trip
    st.session_state.plan_revision += 1
    st.rerun()


def _map(city, stops):
    view_mode = st.radio("Map view", ["Google Maps", "Numbered pins"], horizontal=True, key="map_view",
                         label_visibility="collapsed")
    if view_mode == "Google Maps":
        url = planner.google_map_url(city, stops)
        if hasattr(st, "iframe"):
            st.iframe(url, height=365)
        else:
            import streamlit.components.v1 as components
            components.iframe(url, height=365)
        return
    points = [{"position": [p["point"][1], p["point"][0]], "name": p["activity"], "number": str(i)}
              for i, p in enumerate(stops, 1)]
    if not points:
        points = [{"position": city["center"][::-1], "name": city["name"], "number": ""}]
    lon, lat = zip(*(p["position"] for p in points))
    span = max(max(lon) - min(lon), max(lat) - min(lat))
    zoom = 11 if len(points) == 1 else 9 if span > .12 else 10 if span > .055 else 11 if span > .025 else 12
    view = pdk.ViewState(longitude=(max(lon)+min(lon))/2, latitude=(max(lat)+min(lat))/2, zoom=zoom)
    pins = pdk.Layer("ScatterplotLayer", points, get_position="position", get_fill_color=[22, 94, 104],
                     get_radius=16, radius_units="pixels", pickable=True, stroked=True,
                     get_line_color=[255,255,255], line_width_min_pixels=2)
    labels = pdk.Layer("TextLayer", points, get_position="position", get_text="number",
                       get_color=[255,255,255], get_size=15, font_weight=700, pickable=True)
    deck = pdk.Deck(layers=[pins, labels], initial_view_state=view, map_provider="carto",
                    map_style="light", tooltip={"text": "{name}"})
    st.pydeck_chart(deck, height=340)


DEST_TYPES = {"All": None, "US cities": "city", "Parks": "national_park", "Islands": "island", "Global": "international"}
POPULAR = ["new-york", "san-francisco", "paris", "tokyo", "yosemite", "maui", "london", "chicago"]


def _pick_destination(city_id):
    st.session_state.dest_type = "All"
    st.session_state.dest_city = city_id


def _create():
    ui_theme.hero("Plan your next trip in minutes",
                  "Pick a destination and dates. We group real nearby places into an easy day-by-day plan "
                  "you can edit, book and take with you.",
                  eyebrow="Trip planner",
                  tags=[f"🌍 {len(planner.DESTINATIONS)} destinations", "🗺️ Live maps", "☀️ 16-day weather",
                        "📅 Calendar export"])
    ui_theme.steps([("Choose where & when", "Destination, dates and who's going."),
                    ("Tell us what you like", "Interests and how busy each day should be."),
                    ("Get your itinerary", "Edit stops, book visits and save the plan.")])
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.caption("Popular:")
        for pid in POPULAR:
            if pid in planner.DESTINATIONS:
                st.button("📍 " + planner.DESTINATIONS[pid]["name"].split(",")[0], key="popular_" + pid, type="secondary",
                          on_click=_pick_destination, args=(pid,))
    form, preview = st.columns([1.1, 1], gap="large")
    with form:
        with st.container(key="card_create"):
            group = st.radio("Destination type", list(DEST_TYPES), horizontal=True, label_visibility="collapsed",
                             key="dest_type")
            options = [k for k, c in planner.DESTINATIONS.items() if not DEST_TYPES[group] or c["category"] == DEST_TYPES[group]]
            if st.session_state.get("dest_city") not in options:
                st.session_state.dest_city = "san-francisco" if "san-francisco" in options else options[0]
            city_id = st.selectbox("Destination", options, key="dest_city",
                                   format_func=lambda k: planner.DESTINATIONS[k]["name"])
            city = planner.DESTINATIONS[city_id]
            today = datetime.now(ZoneInfo(city["timezone"])).date()
            with st.form("create_trip", border=False):
                dates = st.date_input("Travel dates", (today+timedelta(days=7), today+timedelta(days=9)),
                                      format="YYYY-MM-DD", help=f"Trips can be 1–{guard.MAX_TRIP_DAYS} days.")
                c1,c2,c3 = st.columns([1,1,1.25])
                adults = c1.number_input("Adults", 1, guard.MAX_TRAVELERS, 2)
                children = c2.number_input("Children", 0, guard.MAX_TRAVELERS-1, 0)
                budget = c3.number_input("Budget (USD)", 0, guard.MAX_BUDGET, 1800, step=50, help="Group budget. Use 0 to leave it open.")
                interests = st.multiselect("Interests", list(planner.CATEGORIES),
                                           default=["Parks", "Landmarks"] if city["category"] == "national_park"
                                           else ["Landmarks", "Museums", "Food"],
                                           format_func=lambda k: f"{ui_theme.KIND_ICONS.get(k, '')} {k}")
                pace = st.radio("Stops per day", range(2, planner.MAX_STOPS_PER_DAY + 1), index=1, horizontal=True,
                                help="Some days may have fewer stops if there aren't enough distinct places nearby.")
                use_ai = False
                if config.IS_GEMINI and not config.DEMO_MODE:
                    use_ai = st.checkbox("Plan with AI", value=True,
                                         help="Send your trip details, preferences and nearby places to the planning service when you submit.")
                    request = st.text_input("Preferences (optional)", max_chars=800,
                                            placeholder="Keep walks short and include a museum on day two.")
                submit = st.form_submit_button("Build itinerary", type="primary", use_container_width=True,
                                               icon=":material/auto_awesome:")
    with preview:
        local = datetime.now(ZoneInfo(city["timezone"])).strftime("%H:%M")
        ui_theme.destination_card(city, local)
        _map(city, [])
        st.caption(f"Time zone · {city['timezone']}. Places come from Wikipedia and Wikidata; check hours before visiting.")
    if not submit:
        return
    if len(dates) != 2 or not 0 <= (dates[1]-dates[0]).days < guard.MAX_TRIP_DAYS:
        st.error(f"Choose both dates for a trip of 1–{guard.MAX_TRIP_DAYS} days.")
        return
    if adults + children > guard.MAX_TRAVELERS:
        st.error(f"Choose at most {guard.MAX_TRAVELERS} travelers.")
        return
    with metrics.PlanRequest("Build", ai=use_ai) as run:
        try:
            with st.spinner("Looking up nearby places and grouping stops by day…"):
                requested = ((dates[1] - dates[0]).days + 1) * pace
                places = _places(city_id, extended=requested > 40)
        except (OSError, ValueError, KeyError, TypeError):
            run.fail("Place lookup failed")
            st.error("Couldn't reach the place directory. Please retry, or open a saved trip.")
            return
        try:
            trip = planner.make_trip(city_id, *dates, adults, children, budget, interests, pace, places)
        except ValueError as exc:
            run.fail("No usable places" if not places else "Local plan failed")
            st.warning(str(exc))
            return
        if use_ai:
            instruction = "Plan the best itinerary from these places. Respect the selected stops per day and interests."
            try:
                with st.spinner("Planning your days…"):
                    trip = planner.revise(trip, instruction + " " + request, initial=True, run=run)
                    trip["planner"] = "AI"
            except Exception as exc:
                run.ai_failure(exc, fallback=True)
                st.session_state.plan_warning = "AI planning is unavailable. Your itinerary uses nearby places and your interests."
        run.result(trip)
    _open(trip, run.trace_id)


def _edit_day(trip, day, key):
    plan = planner.day_plan(trip)
    taken = {p for d, stops in plan.items() if d != day for p in stops}
    choices = {p["id"]: p["name"] for p in trip["places"] if p["id"] not in taken}
    with st.expander("Edit stops & expenses"):
        with st.form("edit_" + key, border=False):
            ids = st.multiselect("Stops in visit order", list(choices), default=plan[day],
                                 format_func=choices.get, max_selections=planner.MAX_STOPS_PER_DAY,
                                 help=f"Choose up to {planner.MAX_STOPS_PER_DAY} stops. Remove a stop and select it again to move it to the end.")
            spent = st.number_input("Other expenses this day (USD)", help="Booking totals are included separately.", min_value=0.0,
                                    value=trip["expenses"].get(day, 0.0), step=5.0)
            if st.form_submit_button("Apply changes", type="primary"):
                try:
                    updated = planner.apply_plan(trip, {**plan, day: ids}) if ids or taken else None
                except planner.InvalidPlan as exc:
                    st.warning(str(exc))
                    return
                if updated:
                    updated["expenses"] = {**trip["expenses"], day: spent}
                    metrics.activity("Manual edit")
                    _change(updated)
                else:
                    st.warning("Keep at least one stop on your trip.")


def _ai(trip):
    use_cli = not config.IS_GEMINI and _local() and bool(shutil.which("claude")) and (
        config.MODEL_BACKEND == "cli" or not os.getenv("ANTHROPIC_API_KEY"))
    if config.DEMO_MODE or (not use_cli and not os.getenv(config.KEY_NAME)):
        return
    with st.expander("Adjust itinerary", expanded=False):
        st.caption("Submitting sends your request, trip details, itinerary and place list to the AI planning service. "
                   "This uses your account quota. You can undo changes.")
        with st.form("ai_" + trip["trip_id"], clear_on_submit=True, border=False):
            request = st.text_input("What would you like to change?", max_chars=800,
                                    placeholder="Make day two less busy and add a park.")
            if st.form_submit_button("Update itinerary", type="primary") and request.strip():
                with metrics.PlanRequest("Adjust", ai=True) as run:
                    try:
                        with st.spinner("Checking the revised itinerary…"):
                            updated = planner.revise(trip, request, use_cli=use_cli, run=run)
                    except Exception as exc:
                        run.ai_failure(exc)
                        if run.reason == "Booking conflict":
                            st.warning("The proposed change would move a booked visit. Your itinerary is unchanged.")
                        else:
                            st.warning("We couldn't update your itinerary. Your plan is unchanged. Try editing the stops directly.")
                        return
                    run.result(updated)
                    if updated["itinerary"] == trip["itinerary"]:
                        run.outcome = "No change"
                        st.info("No changes suggested with the available places.")
                        return
                _change({**updated, "planner": "AI"}, run.trace_id)


def _rate_plan(trace_id):
    key = "plan_rating_" + trace_id
    score = st.session_state.get(key)
    if score is not None and trace_id not in st.session_state.fb_sent:
        metrics.feedback(trace_id, score)
        st.session_state.fb_sent.add(trace_id)


def _date_label(day, fmt="%a, %b %d"):
    return date.fromisoformat(day).strftime(fmt)


def _itinerary_text(trip):
    """A plain-text copy of the plan to print, share or keep offline."""
    lines = [f"{trip['city']} · {trip['start_date']} – {trip['end_date']} · {trip['travelers']} travelers", ""]
    for n, day in enumerate(trip["days"], 1):
        lines.append(f"Day {n} · {_date_label(day, '%A, %B %d')}")
        stops = [s for s in trip["itinerary"] if s["date"] == day]
        if not stops:
            lines.append("  Open day")
        for i, s in enumerate(stops, 1):
            booked = "  [booked]" if s["status"] == "booked" else ""
            lines.append(f"  {i}. {s['time']}–{s['end']}  {s['activity']} ({s['kind']}){booked}")
        if stops:
            lines.append(f"  Route: {planner.directions(stops)}")
        lines.append("")
    for order in trip_services.confirmed(trip):
        lines.append(f"Booking · {order['item']} · ${order['total_usd']:,.2f}")
    lines.append("Times are suggestions. Check hours, access and prices with each venue.")
    return "\n".join(lines)


def _travelers(trip):
    adults, children = trip.get("adults", trip["travelers"]), trip.get("children", 0)
    text = f"{adults} adult{'s' if adults != 1 else ''}"
    return text + (f" · {children} child{'ren' if children != 1 else ''}" if children else "")


def _show(trip):
    city = planner.DESTINATIONS[trip["destination"]]
    nights = len(trip["days"])
    ui_theme.hero(trip["city"],
                  f"{_date_label(trip['start_date'], '%a, %b %d')} – {_date_label(trip['end_date'], '%a, %b %d, %Y')}",
                  eyebrow="Your trip",
                  tags=[f"📅 {nights} day{'s' if nights != 1 else ''}", f"👥 {_travelers(trip)}",
                        f"🕒 {city['timezone']}",
                        "✨ Planned with AI" if trip.get("planner") else "📍 Grouped by distance"]
                       + [f"{ui_theme.KIND_ICONS.get(i, '')} {i}" for i in trip.get("interests", [])[:4]])
    path = _saved_dir() / (trip["trip_id"] + ".json")
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if st.button("Save changes" if path.exists() else "Save trip", type="primary", icon=":material/bookmark:"):
            store.write_json(path, trip)
            metrics.activity("Save")
            ui_theme.flash("Trip saved", "💾")
            st.rerun()
        st.download_button("Export calendar", planner.calendar_bytes(trip),
                           file_name=trip["destination"]+"-"+trip["start_date"]+".ics",
                           mime="text/calendar", icon=":material/event:",
                           on_click=metrics.activity, args=("Calendar export",))
        st.download_button("Download itinerary", _itinerary_text(trip),
                           file_name=trip["destination"]+"-"+trip["start_date"]+".txt",
                           mime="text/plain", icon=":material/description:", on_click="ignore")
    expenses, reserved, left = trip_services.budget(trip)
    total = expenses + reserved
    booked = len(trip_services.confirmed(trip))
    ui_theme.stats([
        ("Days", nights, f"{_date_label(trip['start_date'], '%b %d')} – {_date_label(trip['end_date'], '%b %d')}"),
        ("Stops", len(trip["itinerary"]), f"{len(trip['places'])} places nearby"),
        ("Bookings", booked, f"${reserved:,.0f} recorded" if booked else "None recorded yet"),
        ("Over budget" if left is not None and left < 0 else "Budget left",
         f"${abs(left):,.0f}" if left is not None else "Open",
         f"of ${trip['budget_usd']:,.0f} · ${total:,.0f} used" if left is not None else "No budget set",
         left is not None and left < 0),
    ])
    with st.sidebar:
        st.subheader("Budget")
        if left is not None:
            st.metric("Remaining" if left >= 0 else "Over budget", f"${abs(left):,.2f}")
            st.progress(min(total / trip["budget_usd"], 1.))
        st.caption(f"${expenses:,.2f} in group expenses")
        if reserved:
            st.caption(f"${reserved:,.2f} in recorded bookings")
        if st.session_state.get("previous_plan") and st.button("Undo last change", use_container_width=True,
                                                               icon=":material/undo:"):
            metrics.activity("Undo")
            trip_tools_ui.leave_review()
            st.session_state.pop("live_results", None)
            st.session_state.plan_trace = st.session_state.get("previous_trace")
            st.session_state.active_plan = st.session_state.previous_plan
            st.session_state.previous_plan = None
            st.session_state.plan_revision += 1
            st.rerun()
    warning = st.session_state.pop("plan_warning", None)
    if warning:
        st.warning(warning)
    notice = st.session_state.pop("plan_notice", None)
    if notice:
        st.success(notice)
    if st.session_state.pop("return_itinerary", False) or not st.session_state.get("plan_tool"):
        st.session_state.plan_tool = "Itinerary"
    section = st.segmented_control("Trip tools", ["Itinerary", "Bookings", "Help on site"],
                                   key="plan_tool", label_visibility="collapsed", required=True,
                                   format_func={"Itinerary": "🗓️ Itinerary", "Bookings": "🎟️ Bookings",
                                                "Help on site": "🧭 Help on site"}.get,
                                   on_change=trip_tools_ui.leave_review)
    if section == "Bookings":
        trip_tools_ui.bookings(trip, _change)
        return
    trace_id = st.session_state.get("plan_trace")
    if section != "Help on site":
        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption("Planned with AI" if trip.get("planner") else "Grouped by distance and interests")
            if trace_id and trace_id not in st.session_state.fb_sent:
                st.caption("Rate this itinerary")
                st.feedback("thumbs", key="plan_rating_" + trace_id, on_change=_rate_plan, args=(trace_id,))
            elif trace_id:
                st.caption("Thanks for your feedback.")
        _ai(trip)
    days = trip["days"]
    if "active_day" not in st.session_state and st.session_state.get("last_day") in days:
        st.session_state.active_day = st.session_state.last_day
    day = st.radio("Day", days, format_func=lambda d: f"Day {days.index(d) + 1} · {_date_label(d)}",
                   key="active_day", horizontal=True, label_visibility="collapsed")
    st.session_state.last_day = day
    stops = [s for s in trip["itinerary"] if s["date"] == day]
    places = {p["id"]:p for p in trip["places"]}
    agenda, map_view = st.columns([1.05, 1], gap="large")
    with map_view:
        weather = _weather_panel(city, day, trip["destination"])
        _map(city, stops)
        if stops:
            st.link_button("Open route in Google Maps", planner.directions(stops), use_container_width=True,
                           icon=":material/directions:")
        st.caption("Stops come from Wikipedia and Wikidata. Times are suggestions. "
                   "Check access, hours and prices with the venue. Complete bookings with the provider.")
    with agenda:
        if section == "Help on site":
            trip_tools_ui.help_on_site(trip, day, stops, weather, _change)
            return
        note = f"{len(stops)} stop{'s' if len(stops) != 1 else ''} · {stops[0]['time']}–{stops[-1]['end']}" if stops else "Open day"
        ui_theme.section(f"Day {days.index(day) + 1} · {_date_label(day, '%A, %b %d')}", note)
        for order in trip_services.confirmed(trip):
            if order["kind"] == "hotel" and day in (order["check_in"], order["check_out"]):
                action = "Check in" if day == order["check_in"] else "Check out"
                label = "Simulated stay" if order.get("simulated") else "Recorded stay"
                st.info(f"{action} · {order['item']} · {label}", icon="🏨")
            elif order["kind"] == "activity" and order["date"] == day:
                st.info(f"Additional booking · {order['item']} · Check the time on your ticket.", icon="🎟️")
        if not stops:
            st.info("No stops scheduled. Add a stop below or leave this day open.", icon="🌤️")
        for i, stop in enumerate(stops, 1):
            p = places[stop["place_id"]]
            booked = stop["status"] == "booked"
            if i > 1:
                prev = stops[i - 2]
                km = planner.distance(prev["point"], stop["point"])
                walk = trip_services.walking_minutes(prev, stop)
                ui_theme.travel_gap(f"🚶 about {walk} min on foot · {km:.1f} km" if walk <= 40
                                    else f"🚌 {km:.1f} km · consider transit or a ride")
            with st.container(key=f"stop_{'booked_' if booked else ''}{stop['place_id']}"):
                ui_theme.stop_header(i, stop["time"], stop["end"], stop["kind"], stop["activity"], booked)
                links = [f"🧭 [Directions]({planner.directions([stop])})",
                         f"📖 [Wikipedia](https://en.wikipedia.org/?curid={p['id']})"]
                if p.get("website"):
                    links.append("🌐 [Website](" + p["website"].replace("(", "%28").replace(")", "%29").replace(" ", "%20") + ")")
                if booked:
                    booking = planner.fixed_visits(trip)[stop["place_id"]]
                    st.caption("Simulated booking" if booking.get("simulated") else "Booked externally · Recorded by you")
                with st.container(horizontal=True, vertical_alignment="center"):
                    st.markdown("  ·  ".join(links))
                    st.button("Manage booking" if booked else "Book a visit", key=f"book_{stop['place_id']}",
                              on_click=trip_tools_ui.open_bookings, args=(stop["place_id"],), type="tertiary",
                              icon=":material/confirmation_number:")
        _edit_day(trip, day, f"{trip['trip_id']}_{day}_{st.session_state.plan_revision}")


def _weather_panel(city, day, destination):
    w = None
    today = datetime.now(ZoneInfo(city["timezone"])).date()
    if 0 <= (date.fromisoformat(day) - today).days < 16:
        try:
            w = _weather(destination).get(day)
        except (OSError, ValueError, KeyError, TypeError):
            w = None
        if w:
            ui_theme.weather(w["low"], w["high"], w["rain"])
        else:
            st.caption("Weather unavailable. Open this trip again to retry.")
    else:
        st.caption("🌦️ This date is outside the 16-day weather forecast.")
    return w


def _delete_saved(path: Path, label: str):
    path.unlink(missing_ok=True)
    ui_theme.flash(f"Deleted {label}", "🗑️")


def render():
    trip = st.session_state.get("active_plan")
    root = _saved_dir()
    ui_theme.show_flash()
    with st.sidebar:
        if trip and st.button("+ New trip", use_container_width=True, type="primary"):
            _open(None)
        st.subheader("Saved trips")
        st.caption("Saved locally across restarts." if _local() else "Saved in this browser session only.")
        if trip:
            saved = store.read_json(root / (trip["trip_id"] + ".json"))
            st.caption("✓ Saved" if saved == trip else "⚠️ Unsaved changes · save before switching trips.")
        files = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            st.caption("No trips saved yet. Build a trip and select **Save trip** to keep it here.")
        for f in files:
            saved = store.read_json(f)
            if not saved:
                continue
            label = f"{saved['city']} · {saved['start_date']}"
            current = bool(trip) and saved.get("trip_id") == trip.get("trip_id")
            open_col, menu_col = st.columns([5, 1], vertical_alignment="center", gap="small")
            if open_col.button(label, key=f.stem, use_container_width=True,
                               type="secondary", icon=":material/location_on:" if current else ":material/luggage:"):
                metrics.activity("Reopen")
                _open(saved)
            with menu_col.popover("", icon=":material/more_vert:", help="Trip options"):
                st.caption(f"Delete **{saved['city']}** ({saved['start_date']})? This can't be undone.")
                st.button("Delete trip", key="delete_" + f.stem, type="primary", icon=":material/delete:",
                          on_click=_delete_saved, args=(f, label))
    ui_theme.help_panel()
    if trip:
        _show(trip)
    else:
        _create()
    ui_theme.footer()
