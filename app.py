"""
Positioning Dashboard: gold, silver, crude oil, Bitcoin, Ethereum, built by market.py, and Nifty futures, built by mcx.py.

Needs COINALYZE_API_KEY in Streamlit secrets.
"""
import streamlit as st

import display
import market
import mcx

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


def ca_key():
    try:
        return st.secrets.get("COINALYZE_API_KEY")
    except Exception:
        return None


PAGES = {"Gold": market.GOLD, "Silver": market.SILVER, "Crude oil": market.WTI, "Bitcoin": market.BTC, "Ethereum": market.ETH}

display.style()
st.title("Positioning Dashboard")
with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center", key="topbar"):
    view = st.segmented_control("Market", [*PAGES, "Nifty"], default="Gold", label_visibility="collapsed", key="page",
                                bind="query-params") or "Gold"
    display.buttons()
if view in PAGES:
    market.render(PAGES[view], ca_key())
else:
    mcx.nifty_page()
