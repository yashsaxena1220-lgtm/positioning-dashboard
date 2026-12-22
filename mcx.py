"""MCX crude oil options: total call and put open interest, from the Kotak Neo API, behind a PIN."""
import hmac
import time
from datetime import datetime, timedelta, timezone

import requests
import streamlit as st

IST = timezone(timedelta(hours=5, minutes=30))
# The account's own server is only known after a full login, which is not used here, so each is tried once.
HOSTS = [f"https://{h}.kotaksecurities.com" for h in ("mis", "cis", "e21", "e22", "e41", "e43")]
UNDERLYING = "CRUDEOIL"
TRIES, LOCK = 8, 600  # wrong PINs allowed, seconds locked after that


class KotakError(Exception):
    """Message is safe to show: it never holds the token or any market data."""


def secret(name):
    try:
        return str(st.secrets.get(name) or "").strip()
    except Exception:
        return ""


@st.cache_resource
def state():
    return {"host": None, "wrong": 0, "locked_until": 0}


def get(path, token, **params):
    s, seen = state(), []
    for host in [s["host"]] if s["host"] else HOSTS:
        name = host.split("//")[1].split(".")[0]
        try:
            r = requests.get(f"{host}/market-data/1.0/watchlist/{path}", params=params, timeout=10,
                             headers={"Authorization": token, "Content-Type": "application/x-www-form-urlencoded"})
        except requests.RequestException as e:
            seen.append(f"{name}: {type(e).__name__}")
            continue
        if r.status_code == 200:
            try:
                body = r.json()
            except ValueError:
                seen.append(f"{name}: not JSON")
                continue
            s["host"] = host
            return body
        seen.append(f"{name}: {r.status_code}")
    s["host"] = None
    raise KotakError(f"{path}: " + ", ".join(seen))


@st.cache_data(ttl=3600, show_spinner=False)
def expiry(token, today):
    dates = get("expiries", token, exchange="mcx_fo", underlying=UNDERLYING, instrument_type="option").get("expiries") or []
    dates = sorted(d for d in dates if d >= today)
    if not dates:
        raise KotakError("no upcoming expiry returned")
    return dates[0]


@st.cache_data(ttl=55, show_spinner=False)
def totals(token, day):
    """Sum of every strike. Kotak returns nothing if asked for too many, so this steps down until it answers."""
    seen = []
    for count in (500, 400, 300, 200, 150, 100, 80, 60, 40):
        try:
            body = get("option-chain", token, exchange="mcx_fo", underlying=UNDERLYING, expiry=day,
                       instrument_type="option", count=count)
        except KotakError as e:
            seen.append(f"{count}: {str(e)[-12:]}")
            continue
        d = body.get("data") or body
        calls, puts, info = d.get("call") or [], d.get("put") or [], d.get("common_data") or {}
        if not calls and not puts:
            seen.append(f"{count}: empty, {'/'.join(sorted(map(str, d)))[:60]}")
            continue

        def add(rows, field):
            return sum(float((r.get("openInterest") or {}).get(field) or 0) for r in rows)

        return {"call": add(calls, "current"), "put": add(puts, "current"), "call_chg": add(calls, "change"),
                "put_chg": add(puts, "change"), "calls": len(calls), "puts": len(puts), "asked": count,
                "symbol": info.get("unlSymbol"), "lot": info.get("mktLot"), "multiplier": info.get("multiplier"),
                "t": time.time()}
    raise KotakError(f"option chain for {day}: " + "; ".join(seen))


def unlocked():
    if st.session_state.get("mcx_ok"):
        return True
    s, pin = state(), secret("MCX_PIN")
    if time.time() < s["locked_until"]:
        st.info("Too many wrong PINs. Try again in 10 minutes.")
        return False
    typed = st.text_input("Enter PIN to see the totals", type="password", key="mcx_pin", max_chars=20, width=280)
    if not typed:
        return False
    if hmac.compare_digest(typed.strip().encode(), pin.encode()):
        s["wrong"], st.session_state["mcx_ok"] = 0, True
        st.rerun()  # clears the PIN box
    if st.session_state.get("mcx_last") != typed:  # count each wrong PIN once, not on every refresh
        st.session_state["mcx_last"] = typed
        s["wrong"] += 1
        if s["wrong"] >= TRIES:
            s["wrong"], s["locked_until"] = 0, time.time() + LOCK
    st.error("Wrong PIN.")
    return False


@st.fragment(run_every=60)
def section():
    token = secret("KOTAK_TOKEN")
    if not token or not secret("MCX_PIN"):
        return  # not set up: show nothing
    st.header("MCX crude oil options")
    try:
        day = expiry(token, f"{datetime.now(IST):%Y-%m-%d}")
        d = totals(token, day)
    except KotakError as e:
        st.warning(f"Kotak data not available right now ({e}).")
        return
    except Exception as e:
        st.warning(f"Kotak data not available right now ({type(e).__name__}).")
        return
    if unlocked():
        with st.container(horizontal=True, gap="large"):
            st.metric("Total call OI", f"{d['call']:,.0f}", f"{d['call_chg']:+,.0f} today", width="content")
            st.metric("Total put OI", f"{d['put']:,.0f}", f"{d['put_chg']:+,.0f} today", width="content")
            st.metric("Put / call ratio", f"{d['put'] / d['call']:.2f}" if d["call"] else "n/a", width="content")
    st.caption(f"{d['symbol']} options, expiry {datetime.strptime(day, '%Y-%m-%d'):%d %b %Y}, {d['calls']} call and "
               f"{d['puts']} put strikes added up (lot {d['lot']}, multiplier {d['multiplier']}). From Kotak Neo, "
               f"read {datetime.fromtimestamp(d['t'], IST):%H:%M:%S} IST, refreshes every minute.")
