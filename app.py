"""
Positioning Dashboard: gold, silver, crude oil, Bitcoin, Ethereum. One page per market, built by market.py.

Needs COINALYZE_API_KEY in Streamlit secrets.
"""
import streamlit as st

import market

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


def ca_key():
    try:
        return st.secrets.get("COINALYZE_API_KEY")
    except Exception:
        return None


PAGES = {"Gold": market.GOLD, "Silver": market.SILVER, "Crude oil": market.WTI, "Bitcoin": market.BTC, "Ethereum": market.ETH}

st.title("Positioning Dashboard")
view = st.segmented_control("Market", list(PAGES), default="Gold", label_visibility="collapsed") or "Gold"
market.render(PAGES[view], ca_key())
