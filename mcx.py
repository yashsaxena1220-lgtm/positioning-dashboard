"""MCX gold, silver and crude oil: live futures price and open interest, and crude option totals, from Kotak, behind a PIN."""
import hmac
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

import chart

IST = timezone(timedelta(hours=5, minutes=30))
# The account's own server is only known after a full login, which is not used here, so each is tried once.
HOSTS = [f"https://{h}.kotaksecurities.com" for h in ("mis", "cis", "e21", "e22", "e41", "e43")]
UNDERLYING = "CRUDEOIL"  # for the option totals
FUTURES = {"GOLD": ("gold", "10 grams", "1 kg"), "SILVER": ("silver", "kg", "30 kg"),  # name, price is per, one lot is
           "CRUDEOIL": ("crude oil", "barrel", "100 barrels")}
TRIES, LOCK = 8, 600  # wrong PINs allowed, seconds locked after that
KEEP = 10 * 86400  # seconds of futures readings kept for the graph
SAVED = os.path.join(tempfile.gettempdir(), "mcx_futures.json")  # on the app's own server, not public
BARS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}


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


def expiry_of(symbol, given):
    m = re.search(r"(\d{2})([A-Z]{3})(\d{2})FUT", symbol)
    return given or (f"{m[1]} {m[2].title()} 20{m[3]}" if m else "")


def read_contracts(token, name):
    """({exchange token: (symbol, expiry, yesterday's open interest in lots or None)}, possible units in a lot)."""
    body = get("market-data/1.0/watchlist/option-chain", token, exchange="mcx_fo", underlying=name, instrument_type="fut")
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
    return ({k: (a, expiry_of(a, b), p) for k, (a, b, p) in out.items()},
            [number(d.get("common_data") or {}, k) or 1 for k in ("mktLot", "multiplier")])


def units_per_lot(rows, sizes):
    """Kotak sends today's open interest in units but yesterday's in lots. Comparing the two tells which lot size applies."""
    a, b = sizes
    now, before = (sum(x[k] for x in rows if x["prev"]) for k in ("oi", "prev"))
    if now and before:
        return min({1, a, b, a * b}, key=lambda u: abs(math.log(now / before / u)))
    return a if all(x["oi"] % a == 0 and x["volume"] % a == 0 for x in rows) else 1


class Recorder:
    """Reads every future in one request each 10 seconds. Kotak has no MCX history, so minutes are kept here for the graph."""

    def __init__(self, token):
        self.token, self.lock, self.polling = token, threading.Lock(), threading.Lock()
        self.data, self.latest, self.problem, self.known, self.saved = {}, {}, {}, {}, 0
        try:
            with open(SAVED) as f:  # {contract: {minute: [open, high, low, close, open interest]}}
                self.data = {k: {int(t): v if len(v) == 5 else [v[0]] * 4 + [v[1]] for t, v in x.items()}
                             for k, x in json.load(f).items()}
        except (OSError, ValueError, AttributeError, TypeError, IndexError):
            pass
        threading.Thread(target=self.run, daemon=True).start()

    def poll(self):
        """True while the market is trading."""
        with self.polling:
            for name in FUTURES:
                if time.time() > self.known.get(name, (0,))[0]:
                    try:
                        self.known[name] = (time.time() + 1800, *read_contracts(self.token, name))
                    except KotakError as e:
                        self.problem[name] = str(e)
                        self.known[name] = (time.time() + 60, *self.known.get(name, (0, {}, [1, 1]))[1:])
            wanted = [t for _, months, _ in self.known.values() for t in months]
            if not wanted:
                return False
            body = get(f"script-details/1.0/quotes/neosymbol/{','.join('mcx_fo|' + t for t in wanted)}/all", self.token)
            quotes, read, trading = {str(q.get("exchange_token") or q.get("instrument_token")): q for q in rows_of(body)}, time.time(), False
            for name, (_, months, sizes) in self.known.items():
                rows = []
                for key, (symbol, expires, prev) in months.items():
                    q = quotes.get(key) or {}
                    price, oi = number(q, "ltp"), number(q, "open_int", "open_interest", "openInterest", "oi")
                    if price and oi is not None:
                        rows.append({"key": key, "symbol": symbol or str(q.get("display_symbol") or f"{name} future"), "expiry": expires,
                                     "price": price, "pct": number(q, "per_change"), "oi": oi, "prev": prev,
                                     "volume": number(q, "last_volume", "volume") or 0, "traded": number(q, "lstup_time") or 0})
                if not rows:
                    if months:
                        self.problem[name] = f"no futures prices sent, fields: {keys(next(iter(quotes.values()), body))}"
                    continue
                unit = units_per_lot(rows, sizes)
                for x in rows:
                    x["oi"], x["volume"] = x["oi"] / unit, x["volume"] / unit
                rows.sort(key=lambda x: -x["volume"])
                self.latest[name] = (rows, read, unit)
                if read - max(x["traded"] for x in rows) < 900:  # nothing is recorded while the market is shut
                    trading = True
                    self.add(rows[:2], read)
            return trading

    def add(self, rows, read):
        minute = int(read // 60 * 60)
        with self.lock:
            for x in rows:
                p, bars = x["price"], self.data.setdefault(x["key"], {})
                o, h, l = bars[minute][:3] if minute in bars else (p, p, p)
                bars[minute] = [o, max(h, p), min(l, p), p, x["oi"]]

    def run(self):
        while True:
            try:
                wait = 10 if self.poll() else 120
                if time.time() - self.saved > 60:
                    self.save()
            except Exception as e:
                wait = 30  # Kotak unreachable: try again
                for name in FUTURES:
                    self.problem[name] = str(e) if isinstance(e, KotakError) else type(e).__name__
            time.sleep(wait)

    def current(self, name):
        """(rows with the most traded month first, time read, units in a lot)."""
        if name not in self.latest:
            self.poll()
        if name not in self.latest or time.time() - self.latest[name][1] > 300:  # shut markets are still read every 2 minutes
            raise KotakError(self.problem.get(name, "no data yet"))
        return self.latest[name]

    def save(self):
        with self.lock:
            old = time.time() - KEEP
            self.data = {k: y for k, x in self.data.items() if (y := {t: v for t, v in x.items() if t >= old})}
            text = json.dumps(self.data)
        with open(SAVED + ".new", "w") as f:
            f.write(text)
        os.replace(SAVED + ".new", SAVED)
        self.saved = time.time()

    def first(self, key):
        with self.lock:
            return min(self.data.get(key) or [0])

    def bars(self, key, seconds):
        with self.lock:
            x = sorted(self.data.get(key, {}).items())
        out = {}
        for t, (o, h, l, c, oi) in x:
            b = out.setdefault(t // seconds * seconds, [o, h, l, c, oi])
            b[1:] = [max(b[1], h), min(b[2], l), c, oi]
        df = pd.DataFrame([(t, *v) for t, v in out.items()], columns=["t", "Open", "High", "Low", "Price", "OI"])
        df["Change"] = df["OI"].diff()
        return df.tail(1000).reset_index(drop=True)


@st.cache_resource(show_spinner=False)
def start(token):
    return Recorder(token)


def recorder():
    token = secret("KOTAK_TOKEN")
    return start(token) if token and secret("MCX_PIN") else None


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


def meaning(price, oi):
    if not price or not oi:
        return "No clear signal yet: price or open interest is unchanged."
    return {(True, True): "Price up, OI up: new long positions are being added.",
            (True, False): "Price up, OI down: shorts are closing.",
            (False, True): "Price down, OI up: new short positions are being added.",
            (False, False): "Price down, OI down: longs are closing."}[price > 0, oi > 0]


def show_graph(top):
    with st.container(horizontal=True, gap="large"):
        bar = st.segmented_control("Graph period", list(BARS), default="1m", key="mcx_bar", width="content") or "1m"
        candles = st.segmented_control("Price as", ["Line", "Candles"], default="Line", key="mcx_kind", width="content") == "Candles"
    df = recorder().bars(top["key"], BARS[bar])
    if len(df) < 2:
        st.info("The graph starts from now, because Kotak has no past MCX open interest. It needs two readings: "
                f"about {'a minute' if bar == '1m' else bar}.")
        return
    a, b = df.iloc[0], df.iloc[-1]
    try:
        dark = st.context.theme.type == "dark"
    except Exception:
        dark = False
    chart.show(df, "MCX price", 0, "", " lots", f"mcx_{top['key']}_{bar}", dark, cur="₹", whole=True, candles=candles)
    st.markdown(f"**{meaning(b['Price'] - a['Price'], b['OI'] - a['OI'])}** Over this graph: price "
                f"{(b['Price'] / a['Price'] - 1) * 100:+.2f}%, OI {b['OI'] - a['OI']:+,.0f} lots, since "
                f"{datetime.fromtimestamp(a['t'], IST):%d %b %H:%M}.")
    look = ("Blue line = open interest, right axis. Candles = price, left axis, built from a reading every 10 seconds, so very "
            "quick spikes can be missed." if candles else "Green area = open interest, right axis. Line = price, left axis.")
    st.caption(look + " Bars = change in open interest per period. "
               "Zoom: scroll over the chart or pinch. Move: drag. Reset: double-click. The sentence above is the usual textbook "
               "reading of price and OI, not advice.")


def show_futures(rows):
    top = rows[0]
    gap = top["oi"] - top["prev"] if top["prev"] else None
    with st.container(horizontal=True, gap="large"):
        st.metric(f"Price, {top['symbol']}", f"₹{top['price']:,.0f}", None if top["pct"] is None else f"{top['pct']:+.2f}% today",
                  width="content")
        st.metric("Open interest, lots", f"{top['oi']:,.0f}", None if gap is None else
                  f"{gap:+,.0f} ({gap / top['prev'] * 100:+.2f}%) today", width="content")
        st.metric("Volume today, lots", f"{top['volume']:,.0f}", width="content")
    show_graph(top)
    df = pd.DataFrame([{"Contract": x["symbol"], "Expiry": x["expiry"], "Price": f"₹{x['price']:,.0f}",
                        "Change today": "n/a" if x["pct"] is None else f"{x['pct']:+.2f}%",
                        "Open interest, lots": f"{x['oi']:,.0f}", "Volume today, lots": f"{x['volume']:,.0f}"} for x in rows])
    st.dataframe(df, hide_index=True, width="stretch")


def show_options(d):
    with st.container(horizontal=True, gap="large"):
        st.metric("Total call OI", f"{d['call']:,.0f}", None if d["call_chg"] is None else f"{d['call_chg']:+,.0f} today",
                  width="content")
        st.metric("Total put OI", f"{d['put']:,.0f}", None if d["put_chg"] is None else f"{d['put_chg']:+,.0f} today",
                  width="content")
        st.metric("Put / call ratio", f"{d['put'] / d['call']:.2f}" if d["call"] else "n/a", width="content")


@st.fragment(run_every=10)
def section(name, options=False):
    token, rec = secret("KOTAK_TOKEN"), recorder()
    if not rec:
        return  # not set up: show nothing
    title, per, lot = FUTURES[name]
    st.header(f"MCX {title} futures, live")
    fut, problem = attempt(lambda: rec.current(name))
    is_open = unlocked()
    if problem:
        st.warning(problem)
    else:
        rows, read, unit = fut
        if is_open:
            show_futures(rows)
        start_at = rec.first(rows[0]["key"])
        st.caption(f"{len(rows)} contract months, most traded today first: {rows[0]['symbol']}. Price in rupees per {per}, open "
                   f"interest and volume in lots of {lot}, from Kotak (its figures divided by {unit:g}). Last trade "
                   f"{clock(rows[0]['traded']) if rows[0]['traded'] else 'n/a'}, read {clock(read)} IST, refreshes every 10 seconds "
                   f"while MCX is open. Graph history: {f'since {datetime.fromtimestamp(start_at, IST):%d %b %H:%M}' if start_at else 'none yet'}.")
    if not options:
        return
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
