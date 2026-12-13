"""Entry point for the Group 8 trip agent: session setup, access code and top navigation.   Run:  streamlit run app.py"""
import uuid

from dotenv import load_dotenv

load_dotenv()

import streamlit as st  # noqa: E402

from agent import config, planner_ui, store, ui_theme  # noqa: E402

st.set_page_config(page_title="Trip Agent · Plan, book and adapt your trip", page_icon="🧭", layout="wide",
                   menu_items={"About": "Trip Agent by Group 8: day-by-day itineraries from real places, "
                                        "live offers and on-site help. No purchase is made in the app."})
ui_theme.apply()


# Each browser session gets its own state folder (trip record, profile, provider sandbox).
if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex
    st.session_state.turns_used = 0
    st.session_state.fb_sent = set()
    store.prune_sessions(config.SESSION_TTL_HOURS)
config.use_session(st.session_state.session_id)

# Optional access code so a public URL cannot burn API credit (set APP_ACCESS_CODE in the service).
if config.APP_ACCESS_CODE and not st.session_state.get("unlocked"):
    ui_theme.hero("Welcome to Trip Agent", "Enter the access code you were given to continue.", eyebrow="Private preview")
    code = st.text_input("Access code", type="password")
    if code and code == config.APP_ACCESS_CODE:
        st.session_state.unlocked = True
        st.rerun()
    elif code:
        st.error("Wrong code.")
    st.stop()

ui_theme.logo()
pages = [
    st.Page(planner_ui.render, title="Trip planner", icon=":material/travel_explore:", url_path="planner", default=True),
    st.Page("views/boston_demo.py", title="Boston demo", icon=":material/forum:", url_path="boston-demo"),
    st.Page("pages/1_Ops_metrics.py", title="Ops metrics", icon=":material/monitoring:", url_path="Ops_metrics"),
]
st.navigation(pages, position="top").run()
