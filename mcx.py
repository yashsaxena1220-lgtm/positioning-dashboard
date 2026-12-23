"""MCX crude oil: live futures price and open interest, and option totals, from the Kotak Neo API, behind a PIN."""
import hmac
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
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
    """GET from the first Kotak server that answers. The path keeps its | and , as they are, as Kotak expects."""
    s, seen, label = state(), [], path.split("/")[-1]
    for host in [s["host"]] if s["host"] else HOSTS:
        name = host.split("//")[1].split(".")[0]
        try:
            with requests.Session() as web:
                req = web.prepare_request(requests.Request("GET", f"{host}/", params=params, headers={
                    "Authorization": token, "Content-Type": "application/x-www-form-urlencoded"}))
                req.url = req.url.replace(f"{host}/", f"{host}/{path}", 1)
                r = web.send(req, timeout=10)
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
    raise KotakError(f"{label}: " + ", ".join(seen))


def number(row, *names):
    """First of these fields that holds a number, or None."""
    for n in names:
        try:
            return float(row[n])
        except (KeyError, TypeError, ValueError):
            pass
    return None


def keys(x):
    return "/".join(sorted(map(str, x)))[:120] if isinstance(x, dict) else type(x).__name__


def quote_oi(token, symbols):
    """{token: open interest} from the quotes request, 50 instruments at a time. Also returns the reply's field names."""
    out, shape = {}, ""
    for kind in ("oi", "all"):
        for i in range(0, len(symbols), 50):
            body = get(f"script-details/1.0/quotes/neosymbol/{','.join(symbols[i:i + 50])}/{kind}", token)
            rows = body if isinstance(body, list) else body.get("data") or body.get("message") or []
            rows = rows if isinstance(rows, list) else []
            shape = keys(rows[0]) if rows else keys(body)
            for q in rows:
                v = number(q, "open_int", "open_interest", "openInterest", "oi")
                if v is not None:
                    out[str(q.get("exchange_token") or q.get("instrument_token"))] = v
        if any(out.values()):
            break
    return out, shape


@st.cache_data(ttl=3600, show_spinner=False)
def expiry(token, today):
    dates = get("market-data/1.0/watchlist/expiries", token, exchange="mcx_fo", underlying=UNDERLYING, instrument_type="option").get("expiries") or []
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
            body = get("market-data/1.0/watchlist/option-chain", token, exchange="mcx_fo", underlying=UNDERLYING, expiry=day,
                       instrument_type="option", count=count)
        except KotakError as e:
            seen.append(f"{count}: {str(e)[-12:]}")
            continue
        d = body.get("data") or body
        calls, puts, info = d.get("call") or [], d.get("put") or [], d.get("common_data") or {}
        if not calls and not puts:
            seen.append(f"{count}: empty, {'/'.join(sorted(map(str, d)))[:60]}")
            continue

        def add(rows, *names):
            found = [v for r in rows if (v := number(r.get("openInterest") or r.get("oi") or {}, *names)) is not None]
            return sum(found) if found else None

        out = {"calls": len(calls), "puts": len(puts), "symbol": info.get("unlSymbol"), "lot": info.get("mktLot"),
               "t": time.time(), "call": add(calls, "current", "cur"), "put": add(puts, "current", "cur"),
               "call_chg": add(calls, "change", "chg"), "put_chg": add(puts, "change", "chg")}
        if out["call"] or out["put"]:
            return out
        # The chain lists MCX strikes without their open interest, so read it strike by strike.
        names = [[str((r.get("instrument") or r.get("inst") or {}).get("neoSymbol") or "") for r in x] for x in (calls, puts)]
        oi, shape = quote_oi(token, [n for x in names for n in x if n])
        got = [[oi[n.split("|")[-1]] for n in x if n.split("|")[-1] in oi] for x in names]
        if not sum(map(sum, got)):
            raise KotakError(f"no open interest sent. Chain fields: {keys(calls[0].get('openInterest'))}. "
                             f"Quote fields: {shape}. Strikes answered: {len(oi)}")
        # yesterday's figures, if the chain has them, give the change
        old = [add(calls, "previous", "prev"), add(puts, "previous", "prev")]
        return out | {"call": sum(got[0]), "put": sum(got[1]), "calls": len(got[0]), "puts": len(got[1]),
                      "call_chg": sum(got[0]) - old[0] if old[0] else None,
                      "put_chg": sum(got[1]) - old[1] if old[1] else None}
    raise KotakError(f"option chain for {day}: " + "; ".join(seen))


def rows_of(body):
    x = body if isinstance(body, list) else body.get("data") or body.get("message") or []
    return x if isinstance(x, list) else []


@st.cache_data(ttl=1800, show_spinner=False)
def contracts(token):
    """{exchange token: (symbol, expiry, yesterday's open interest or None)} for every month of the future."""
    body = get("market-data/1.0/watchlist/option-chain", token, exchange="mcx_fo", underlying=UNDERLYING, instrument_type="fut")
    d = body.get("data") or body
    out = {}

    def walk(x, prev=None):  # Kotak's field names differ from its documentation, so look for any futures entry
        if isinstance(x, list):
            for y in x:
                walk(y, prev)
        elif isinstance(x, dict):
            prev = number(x.get("oi") if isinstance(x.get("oi"), dict) else x.get("openInterest") if isinstance(
                x.get("openInterest"), dict) else {}, "prev", "previous") or prev
            name = next((str(v) for k, v in x.items() if k.lower().replace("_", "") == "neosymbol" and "|" in str(v)), "")
            if name:
                out[name.split("|")[-1]] = (str(x.get("symbol") or ""), str(x.get("expiryDt") or x.get("expiry") or ""), prev)
            for y in x.values():
                walk(y, prev)

    found = {k: d.get(k) for k in ("fut", "future", "future_contracts") if d.get(k)}
    walk(list(found.values()))
    if not out:
        first = {k: v[0] if isinstance(v, list) else v for k, v in found.items()}
        inner = [f"{k}.{a}={keys(b)}" for k, v in first.items() if isinstance(v, dict) for a, b in v.items()]
        raise KotakError(f"no futures returned, fields: {keys(d)}; {'; '.join(inner)[:400] or first.keys()}")
    return out


@st.cache_data(ttl=9, show_spinner=False)
def futures(token):
    """One row per month with live price, volume and open interest, most traded first."""
    months = contracts(token)
    body = get(f"script-details/1.0/quotes/neosymbol/{','.join('mcx_fo|' + t for t in months)}/all", token)
    out = []
    for q in rows_of(body):
        m = months.get(str(q.get("exchange_token") or q.get("instrument_token")))
        price, oi = number(q, "ltp"), number(q, "open_int", "open_interest", "openInterest", "oi")
        if m and price and oi is not None:
            out.append({"symbol": m[0] or str(q.get("display_symbol") or "CRUDEOIL future"), "expiry": m[1], "price": price, "pct": number(q, "per_change"), "oi": oi, "prev": m[2],
                        "volume": number(q, "last_volume", "volume") or 0, "traded": number(q, "lstup_time") or 0})
    if not out:
        raise KotakError(f"no futures prices sent, fields: {keys(rows_of(body)[0]) if rows_of(body) else keys(body)}")
    return sorted(out, key=lambda x: -x["volume"]), time.time()


def unlocked():
    if st.session_state.get("mcx_ok"):
        return True
    s, pin = state(), secret("MCX_PIN")
    if time.time() < s["locked_until"]:
        st.info("Too many wrong PINs. Try again in 10 minutes.")
        return False
    typed = st.text_input("Enter PIN to see the figures", type="password", key="mcx_pin", max_chars=20, width=280)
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


def clock(t):
    return f"{datetime.fromtimestamp(t, IST):%H:%M:%S}"


def attempt(work):
    """(result, None) or (None, a warning that is safe to show)."""
    try:
        return work(), None
    except KotakError as e:
        return None, f"Kotak data not available right now ({e})."
    except Exception as e:
        return None, f"Kotak data not available right now ({type(e).__name__})."


def show_futures(rows):
    top = rows[0]
    gap = top["oi"] - top["prev"] if top["prev"] else None
    with st.container(horizontal=True, gap="large"):
        st.metric(f"Price, {top['symbol']}", f"₹{top['price']:,.0f}", None if top["pct"] is None else f"{top['pct']:+.2f}% today",
                  width="content")
        st.metric("Open interest", f"{top['oi']:,.0f}", None if gap is None else f"{gap:+,.0f} today", width="content")
        st.metric("Volume today", f"{top['volume']:,.0f}", width="content")
    df = pd.DataFrame([{"Contract": x["symbol"], "Expiry": x["expiry"], "Price": f"₹{x['price']:,.0f}",
                        "Change today": "n/a" if x["pct"] is None else f"{x['pct']:+.2f}%",
                        "Open interest": f"{x['oi']:,.0f}", "Volume today": f"{x['volume']:,.0f}"} for x in rows])
    st.dataframe(df, hide_index=True, width="stretch")


def show_options(d):
    with st.container(horizontal=True, gap="large"):
        st.metric("Total call OI", f"{d['call']:,.0f}", None if d["call_chg"] is None else f"{d['call_chg']:+,.0f} today",
                  width="content")
        st.metric("Total put OI", f"{d['put']:,.0f}", None if d["put_chg"] is None else f"{d['put_chg']:+,.0f} today",
                  width="content")
        st.metric("Put / call ratio", f"{d['put'] / d['call']:.2f}" if d["call"] else "n/a", width="content")


@st.fragment(run_every=10)
def section():
    token = secret("KOTAK_TOKEN")
    if not token or not secret("MCX_PIN"):
        return  # not set up: show nothing
    st.header("MCX crude oil futures, live")
    fut, problem = attempt(lambda: futures(token))
    is_open = unlocked()
    if problem:
        st.warning(problem)
    else:
        rows, read = fut
        if is_open:
            show_futures(rows)
        st.caption(f"{len(rows)} contract months, most traded today first: {rows[0]['symbol']}. Price in rupees per barrel, open "
                   f"interest and volume as sent by Kotak. Last trade {clock(rows[0]['traded']) if rows[0]['traded'] else 'n/a'}, "
                   f"read {clock(read)} IST, refreshes every 10 seconds while MCX is open.")
    st.header("MCX crude oil options")
    opt, problem = attempt(lambda: (day := expiry(token, f"{datetime.now(IST):%Y-%m-%d}"), totals(token, day)))
    if problem:
        st.warning(problem)
        return
    day, d = opt
    if is_open:
        show_options(d)
    st.caption(f"{d['symbol']} options, expiry {datetime.strptime(day, '%Y-%m-%d'):%d %b %Y}, {d['calls']} call and "
               f"{d['puts']} put strikes added up (lot {d['lot']}). From Kotak Neo, read {clock(d['t'])} IST, refreshes every minute.")
