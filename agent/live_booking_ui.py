"""Live price discovery, approval handoff and traveler-reported expenses."""
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from . import config, live_offers as live, planner_metrics as metrics, trip_services


def _terms(o):
    if o["free_cancel"] is True:
        return "Free cancellation listed"
    if o["free_cancel"] is False:
        return "No free cancellation listed"
    return "Check cancellation terms"


def _facts(o):
    parts = []
    if o["rating"]:
        parts.append(f"{o['rating']:.1f}/{'10' if o['kind'] == 'hotel' else '5'}")
    if o["reviews"]:
        parts.append(f"{o['reviews']:,.0f} reviews")
    if o.get("km") is not None:
        parts.append(f"{o['km']:.1f} km from your first stop")
    if o.get("breakfast"):
        parts.append("Breakfast included")
    if o.get("minutes"):
        parts.append(f"Up to {o['minutes']:.0f} min")
    return " · ".join([*parts, _terms(o)])


def _price(o):
    if o["kind"] == "hotel":
        nightly = f" · ${o['nightly']:,.2f} per night" if o.get("nightly") else ""
        return f"${o['price']:,.2f} per stay{nightly}"
    return f"From ${o['price']:,.2f} per person · ${o['estimate']:,.2f} for {o['quantity']} at this rate"


def _recommendation(offers, remaining, picked):
    index, strength = picked
    o = offers[index]
    reason = {
        "estimate": "price", "rating": "guest ratings", "reviews": "review volume", "km": "location",
        "free_cancel": "free cancellation", "breakfast": "included breakfast",
        "venue_match": "the venue name match", "minutes": "duration",
    }[strength]
    matches = [x for x in offers if x.get("venue_match")]
    pool = matches or offers
    diff = o["estimate"] - min(x["estimate"] for x in pool)
    if matches and len(matches) == 1:
        cost = "Only this option names your venue. Check admission details before paying."
    elif o["kind"] == "ticket" and not matches:
        cost = "This is a related activity. None of the titles match your venue by name."
    else:
        group = "among venue matches" if matches else "among these hotels"
        cost = (f"USD {diff:,.2f} above the lowest estimate {group}." if diff else
                f"Lowest estimate {group}.")
    if remaining is not None:
        after = remaining - o["estimate"]
        cost += f" Estimated balance after booking · USD {after:,.2f}."
    st.info(f"AI pick · Option {index + 1} for {reason}. {cost}")


def _approve(token):
    pending = st.session_state.get("booking_review")
    if pending and pending["token"] == token and not pending["opened"] and time.time() - pending["fetched"] < live.TTL:
        pending["opened"] = True
        metrics.activity("Provider opened")


def review_page(trip, pending, change, reset):
    o = pending["offer"]
    hotel = o["kind"] == "hotel"
    opened = pending["opened"]
    st.subheader("Record your booking" if opened else "Buy after approval")
    with st.container(border=True):
        st.text(o["item"])
        if hotel:
            st.caption(f"{o['check_in']} → {o['check_out']} · Rooms · {o['quantity']} · {o['provider']} via trivago")
        else:
            st.caption(f"{o['date']} · Travelers · {o['quantity']} · Viator")
            st.caption("Check the exact venue, meeting time and admission inclusions with the provider.")
        st.text(_price(o))
        st.caption(_facts(o))
        _, _, remaining = trip_services.budget(trip)
        if remaining is not None:
            after = remaining - o["estimate"]
            st.caption(f"Estimated balance after booking · ${after:,.2f}")
            if after < 0:
                st.warning("This estimate exceeds your remaining budget.")
    if not opened:
        st.write("Approval opens the provider in a new tab. Check dates, guests, taxes and the final total there. "
                 "You decide whether to pay. Nothing is charged or recorded here.")
        if time.time() - pending["fetched"] >= live.TTL:
            st.warning("This search has expired. Go back to refresh the offers.")
        else:
            st.link_button(f"Approve and open {o['source']}", o["url"], type="primary",
                           on_click=_approve, args=(pending["token"],), key="out_" + pending["token"])
    else:
        st.caption("Only add a booking after the provider confirms it. Enter the actual group total, including fees. "
                   "The planner cannot verify, modify or cancel an external order.")
        with st.form("record_" + pending["token"], border=False):
            total = st.number_input("Final total in USD", min_value=0.0, value=None, step=0.01, placeholder="0.00")
            link = False
            if not hotel:
                stop = next((s for s in trip["itinerary"] if live.matches_stop(o, s)), None)
                if stop and stop["status"] != "booked":
                    link = st.checkbox(f"This covers {stop['activity']} at {o['time']}–{o['end']}. Lock that stop.")
                    st.caption("Leave unchecked to add a separate activity on this date without moving or locking any stop.")
                else:
                    st.caption("The original stop changed or is already booked. This will be a separate activity on this date.")
            attested = st.checkbox("I completed this booking with the provider for the dates and quantity above.")
            if st.form_submit_button("Record booking", type="primary"):
                try:
                    updated = live.record(trip, pending, total, attested=attested, link_stop=link)
                except ValueError as exc:
                    st.warning(str(exc))
                else:
                    metrics.activity("External booking recorded")
                    reset()
                    st.session_state.pop("live_results", None)
                    change(updated, booking=True, notice="Booking added to your itinerary and budget. Save your trip to keep it.")
    if st.button("Leave without recording" if opened else "Back to offers"):
        reset()
        st.rerun()


def _compare(trip, offers, results, remaining):
    if len(offers) < 2 or config.DEMO_MODE or not config.IS_GEMINI:
        return
    if st.button("Compare with AI", icon=":material/auto_awesome:", help="Share price, rating, terms, distance and remaining budget with the AI service."):
        results.pop("pick", None)
        try:
            with st.spinner("Comparing value and fit…"):
                with metrics.lookup("Offer comparison"):
                    index, strength, usage = live.compare(offers, remaining)
            metrics.comparison_usage(usage)
            results["pick"] = (index, strength)
        except Exception:
            st.warning("AI comparison is unavailable. You can still review the provider prices below.")
    if results.get("pick"):
        index = results["pick"][0]
        with st.container(key="offercard_pick"):
            _recommendation(offers, remaining, results["pick"])
            _offer_details(trip, offers[index], index)
            if st.button("Review AI pick"):
                _review_offer(trip, offers[index], results["fetched"])
        st.caption("Other offers")
        return index


def _offer_details(trip, o, index):
    label = o.get("area") if o["kind"] == "hotel" else ("Venue name match" if o["venue_match"] else "Related activity")
    st.caption(f"Option {index + 1} · {label or trip['city']} · {o['provider']}")
    st.text(o["item"])
    st.text(_price(o))
    st.caption(_facts(o))


def _review_offer(trip, offer, fetched):
    try:
        st.session_state.booking_review = live.review(trip, offer, fetched)
    except ValueError as exc:
        st.warning(str(exc))
        return
    metrics.activity("Live offer reviewed")
    st.rerun()


def show_offers(trip, pid, qty):
    hotel = pid is None
    stop = next((s for s in trip["itinerary"] if s["place_id"] == pid), None)
    if hotel and any(o["kind"] == "hotel" for o in trip_services.confirmed(trip)):
        st.info("A stay is already recorded for this trip. See My bookings.")
        return
    ages = []
    if hotel:
        arrival, departure = live.stay_dates(trip)
        st.caption(f"{trip['city']} · {arrival} → {departure} · {trip['travelers']} travelers")
        if len(trip["days"]) == 1:
            st.caption("One-night stay with checkout the next day.")
        maximum = min(trip["adults"], 6)
        qty = st.number_input("Rooms", 1, maximum, min(qty, maximum), key="live_rooms_" + trip["trip_id"])
        for child in range(trip["children"]):
            ages.append(st.number_input(f"Child {child + 1} · age at check-in", min_value=0, max_value=17,
                                        step=1, value=None, key=f"age_{trip['trip_id']}_{child}"))
        st.caption("Search sends the destination center, dates, room count, group size and any child ages to trivago. "
                   "US market · USD. Check the final price, fees and room coverage on the provider site.")
        search_day = arrival
    else:
        st.caption(f"{stop['activity']} · {stop['date']} · {stop['time']}–{stop['end']} planned")
        st.caption("Search sends the city, stop name and date to Viator. Per-person starting prices may vary by age "
                   "and group size. Check the exact time and inclusions before buying.")
        search_day = stop["date"]
    if search_day < datetime.now(ZoneInfo(trip["timezone"])).date().isoformat():
        st.info("Live pricing is only available for current or future dates.")
        return
    key = (trip["trip_id"], pid, search_day, qty, tuple(ages))
    results = st.session_state.get("live_results", {})
    if results.get("key") != key:
        results = {}
    if st.button("Refresh prices" if results else "Search live offers", type="primary",
                 icon=":material/refresh:" if results else ":material/search:"):
        st.session_state.pop("live_results", None)
        results = {}
        try:
            with st.spinner("Checking provider prices…"):
                with metrics.lookup("Hotel rates" if hotel else "Activity prices"):
                    if hotel:
                        offers = live.hotel_offers(trip, qty, ages)
                    else:
                        sid = st.session_state.setdefault("activity_search_session", str(uuid.uuid4()))
                        offers = live.activity_offers(trip, pid, qty, sid)
        except (live.SearchError, ValueError, TypeError, KeyError, AttributeError) as exc:
            st.warning(str(exc) if isinstance(exc, live.SearchError) else "Live prices could not be read. Try again later.")
        else:
            results = {"key": key, "fetched": time.time(), "offers": offers}
            st.session_state.live_results = results
    if not results or not results["offers"]:
        if results:
            st.info("No priced offers returned. You can check directly with the provider.")
        if not hotel:
            place = next(p for p in trip["places"] if p["id"] == pid)
            if place.get("website"):
                st.link_button("Visit venue website", place["website"])
        st.link_button("Search trivago" if hotel else "Search Viator",
                       "https://www.trivago.com/" if hotel else "https://www.viator.com/")
        return
    if time.time() - results["fetched"] >= live.TTL:
        st.warning("Refresh the prices to see current offers.")
        return
    offers = results["offers"]
    ts = datetime.fromtimestamp(results["fetched"], ZoneInfo(trip["timezone"])).strftime("%H:%M %Z")
    st.caption(f"Prices checked at {ts} · " + ("Lowest returned rate per property" if hotel else "Related options may cover different venues"))
    selected = _compare(trip, offers, results, trip_services.budget(trip)[2])
    for i, o in enumerate(offers):
        if i == selected:
            continue
        with st.container(key=f"offercard_{i}"):
            _offer_details(trip, o, i)
            if st.button("Review offer", key=f"offer_{i}_{results['fetched']}", icon=":material/arrow_forward:"):
                _review_offer(trip, o, results["fetched"])
