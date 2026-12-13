"""Booking review and on-site actions for the active planner trip."""
import math
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from . import planner, trip_services as services, live_offers, live_booking_ui
from . import planner_metrics as metrics


def reset_review():
    st.session_state.pop("booking_review", None)
    st.session_state.pop("cancel_order", None)


def leave_review():
    # Keep a checkout that the traveler opened until they record or dismiss it.
    if not st.session_state.get("booking_review", {}).get("opened"):
        reset_review()


def open_bookings(pid=None):
    leave_review()
    st.session_state.plan_tool = "Bookings"
    st.session_state.booking_kind = "Tickets & tours" if pid is not None else "Hotels"
    if pid is not None:
        st.session_state.booking_stop = pid


def _when(offer):
    if offer["kind"] == "hotel":
        return f"{offer['check_in']} → {offer['check_out']}"
    if offer["kind"] == "activity":
        return offer["date"]
    return f"{offer['date']} · {offer['time']}–{offer['end']}"


def _quantity(kind, count):
    label = "room" if kind == "hotel" else "ticket"
    return f"{count} {label}{'s' if count != 1 else ''}"


def _review(trip, pending, change):
    offer = pending["offer"]
    qty = pending["quantity"]
    total = pending["total_usd"]
    _, _, remaining = services.budget(trip)
    with st.container(border=True):
        st.subheader("Buy after approval")
        st.write(offer["item"])
        st.caption(f"{offer['provider']} · {trip['city']} · {_when(offer)}")
        st.write(f"{_quantity(offer['kind'], qty)} × ${offer['total_usd']:,.2f}")
        st.metric("Simulated total (USD)", f"${total:,.2f}")
        st.caption(f"Includes ${offer['taxes_fees_usd'] * qty:,.2f} in simulated taxes and fees. {offer['cancellation']}")
        if remaining is not None:
            if remaining < total:
                st.warning(f"This booking would put you ${total - remaining:,.2f} over budget.")
            else:
                st.write(f"Remaining after approval · ${remaining - total:,.2f}")
        st.caption("Quote valid for 15 minutes. We recheck the price and itinerary when you confirm.")
        approve, decline = st.columns(2)
        if approve.button("Confirm simulated purchase", type="primary", key="confirm_" + pending["token"],
                          use_container_width=True):
            reset_review()
            try:
                updated = services.purchase(trip, pending, approved=True)
            except ValueError as exc:
                metrics.activity("Approval blocked")
                st.session_state.plan_warning = str(exc)
                st.rerun()
            if updated is not trip:
                metrics.activity("Booking confirmed")
                code = updated["orders"][-1]["confirmation"]
                change(updated, booking=True, notice=f"Simulated booking confirmed · {code}. Save the trip to keep it.")
            st.rerun()
        if decline.button("Back to offers", use_container_width=True):
            reset_review()
            metrics.activity("Review dismissed")
            st.rerun()


def _orders(trip, change):
    active = services.confirmed(trip)
    st.subheader("🎟️ My bookings")
    if not active:
        st.caption("No confirmed bookings for this trip.")
    for order in active:
        oid = order["order_id"]
        with st.container(key=f"offercard_order_{oid}"):
            simulated = order.get("simulated", False)
            st.caption(f"Simulated · {order['confirmation']}" if simulated else "Booked externally · Recorded by you")
            st.text(order["item"])
            st.caption(f"{order['provider']} · {_when(order)}")
            st.write(f"{_quantity(order['kind'], order['quantity'])} · ${order['total_usd']:,.2f}")
            if st.session_state.get("cancel_order") == oid:
                st.warning("Remove this simulated booking and return the full amount to the trip budget?" if simulated else
                           "This removes the local record only. Contact the provider to change or cancel the actual booking.")
                if st.button("Confirm cancellation" if simulated else "Remove local record", key="remove_" + oid):
                    updated = services.cancel(trip, oid) if simulated else live_offers.remove(trip, oid)
                    metrics.activity("Booking cancelled" if simulated else "External record removed")
                    message = "Simulation cancelled." if simulated else "Local record removed. The provider booking is unchanged."
                    change(updated, booking=True, notice=message + " Save the trip to keep this change.")
                if st.button("Keep booking", key="keep_" + oid):
                    reset_review()
                    st.rerun()
            elif st.button("Cancel booking" if simulated else "Remove record", key="cancel_" + oid):
                st.session_state.cancel_order = oid
                st.rerun()
    cancelled = [o for o in trip.get("orders", []) if o["status"] == "cancelled"]
    if cancelled:
        with st.expander(f"Cancelled bookings ({len(cancelled)})"):
            for o in cancelled:
                st.caption(f"{o['confirmation']} · {o['item']} · {_when(o)}")


def bookings(trip, change):
    practice = os.getenv("TRIP_AGENT_PRACTICE") == "1"
    if practice:
        st.info("Simulation only. Offers, prices and availability are fictional. No real reservation or charge is made.")
    else:
        st.caption("Live offers · Review prices here, complete checkout on the provider site, then record your booking.")
    pending = st.session_state.get("booking_review")
    if pending and pending.get("opened"):
        # Preserve the same controls during handoff, including after visiting other sections.
        offer = pending["offer"]
        ticket = offer["kind"] == "ticket"
        st.session_state.booking_kind = "Tickets & tours" if ticket else "Hotels"
        if ticket:
            if any(s["place_id"] == offer["place_id"] for s in trip["itinerary"]):
                st.session_state.booking_stop = offer["place_id"]
            else:
                live_booking_ui.review_page(trip, pending, change, reset_review)
                return
            st.session_state.booking_qty = offer["quantity"]
    reviewing = pending is not None
    kind = st.radio("Booking type", ["Hotels", "Tickets & tours"], horizontal=True,
                    key="booking_kind", disabled=reviewing)
    pid = None
    if kind == "Hotels":
        qty = math.ceil(trip["travelers"] / 2)
    else:
        labels = {s["place_id"]: f"{s['date']} · {s['time']} · {s['activity']}" for s in trip["itinerary"]}
        visits, count = st.columns([3, 1])
        pid = visits.selectbox("Itinerary stop", list(labels), format_func=labels.get,
                               key="booking_stop", disabled=reviewing)
        st.session_state.setdefault("booking_qty", trip["travelers"])
        qty = count.number_input("Tickets", min_value=1, max_value=trip["travelers"],
                                 key="booking_qty", disabled=reviewing)
    if pending:
        if pending["offer"].get("source"):
            live_booking_ui.review_page(trip, pending, change, reset_review)
        elif practice:
            _review(trip, pending, change)
        else:
            reset_review()
            st.rerun()
        return
    selection, history = st.columns([1.35, 1], gap="large")
    with history:
        _orders(trip, change)
    with selection:
        st.subheader("🔎 Compare offers")
        if not practice:
            live_booking_ui.show_offers(trip, pid, qty)
            return
        options = services.offers(trip, pid)
        if not options:
            st.info("You already have a booking for this selection. Cancel it before choosing another offer.")
            return
        first = options[0]
        st.caption(f"{trip['city']} · {_when(first)} · {_quantity(first['kind'], qty)}")
        if kind == "Hotels":
            st.caption("Up to two travelers per room. Prices cover the whole stay.")
            if len(trip["days"]) == 1:
                st.caption("One-night stay with checkout the next day.")
        st.caption("Totals include taxes and fees. Cancel any simulated booking for a full refund.")
        for o in options:
            with st.container(key="offercard_" + o["offer_id"]):
                st.write(o["item"])
                unit = "room per night" if kind == "Hotels" else "ticket"
                st.caption(f"{o['provider']} · ${o['rate_usd']:.2f} per {unit} before fees")
                price, review = st.columns(2, vertical_alignment="center")
                price.write(f"**${o['total_usd'] * qty:,.2f} total**")
                if review.button("Review booking", key="review_" + o["offer_id"], use_container_width=True):
                    reset_review()
                    st.session_state.booking_review = services.review(trip, pid, o["offer_id"], qty)
                    metrics.activity("Booking reviewed")
                    st.rerun()


def help_on_site(trip, day, stops, weather, change):
    st.subheader("🧭 Help on site")
    st.caption("Something changed on the day? Find a nearby alternative, skip a stop or shift your schedule.")
    if not stops:
        st.info("This day has no stops. Add one in Itinerary or choose another day.")
        return
    now = datetime.now(ZoneInfo(trip["timezone"]))
    start = 0
    if now.date().isoformat() == day:
        start = next((i for i, s in enumerate(stops) if s["end"] > now.strftime("%H:%M")), len(stops) - 1)
    items = {s["place_id"]: s for s in stops}
    pid = st.selectbox("Current stop", list(items), index=start,
                       format_func=lambda p: f"{items[p]['time']} · {items[p]['activity']}")
    current = items[pid]
    st.caption("Distances start at the selected stop. Walking times are estimates. Check opening hours before leaving.")
    booked = planner.fixed_visits(trip)
    next_booking = next((s for s in stops if s["time"] > current["time"] and s["place_id"] in booked), None)
    if next_booking:
        walk = services.walking_minutes(current, next_booking)
        st.info(f"Next booking · {next_booking['time']} · {next_booking['activity']} · about {walk} min on foot")
        st.link_button("Directions to booking", planner.directions([current, next_booking]))
    if pid in booked:
        st.warning("This visit is linked to a booking. Check the reservation before editing this stop in Bookings.")
        st.button("Manage booking", on_click=open_bookings, args=(pid,))
        return
    rain = (weather or {}).get("rain")
    reason = st.radio("What happened?", ["Place closed", "Rain", "Running late", "Change of plans"],
                      index=1 if rain is not None and rain >= 50 else 0, horizontal=True)
    if reason == "Running late":
        minutes = st.select_slider("Delay in minutes", options=[15, 30, 45, 60, 90, 120, 180], value=30)
        try:
            updated = services.delay(trip, pid, minutes)
        except ValueError as exc:
            st.warning(str(exc))
        else:
            st.caption("Preview · Only this stop and later unbooked stops before the next booking will move.")
            for before, after in zip(trip["itinerary"], updated["itinerary"]):
                if before["time"] != after["time"]:
                    st.write(f"{before['time']} → **{after['time']}** · {before['activity']}")
            if st.button("Apply delay", type="primary"):
                metrics.activity("On-site delay")
                change(updated, notice=f"Schedule moved back by {minutes} minutes.")
    else:
        radius = st.select_slider("Walking limit in minutes", options=[5, 10, 15, 20, 30, 45, 60, 90], value=20)
        indoor = st.checkbox("Indoor categories only", value=reason == "Rain", key=f"indoor_{reason}")
        choices = services.nearby(trip, current, radius, indoor=indoor)
        if indoor:
            st.caption("Showing museums, shopping and food stops. Indoor access is unverified.")
        if not choices:
            st.info("No unused places match. Try a longer walk or change the indoor filter.")
        for place in choices[:4]:
            with st.container(key=f"offercard_alt_{place['id']}"):
                st.write(f"**{place['name']}**")
                st.caption(f"{place['kind']} · {place['km']:.1f} km away · about {place['walk']} min on foot")
                directions, replace = st.columns(2)
                directions.link_button("Walking route", icon=":material/directions_walk:", url=planner.directions([current, place]) + "&travelmode=walking")
                if replace.button("Replace stop", key=f"replace_{pid}_{place['id']}"):
                    updated = services.replace_stop(trip, pid, place["id"])
                    metrics.activity("On-site replacement")
                    change(updated, notice=f"Replaced {current['activity']} with {place['name']}.")
    if st.button("Skip this stop", disabled=len(trip["itinerary"]) == 1):
        updated = services.skip(trip, pid)
        metrics.activity("On-site skip")
        change(updated, notice=f"Skipped {current['activity']}. Other visit times are unchanged.")
