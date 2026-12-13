"""Shared look and feel: design tokens, layout CSS and small HTML components for every page.

Everything here is presentation only. Text that comes from trips or providers is escaped before
it is placed in HTML.
"""
from html import escape
from pathlib import Path

import streamlit as st

from . import config

ASSETS = Path(__file__).resolve().parents[1] / "assets"
BRAND = "Trip Agent"
TAGLINE = "Plan, book and adapt your trip"

KIND_ICONS = {
    "Museums": "🏛️", "Food": "🍽️", "Parks": "🌳", "Waterfront": "🌊", "Landmarks": "📍",
    "Architecture": "🏰", "Shopping": "🛍️",
}
CATEGORY_LABELS = {"city": "City", "national_park": "National park", "island": "Island",
                   "international": "International"}

_CSS = """
<style>
:root {
  --ta-primary: #1F5F73;
  --ta-primary-dark: #154656;
  --ta-primary-soft: #E6F0F2;
  --ta-accent: #E9765B;
  --ta-ink: #13232B;
  --ta-muted: #5B6B73;
  --ta-line: #DCE5E8;
  --ta-surface: #FFFFFF;
  --ta-bg: #F6F9FA;
  --ta-radius: 14px;
  --ta-shadow: 0 1px 2px rgba(19,35,43,.06), 0 4px 14px rgba(19,35,43,.06);
  --ta-shadow-hover: 0 2px 4px rgba(19,35,43,.08), 0 10px 28px rgba(19,35,43,.10);
}

html, body, [class*="css"], .stApp, .stMarkdown, button, input, textarea, select {
  font-family: "Inter", "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
}
.stApp { background: var(--ta-bg); }
.block-container { padding-top: 5.2rem; padding-bottom: 2rem; max-width: 1240px; }

/* Top navigation bar */
[data-testid="stHeader"] {
  background: rgba(255,255,255,.92); backdrop-filter: saturate(180%) blur(10px);
  -webkit-backdrop-filter: saturate(180%) blur(10px);
  border-bottom: 1px solid var(--ta-line); box-shadow: 0 1px 8px rgba(19,35,43,.05);
}
[data-testid="stHeaderLogo"] img, [data-testid="stLogo"] { height: 2.1rem !important; max-height: 2.1rem; }
[data-testid="stTopNav"] { gap: .25rem; }
[data-testid="stTopNavLink"], [data-testid="stTopNavSection"] {
  border-radius: 999px !important; padding: .4rem .95rem !important; margin: 0 .1rem;
  transition: background .15s ease, color .15s ease;
}
[data-testid="stTopNavLink"] span, [data-testid="stTopNavLink"] p { font-weight: 600; color: var(--ta-muted); }
[data-testid="stTopNavLink"]:hover { background: var(--ta-primary-soft) !important; }
[data-testid="stTopNavLink"]:hover span, [data-testid="stTopNavLink"]:hover p { color: var(--ta-primary-dark); }
[data-testid="stTopNavLink"][aria-current="page"], [data-testid="stTopNavLink"].active {
  background: var(--ta-primary) !important; box-shadow: 0 3px 10px rgba(31,95,115,.25);
}
[data-testid="stTopNavLink"][aria-current="page"] span, [data-testid="stTopNavLink"][aria-current="page"] p,
[data-testid="stTopNavLink"].active span, [data-testid="stTopNavLink"].active p { color: #fff !important; }
h1, h2, h3 { letter-spacing: -0.01em; color: var(--ta-ink); }

/* Sidebar */
[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #FFFFFF 0%, #F1F6F7 100%);
  border-right: 1px solid var(--ta-line);
}
[data-testid="stSidebar"] h2, [data-testid="stSidebar"] h3 {
  font-size: .78rem; text-transform: uppercase; letter-spacing: .08em; color: var(--ta-muted);
  margin-top: .6rem;
}

/* Buttons */
.stButton > button, .stDownloadButton > button, .stLinkButton > a, [data-testid="stFormSubmitButton"] > button {
  border-radius: 10px; font-weight: 600; transition: all .15s ease; min-height: 2.5rem;
}
.stButton > button:hover, .stDownloadButton > button:hover, .stLinkButton > a:hover {
  transform: translateY(-1px); box-shadow: var(--ta-shadow);
}
[data-testid="stBaseButton-primary"], [data-testid="stBaseButton-primaryFormSubmit"] {
  background: linear-gradient(135deg, var(--ta-primary) 0%, #2A7E92 100%); border: 0;
}
[data-testid="stBaseButton-primary"]:hover, [data-testid="stBaseButton-primaryFormSubmit"]:hover {
  background: linear-gradient(135deg, var(--ta-primary-dark) 0%, var(--ta-primary) 100%);
}
button:focus-visible, a:focus-visible, input:focus-visible, [role="radio"]:focus-visible {
  outline: 3px solid rgba(233,118,91,.55) !important; outline-offset: 2px;
}

/* Inputs */
[data-baseweb="input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] { border-radius: 10px !important; }

/* Cards: bordered containers */
[data-testid="stVerticalBlockBorderWrapper"], div[class*="st-key-card"] {
  border-radius: var(--ta-radius) !important;
}
div[class*="st-key-card"], div[class*="st-key-stop_"], div[class*="st-key-offercard"] {
  background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: var(--ta-radius);
  box-shadow: var(--ta-shadow); padding: 1rem 1.1rem; transition: box-shadow .15s ease, transform .15s ease;
}
div[class*="st-key-stop_"]:hover, div[class*="st-key-offercard"]:hover { box-shadow: var(--ta-shadow-hover); }
div[class*="st-key-stop_"] { border-left: 4px solid var(--ta-primary); }
div[class*="st-key-stop_"].booked, div[class*="st-key-stop_booked"] { border-left-color: var(--ta-accent); }

/* Pill-style radios (day picker, filters) */
div[role="radiogroup"][aria-orientation="horizontal"], div[data-testid="stRadio"] div[role="radiogroup"] { gap: .4rem; flex-wrap: wrap; }
div[class*="st-key-active_day"] label[data-baseweb="radio"] {
  background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: 999px;
  padding: .35rem .9rem; margin-right: 0; transition: all .15s ease;
}
div[class*="st-key-active_day"] label[data-baseweb="radio"]:hover { border-color: var(--ta-primary); }
div[class*="st-key-active_day"] label[data-baseweb="radio"]:has(input:checked) {
  background: var(--ta-primary); border-color: var(--ta-primary); color: #fff;
}
div[class*="st-key-active_day"] label[data-baseweb="radio"]:has(input:checked) p { color: #fff; font-weight: 600; }
div[class*="st-key-active_day"] label[data-baseweb="radio"] > div:first-child { display: none; }

/* Hero */
.ta-hero { position: relative; overflow: hidden; border-radius: 20px; padding: 2rem 2.2rem;
  margin-bottom: 1.3rem; color: #fff;
  background: radial-gradient(1200px 300px at 100% 0%, rgba(233,118,91,.35), transparent 60%),
              linear-gradient(135deg, #154656 0%, #1F5F73 45%, #2C8A9E 100%);
  box-shadow: 0 10px 30px rgba(21,70,86,.25); }
.ta-hero::after { content: ""; position: absolute; right: -60px; bottom: -80px; width: 260px; height: 260px;
  border-radius: 50%; background: rgba(255,255,255,.07); }
.ta-hero .ta-eyebrow { text-transform: uppercase; letter-spacing: .12em; font-size: .74rem; font-weight: 700; opacity: .85; }
.ta-hero h1 { color: #fff; font-size: 2.15rem; font-weight: 800; margin: .25rem 0 .35rem; padding: 0; line-height: 1.15; }
.ta-hero p { color: rgba(255,255,255,.9); font-size: 1.02rem; margin: 0; max-width: 46rem; }
.ta-hero .ta-chips { margin-top: .9rem; }
.ta-hero .ta-chip { background: rgba(255,255,255,.16); color: #fff; border-color: rgba(255,255,255,.25); }

.ta-chips { display: flex; flex-wrap: wrap; gap: .4rem; }
.ta-chip { display: inline-flex; align-items: center; gap: .3rem; font-size: .8rem; font-weight: 600;
  padding: .22rem .65rem; border-radius: 999px; border: 1px solid var(--ta-line);
  background: var(--ta-primary-soft); color: var(--ta-primary-dark); white-space: nowrap; }
.ta-chip.warm { background: #FDEDE8; color: #A24A33; border-color: #F6CFC4; }
.ta-chip.ok { background: #E7F5EC; color: #23683F; border-color: #C5E6D1; }

/* Steps */
.ta-steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: .8rem; margin: 0 0 1.2rem; }
.ta-step { background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: var(--ta-radius);
  padding: .85rem 1rem; box-shadow: var(--ta-shadow); display: flex; gap: .7rem; align-items: flex-start; }
.ta-step-n { flex: none; width: 28px; height: 28px; border-radius: 50%; display: grid; place-items: center;
  background: var(--ta-primary-soft); color: var(--ta-primary); font-weight: 800; font-size: .85rem; }
.ta-step b { display: block; color: var(--ta-ink); font-size: .92rem; }
.ta-step span { color: var(--ta-muted); font-size: .82rem; }

/* Stat cards */
.ta-stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: .8rem; margin: .2rem 0 1.1rem; }
.ta-stat { background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: var(--ta-radius);
  padding: .8rem 1rem; box-shadow: var(--ta-shadow); }
.ta-stat-label { font-size: .74rem; text-transform: uppercase; letter-spacing: .07em; color: var(--ta-muted); font-weight: 650; }
.ta-stat-value { font-size: 1.45rem; font-weight: 800; color: var(--ta-ink); line-height: 1.25; }
.ta-stat-value.bad { color: #B3412A; }
.ta-stat-hint { font-size: .76rem; color: var(--ta-muted); }

/* Stop card header */
.ta-stop { display: flex; gap: .85rem; align-items: flex-start; }
.ta-stop-n { flex: none; width: 34px; height: 34px; border-radius: 50%; display: grid; place-items: center;
  background: var(--ta-primary); color: #fff; font-weight: 800; }
.ta-stop-n.booked { background: var(--ta-accent); }
.ta-stop-body { flex: 1; min-width: 0; }
.ta-stop-meta { display: flex; flex-wrap: wrap; gap: .35rem; align-items: center; margin-bottom: .15rem; }
.ta-stop-time { font-weight: 700; color: var(--ta-primary-dark); font-size: .88rem; }
.ta-stop h3 { font-size: 1.12rem; margin: .1rem 0 .1rem; padding: 0; line-height: 1.3; overflow-wrap: anywhere; }
.ta-travel { color: var(--ta-muted); font-size: .8rem; padding: .1rem 0 .1rem 1.05rem; margin: -.2rem 0;
  border-left: 2px dashed var(--ta-line); margin-left: 1.05rem; }

/* Section headings */
.ta-section { display: flex; align-items: baseline; justify-content: space-between; gap: 1rem; margin: .4rem 0 .6rem; }
.ta-section h2 { font-size: 1.25rem; margin: 0; padding: 0; }
.ta-section span { color: var(--ta-muted); font-size: .85rem; }

/* Weather */
.ta-weather { display: flex; align-items: center; gap: .8rem; background: var(--ta-surface);
  border: 1px solid var(--ta-line); border-radius: var(--ta-radius); padding: .7rem 1rem; box-shadow: var(--ta-shadow);
  margin-bottom: .7rem; }
.ta-weather-icon { font-size: 1.8rem; }
.ta-weather b { font-size: 1.05rem; color: var(--ta-ink); }
.ta-weather small { color: var(--ta-muted); display: block; }

/* Destination card */
.ta-dest { background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: var(--ta-radius);
  padding: 1rem 1.1rem; box-shadow: var(--ta-shadow); margin-bottom: .7rem; }
.ta-dest h3 { margin: .3rem 0 .15rem; padding: 0; font-size: 1.35rem; }
.ta-dest p { color: var(--ta-muted); margin: 0; font-size: .9rem; }

/* Footer */
.ta-footer { margin-top: 2.5rem; padding: 1.1rem 0 .4rem; border-top: 1px solid var(--ta-line);
  color: var(--ta-muted); font-size: .8rem; display: flex; flex-wrap: wrap; gap: .4rem 1.2rem; justify-content: space-between; }
.ta-footer a { color: var(--ta-primary); text-decoration: none; }
.ta-footer a:hover { text-decoration: underline; }

/* Alerts & expanders */
[data-testid="stAlert"] { border-radius: 12px; }
[data-testid="stExpander"] details { border-radius: var(--ta-radius); background: var(--ta-surface); }
[data-testid="stMetric"] { background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: 12px; padding: .55rem .8rem; }
[data-testid="stChatMessage"] { background: var(--ta-surface); border: 1px solid var(--ta-line); border-radius: var(--ta-radius);
  box-shadow: var(--ta-shadow); padding: .8rem 1rem; }

/* Responsive */
@media (max-width: 900px) {
  .ta-stats { grid-template-columns: repeat(2, 1fr); }
  .ta-steps { grid-template-columns: 1fr; }
  .ta-hero { padding: 1.4rem 1.3rem; }
  .ta-hero h1 { font-size: 1.6rem; }
  .block-container { padding-top: 4.6rem; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
  .stButton > button:hover { transform: none; }
}
@media print {
  [data-testid="stSidebar"], [data-testid="stHeader"], .stButton, .stDownloadButton, .ta-footer { display: none !important; }
  .stApp { background: #fff; }
}
</style>
"""


def _html(markup: str):
    st.markdown(markup, unsafe_allow_html=True)


def apply():
    """Inject the shared stylesheet. Call once per page run, right after set_page_config."""
    _html(_CSS)


def logo():
    """Brand mark in the top navigation bar; the compact icon is used when space is tight."""
    st.logo(str(ASSETS / "logo.svg"), size="large", icon_image=str(ASSETS / "icon.svg"))


def chips(items, cls=""):
    """items: iterable of text or (text, variant)."""
    parts = []
    for item in items:
        text, variant = item if isinstance(item, tuple) else (item, "")
        parts.append(f'<span class="ta-chip {variant}">{escape(str(text))}</span>')
    return f'<div class="ta-chips {cls}">{"".join(parts)}</div>'


def hero(title, subtitle="", eyebrow="", tags=()):
    tag_html = chips(tags) if tags else ""
    _html(f'<section class="ta-hero" role="banner"><div class="ta-eyebrow">{escape(eyebrow)}</div>'
          f'<h1>{escape(title)}</h1><p>{escape(subtitle)}</p>{tag_html}</section>')


def steps(items):
    cells = "".join(f'<div class="ta-step"><div class="ta-step-n">{i}</div><div><b>{escape(t)}</b>'
                    f'<span>{escape(d)}</span></div></div>' for i, (t, d) in enumerate(items, 1))
    _html(f'<div class="ta-steps">{cells}</div>')


def stats(items):
    """items: (label, value, hint, bad?) tuples."""
    cells = []
    for label, value, hint, *rest in items:
        bad = " bad" if rest and rest[0] else ""
        cells.append(f'<div class="ta-stat"><div class="ta-stat-label">{escape(label)}</div>'
                     f'<div class="ta-stat-value{bad}">{escape(str(value))}</div>'
                     f'<div class="ta-stat-hint">{escape(hint)}</div></div>')
    _html(f'<div class="ta-stats">{"".join(cells)}</div>')


def section(title, note=""):
    _html(f'<div class="ta-section"><h2>{escape(title)}</h2><span>{escape(note)}</span></div>')


def stop_header(number, start, end, kind, title, booked=False):
    icon = KIND_ICONS.get(kind, "📍")
    status = chips([("Booked", "warm")]) if booked else ""
    _html(f'<div class="ta-stop"><div class="ta-stop-n{" booked" if booked else ""}">{number}</div>'
          f'<div class="ta-stop-body"><div class="ta-stop-meta"><span class="ta-stop-time">🕘 {escape(start)} – {escape(end)}</span>'
          f'{chips([f"{icon} {kind}"])}{status}</div><h3>{escape(title)}</h3></div></div>')


def travel_gap(text):
    _html(f'<div class="ta-travel">{escape(text)}</div>')


def weather(low, high, rain):
    icon = "🌧️" if rain is not None and rain >= 50 else "⛅" if rain is not None and rain >= 20 else "☀️"
    rain_text = f"{rain}% chance of precipitation" if rain is not None else "Precipitation unknown"
    _html(f'<div class="ta-weather"><div class="ta-weather-icon" aria-hidden="true">{icon}</div><div>'
          f'<b>{low:.0f}° – {high:.0f}°C</b><small>{rain_text} · '
          f'<a href="https://open-meteo.com/" target="_blank" rel="noopener">Open-Meteo</a></small></div></div>')


def destination_card(city, local_time):
    category = CATEGORY_LABELS.get(city.get("category"), "Destination")
    _html(f'<div class="ta-dest">{chips([category, "🕒 " + local_time + " local"])}'
          f'<h3>{escape(city["name"])}</h3><p>{escape(city.get("short_subtitle", ""))}</p></div>')


def footer():
    _html(
        f'<footer class="ta-footer"><div>© {BRAND} · Group 8 · Release {escape(str(config.APP_VERSION))}</div>'
        '<div>Places from <a href="https://www.wikipedia.org/" target="_blank" rel="noopener">Wikipedia</a> &amp; '
        '<a href="https://www.wikidata.org/" target="_blank" rel="noopener">Wikidata</a> · Weather by '
        '<a href="https://open-meteo.com/" target="_blank" rel="noopener">Open-Meteo</a> · '
        'Prices via provider sites. No purchase is made here.</div></footer>')


_DEMO_HELP = ("**Scenarios** · Each button loads a ready-made Boston trip and a suggested message.\n\n"
              "**Approvals** · The agent always asks before a simulated purchase. Reply **confirm** or use the buttons.\n\n"
              "**Demo controls** · Change the local time, your location or provider behavior to test edge cases.\n\n"
              "**Transparency** · Open **How the agent got here** under a reply to see each tool call and check.")


def help_panel(topic="planner"):
    """A short FAQ in the sidebar, so travelers can get unstuck without leaving the page."""
    with st.sidebar.expander("❔ Help & tips"):
        if topic == "demo":
            st.markdown(_DEMO_HELP)
            return
        st.markdown(
            "**Build a trip** · Pick a destination, dates and interests, then select **Build itinerary**.\n\n"
            "**Change a day** · Open **Edit stops & expenses** under the day's stops.\n\n"
            "**Book** · Use **Book a visit** on a stop, or **Bookings** for hotels. Checkout happens on the "
            "provider site; record the total afterward.\n\n"
            "**On the day** · **Help on site** finds nearby alternatives, skips a stop or shifts times.\n\n"
            "**Keep it** · Select **Save trip**. **Export calendar** adds the plan to your calendar app.")


def flash(message, icon="✅"):
    """Queue a toast that survives the next rerun."""
    st.session_state["_flash"] = (message, icon)


def show_flash():
    msg = st.session_state.pop("_flash", None)
    if msg:
        st.toast(msg[0], icon=msg[1])
