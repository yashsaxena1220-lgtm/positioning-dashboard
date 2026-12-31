"""MCX gold, silver and crude oil and NSE Nifty: live futures price and open interest, and crude option totals, from Kotak, behind a PIN."""
import hmac
import io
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
FUTURES = {"GOLD": ("gold", "10 grams", "1 kg"), "SILVER": ("silver", "kg", "30 kg"),  # name, price is per, one lot is
           "CRUDEOIL": ("crude oil", "barrel", "100 barrels"), "NIFTY": ("Nifty", "", "")}
SEGMENTS = {"mcx_fo": ("GOLD", "SILVER", "CRUDEOIL"), "nse_fo": ("NIFTY",)}
SEGMENT = {name: seg for seg, names in SEGMENTS.items() for name in names}
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
TRIES, LOCK = 8, 600  # wrong PINs allowed, seconds locked after that
KEEP = 10 * 86400  # seconds of futures readings kept for the graph
SAVED = os.path.join(tempfile.gettempdir(), "mcx_futures.json")  # on the app's own server, not public
BARS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
NIFTY_BARS = BARS | {"4h": 14400, "1d": 86400}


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


def get(path, token, literal=True, **params):
    """GET from the first Kotak server that answers. The path keeps its | and , as they are, as Kotak expects."""
    s, seen, label = state(), [], path.split("/")[-1]
    for host in [s["host"]] if s["host"] else HOSTS:
        name = host.split("//")[1].split(".")[0]
        try:
            with requests.Session() as web:
                req = web.prepare_request(requests.Request("GET", f"{host}/", params=params, headers={
                    "Authorization": token, "Content-Type": "application/x-www-form-urlencoded"}))
                req.url = req.url.replace(f"{host}/", f"{host}/{path}", 1)
                req.url = req.url.replace("%7C", "|") if literal else req.url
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
def expiry(token, today, name="CRUDEOIL"):
    """The next option expiry; for Nifty, which also has weekly ones, the monthly expiry of that month."""
    dates = get("market-data/1.0/watchlist/expiries", token, exchange=SEGMENT[name], underlying=name, instrument_type="option").get("expiries") or []
    dates = sorted(d for d in dates if d >= today)
    if not dates:
        raise KotakError("no upcoming expiry returned")
    return max(d for d in dates if d[:7] == dates[0][:7]) if name == "NIFTY" else dates[0]


@st.cache_data(ttl=55, show_spinner=False)
def totals(token, day, name="CRUDEOIL"):
    """Sum of every strike. Kotak returns nothing if asked for too many, so this steps down until it answers."""
    seen = []
    for count in (500, 400, 300, 200, 150, 100, 80, 60, 40):
        try:
            body = get("market-data/1.0/watchlist/option-chain", token, exchange=SEGMENT[name], underlying=name, expiry=day,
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


def read_sheet(kind, since=0):
    """Readings saved every 5 minutes in the private Google Sheet: t, id, px, oi. Errors never show the link or its key."""
    try:
        r = requests.get(secret("SHEET_URL"), params={"key": secret("SHEET_KEY"), "set": kind, "since": int(since)}, timeout=40)
    except requests.RequestException as e:
        raise KotakError(f"Google Sheet: {type(e).__name__}")
    if not r.text.startswith("t,id,px,oi"):
        raise KotakError("Google Sheet: wrong SHEET_KEY" if r.text.strip() == "denied" else
                         f"Google Sheet: not the readings page ({r.status_code}). Check SHEET_URL and that access is set to Anyone")
    return pd.read_csv(io.StringIO(r.text), dtype={"id": str})


def rows_of(body):
    x = body if isinstance(body, list) else body.get("data") or body.get("message") or []
    return x if isinstance(x, list) else []


def expiry_of(symbol, given):
    """(text to show, sort key as yyyy-mm-dd; the day is 99 when only the month is known)."""
    for form in ("%d-%b-%Y", "%Y-%m-%d", "%d%b%Y", "%d %b %Y"):
        try:
            d = datetime.strptime(given[:11].strip().title(), form)
            return f"{d:%d %b %Y}", f"{d:%Y-%m-%d}"
        except ValueError:
            pass
    if m := re.search(r"(\d{2})(" + "|".join(MONTHS) + r")(\d{2})FUT", symbol):  # GOLD05FEB27FUT
        return f"{m[1]} {m[2].title()} 20{m[3]}", f"20{m[3]}-{MONTHS.index(m[2]) + 1:02d}-{m[1]}"
    if m := re.search(r"(\d{2})(" + "|".join(MONTHS) + r")FUT", symbol):  # NIFTY26DECFUT
        return f"{m[2].title()} 20{m[1]}", f"20{m[1]}-{MONTHS.index(m[2]) + 1:02d}-99"
    return given, given


def read_contracts(token, name):
    """({exchange token: (symbol, expiry, sort key, yesterday's open interest or None, the chain's own latest or None)}, possible units in a lot)."""
    body = get("market-data/1.0/watchlist/option-chain", token, exchange=SEGMENT[name], underlying=name, instrument_type="fut")
    d = body.get("data") or body
    out = {}

    def walk(x, prev=None, cur=None):  # Kotak's field names differ from its documentation, so look for any futures entry
        if isinstance(x, list):
            for y in x:
                walk(y, prev, cur)
        elif isinstance(x, dict):
            oi = next((x[k] for k in ("oi", "openInterest") if isinstance(x.get(k), dict)), {})
            prev, cur = number(oi, "prev", "previous") or prev, number(oi, "cur", "current") or cur
            name = next((str(v) for k, v in x.items() if k.lower().replace("_", "") == "neosymbol" and "|" in str(v)), "")
            if name:
                out[name.split("|")[-1]] = (str(x.get("symbol") or ""), next((str(v) for k, v in x.items() if "expir" in k.lower() and v), ""), prev, cur)
            for y in x.values():
                walk(y, prev, cur)

    found = {k: d.get(k) for k in ("fut", "future", "future_contracts") if d.get(k)}
    walk(list(found.values()))
    if not out:
        first = {k: v[0] if isinstance(v, list) else v for k, v in found.items()}
        inner = [f"{k}.{a}={keys(b)}" for k, v in first.items() if isinstance(v, dict) for a, b in v.items()]
        raise KotakError(f"no futures returned, fields: {keys(d)}; {'; '.join(inner)[:400] or first.keys()}")
    return ({k: (a, *expiry_of(a, b), p, c) for k, (a, b, p, c) in out.items()},
            [number(d.get("common_data") or {}, k) or 1 for k in ("mktLot", "multiplier")])


def to_lots(name, rows, sizes):
    """Turns open interest and volume into lots, in place. Returns how many units of Kotak's figures make a lot."""
    a, b = sizes
    now, before = (sum(x[k] for x in rows if x["prev"]) for k in ("oi", "prev"))
    if SEGMENT[name] == "nse_fo":  # NSE counts in units, both today and yesterday
        unit = a if all(x["oi"] % a == 0 for x in rows) else 1
        if now and before and abs(math.log(now / before)) < abs(math.log(now / unit / before)):
            for x in rows:
                x["prev"] = x["prev"] and x["prev"] / unit
    elif now and before:  # MCX: today in units but yesterday in lots, so comparing the two tells which lot size applies
        unit = min({1, a, b, a * b}, key=lambda u: abs(math.log(now / before / u)))
    else:
        unit = a if all(x["oi"] % a == 0 and x["volume"] % a == 0 for x in rows) else 1
    for x in rows:
        x["oi"], x["volume"] = x["oi"] / unit, x["volume"] / unit
    return unit


@st.cache_data(ttl=600, show_spinner=False)
def past(token, key):
    """({minute: [open, high, low, close, open interest or None]}, problem) for the last 4 weeks of an NSE future."""
    today = datetime.now(IST)
    try:
        body = get("market-data/1.0/historical/details", token, neosymbol=f"nse_fo|{key}", interval="1min",
                   fromdate=f"{today - timedelta(days=28):%Y-%m-%d}", todate=f"{today:%Y-%m-%d}")
        rows = (body.get("data") or {}).get("candles") or []
        out = {int(datetime.fromisoformat(x[0]).timestamp()) // 60 * 60:
               [*map(float, x[1:5]), float(x[6]) if len(x) > 6 and x[6] else None] for x in rows}
        return out, "" if out else f"no candles, fields: {keys(body)}"
    except KotakError as e:
        return {}, str(e)
    except Exception as e:
        return {}, type(e).__name__


class Recorder:
    """Reads the futures of each exchange in one request every 10 seconds. Kotak has no MCX history, so minutes are kept here."""

    def __init__(self, token):
        self.token, self.lock, self.polling = token, threading.Lock(), threading.Lock()
        self.data, self.latest, self.problem, self.known, self.saved = {}, {}, {}, {}, 0
        self.sheet, self.sheet_note, self.sheet_due = {}, "", 0  # {contract: {minute: (price, open interest as Kotak sends it)}}
        try:
            with open(SAVED) as f:  # {contract: {minute: [open, high, low, close, open interest]}}
                self.data = {k: {int(t): v if len(v) == 5 else [v[0]] * 4 + [v[1]] for t, v in x.items()}
                             for k, x in json.load(f).items()}
        except (OSError, ValueError, AttributeError, TypeError, IndexError):
            pass
        threading.Thread(target=self.run, daemon=True).start()

    def poll(self, seg):
        """True while the exchange is trading."""
        with self.polling:
            for name in SEGMENTS[seg]:
                if time.time() > self.known.get(name, (0,))[0]:
                    try:
                        self.known[name] = (time.time() + 1800, *read_contracts(self.token, name))
                    except KotakError as e:
                        self.problem[name] = str(e)
                        self.known[name] = (time.time() + 60, *self.known.get(name, (0, {}, [1, 1]))[1:])
            wanted = [t for name in SEGMENTS[seg] for t in self.known[name][1]]
            if not wanted:
                return False
            body = get(f"script-details/1.0/quotes/neosymbol/{','.join(f'{seg}|{t}' for t in wanted)}/all", self.token)
            quotes, read, trading = {str(q.get("exchange_token") or q.get("instrument_token")): q for q in rows_of(body)}, time.time(), False
            for name in SEGMENTS[seg]:
                rows, (_, months, sizes) = [], self.known[name]
                for key, (symbol, expires, order, prev, cur) in months.items():
                    q = quotes.get(key) or {}
                    price, oi = number(q, "ltp"), number(q, "open_int", "open_interest", "openInterest", "oi")
                    if price and oi is not None and order >= f"{datetime.now(IST):%Y-%m-%d}":
                        rows.append({"key": key, "symbol": symbol or str(q.get("display_symbol") or f"{name} future"), "expiry": expires, "order": order,
                                     "price": price, "pct": number(q, "per_change"), "oi": oi, "prev": prev, "cur": cur,
                                     "volume": number(q, "last_volume", "volume") or 0, "traded": number(q, "lstup_time") or 0})
                if not rows:
                    if months:
                        self.problem[name] = f"no futures prices sent, fields: {keys(next(iter(quotes.values()), body))}"
                    continue
                live = any(x["oi"] for x in rows)
                if not live:  # outside trading days Kotak sends no open interest, so use the last session's, never a false 0
                    which = "cur" if any(x["cur"] for x in rows) else "prev"
                    for x in rows:
                        x["oi"], x["prev"] = x[which] or 0, None
                    if not any(x["oi"] for x in rows):
                        self.problem[name] = "no open interest sent while the market is shut"
                        continue
                rows = [x for x in rows if x["oi"] or x["volume"]]
                unit = to_lots(name, rows, sizes) if live or SEGMENT[name] == "nse_fo" else 1  # MCX sends the last session's in lots
                for x in rows:
                    x["live"] = live
                rows.sort(key=lambda x: (x["order"],) if name == "NIFTY" else (-x["volume"], -x["oi"]))  # Nifty: current month first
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
        due = dict.fromkeys(SEGMENTS, 0)
        while True:
            for seg, names in SEGMENTS.items():
                if time.time() < due[seg]:
                    continue
                began = time.time()
                try:
                    due[seg] = began + (10 if self.poll(seg) else 120)
                except Exception as e:
                    due[seg] = began + 30  # Kotak unreachable: try again
                    for name in names:
                        self.problem[name] = str(e) if isinstance(e, KotakError) else type(e).__name__
            if secret("SHEET_URL") and time.time() > self.sheet_due:
                self.pull()
            try:
                if time.time() - self.saved > 60:
                    self.save()
            except OSError:
                pass
            time.sleep(1)

    def pull(self):
        """Fetches the readings the Google Sheet has saved since the last look."""
        self.sheet_due = time.time() + 300
        newest = max((max(x) for x in self.sheet.values()), default=0)
        try:
            for x in read_sheet("kotak", newest and newest - 600).itertuples():
                self.sheet.setdefault(x.id, {})[int(x.t)] = (float(x.px), float(x.oi))
            old = time.time() - 30 * 86400
            self.sheet = {k: y for k, x in self.sheet.items() if (y := {t: v for t, v in x.items() if t >= old})}
            count = sum(map(len, self.sheet.values()))
            self.sheet_note = f"Google Sheet connected, {count:,} saved readings"
        except KotakError as e:
            self.sheet_note = str(e)
        except Exception as e:
            self.sheet_note = f"Google Sheet: {type(e).__name__}"

    def stored(self, name, top):
        """{minute: [open, high, low, close, open interest in lots]} from the Google Sheet for this contract."""
        x = self.sheet.get(top["key"]) or {}
        if not x or not top["oi"]:
            return {}
        a, b = self.known[name][2]  # Kotak's figures are in units or lots; the size nearest to today's tells which
        unit = min({1, a, b, a * b}, key=lambda u: abs(math.log(x[max(x)][1] / u / top["oi"])))
        return {t: [px, px, px, px, oi / unit] for t, (px, oi) in x.items()}

    def current(self, name):
        """(rows with the main month first, time read, units in a lot)."""
        if name not in self.latest:
            self.poll(SEGMENT[name])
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

    def bars(self, key, seconds, before=None, most=1000):
        """before: readings from Kotak's own history, replaced by the ones recorded here where both exist."""
        with self.lock:
            x = sorted({**(before or {}), **self.data.get(key, {})}.items())
        out = {}
        for t, (o, h, l, c, oi) in x:
            b = out.setdefault(t // seconds * seconds, [o, h, l, c, oi])
            b[1:] = [max(b[1], h), min(b[2], l), c, b[4] if oi is None else oi]
        df = pd.DataFrame([(t, *v) for t, v in out.items()], columns=["t", "Open", "High", "Low", "Price", "OI"])
        df["OI"] = pd.to_numeric(df["OI"])
        df["Change"] = df["OI"].diff()
        return (df.tail(most) if most else df).reset_index(drop=True)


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


@st.cache_data(ttl=3600, show_spinner=False)
def probe(token, key):
    """Google's servers can only send | as %7C, so check that Kotak accepts that before relying on it."""
    try:
        ok = bool(rows_of(get(f"script-details/1.0/quotes/neosymbol/mcx_fo%7C{key}/all", token, literal=False)))
    except KotakError as e:
        return f"Google Sheet not connected (link check failed: {e})"
    return f"Google Sheet not connected (link check {'passed' if ok else 'empty'})"


def shut(rows):
    return "" if rows[0]["live"] else "Market shut: open interest is from the last session. "


def nifty_past(top):
    """Kotak's own history for this contract, with open interest in lots."""
    seen, problem = past(secret("KOTAK_TOKEN"), top["key"])
    last = next((v[4] for _, v in sorted(seen.items(), reverse=True) if v[4]), None)
    unit = min({1, top["lot"]}, key=lambda u: abs(math.log(last / u / top["oi"]))) if last and top["oi"] else 1
    out = {t: [*v[:4], v[4] and v[4] / unit] for t, v in seen.items()}
    if out and not last:  # prices only: put the two closing figures Kotak does send at the end of their sessions
        days = {}
        for t in sorted(out):
            days[f"{datetime.fromtimestamp(t, IST):%Y-%m-%d}"] = t
        ends, now = sorted(days.items()), datetime.now(IST)
        if ends[-1][0] == f"{now:%Y-%m-%d}" and f"{now:%H:%M}" < "15:30":
            ends = ends[:-1] + [(ends[-1][0], None)]  # still trading: the live readings give today's
        for (_, t), oi in zip(reversed(ends), (top["oi"], top["prev"])):
            if t and oi:
                out[t][4] = oi
    return out, problem


def show_graph(top, before=None):
    with st.container(horizontal=True, gap="large"):
        bar = st.segmented_control("Graph period", list(BARS), default="1m", key="mcx_bar", width="content") or "1m"
        candles = st.segmented_control("Price as", ["Line", "Candles"], default="Line", key="mcx_kind", width="content") == "Candles"
    df = recorder().bars(top["key"], BARS[bar], before)
    if len(df) < 2:
        st.info("The graph starts from now, because Kotak sent no past data. It needs two readings: "
                f"about {'a minute' if bar == '1m' else bar}.")
        return
    draw(df, top, bar, candles, "MCX price", 0, "₹")


def draw(df, top, bar, candles, name, decimals, cur):
    both = df.dropna(subset=["OI"])
    try:
        dark = st.context.theme.type == "dark"
    except Exception:
        dark = False
    chart.show(df, name, decimals, "", " lots", f"mcx_{top['key']}_{bar}", dark, cur=cur, whole=True, candles=candles)
    if len(both) > 1:
        a, b = both.iloc[0], both.iloc[-1]
        st.markdown(f"**{meaning(b['Price'] - a['Price'], b['OI'] - a['OI'])}** Over this graph: price "
                    f"{(b['Price'] / a['Price'] - 1) * 100:+.2f}%, OI {b['OI'] - a['OI']:+,.0f} lots, since "
                    f"{datetime.fromtimestamp(a['t'], IST):%d %b %H:%M}.")
    look = ("Blue line = open interest, right axis. Candles = price, left axis, built from a reading every 10 seconds, so very "
            "quick spikes can be missed." if candles else "Green area = open interest, right axis. Line = price, left axis.")
    st.caption(look + " Bars = change in open interest per period. "
               "Zoom: scroll over the chart or pinch. Move: drag. Reset: double-click. The sentence above is the usual textbook "
               "reading of price and OI, not advice.")


def show_futures(rows, before=None):
    top = rows[0]
    gap = top["oi"] - top["prev"] if top["prev"] else None
    with st.container(horizontal=True, gap="large"):
        st.metric(f"Price, {top['symbol']}", f"₹{top['price']:,.0f}", None if top["pct"] is None else f"{top['pct']:+.2f}% today",
                  width="content")
        st.metric("Open interest, lots", f"{top['oi']:,.0f}", ("last session" if not top["live"] else None) if gap is None else
                  f"{gap:+,.0f} ({gap / top['prev'] * 100:+.2f}%) today", width="content", delta_color="normal" if top["live"] else "off",
                  delta_arrow="auto" if top["live"] else "off")
        st.metric("Volume today, lots", f"{top['volume']:,.0f}", width="content")
    show_graph(top, before)
    df = pd.DataFrame([{"Contract": x["symbol"], "Expiry": x["expiry"], "Price": f"₹{x['price']:,.0f}",
                        "Change today": "n/a" if x["pct"] is None else f"{x['pct']:+.2f}%",
                        "Open interest, lots": f"{x['oi']:,.0f}", "Volume today, lots": f"{x['volume']:,.0f}"} for x in rows])
    st.dataframe(df, hide_index=True, width="stretch")


def in_lots(d):
    """NSE sends option open interest in units, so turn it into lots."""
    lot = number(d, "lot") or 1
    if d["call"] % lot or d["put"] % lot:
        return d
    return d | {k: d[k] if d[k] is None else d[k] / lot for k in ("call", "put", "call_chg", "put_chg")}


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
        before = rec.stored(name, rows[0])
        if is_open:
            show_futures(rows, before)
        start_at = min([t for t in (rec.first(rows[0]["key"]), min(before, default=0)) if t], default=0)
        st.caption(f"{len(rows)} contract months, most traded today first: {rows[0]['symbol']}. Price in rupees per {per}, open "
                   f"interest and volume in lots of {lot}, from Kotak (its figures divided by {unit:g}). {shut(rows)}Last trade "
                   f"{clock(rows[0]['traded']) if rows[0]['traded'] else 'n/a'}, read {clock(read)} IST, refreshes every 10 seconds "
                   f"while MCX is open. Graph history: {f'since {datetime.fromtimestamp(start_at, IST):%d %b %H:%M}' if start_at else 'none yet'}. {rec.sheet_note or probe(token, rows[0]['key'])}.")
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


def show_nifty(rows, before):
    top = rows[0]
    up = (top["pct"] or 0) >= 0
    gap = top["oi"] - top["prev"] if top["prev"] else None
    st.html(f"<div style='font-size:1.3rem;font-weight:600'>Nifty future, {top['expiry']}</div>"
            f"<div style='display:flex;flex-wrap:wrap;align-items:baseline;column-gap:22px;line-height:1.15'>"
            f"<span style='font-size:clamp(3.2rem,9vw,5.5rem);font-weight:700;font-variant-numeric:tabular-nums'>{top['price']:,.1f}</span>"
            + ("" if top["pct"] is None else f"<span style='font-size:1.8rem;font-weight:600;color:{'#0a9a22' if up else '#e04b4c'}'>"
               f"{'▲' if up else '▼'} {top['pct']:+.2f}% today</span>") + "</div>")
    tiles = st.container(horizontal=True, gap="large")
    with st.container(horizontal=True, gap="large"):
        bar = st.segmented_control("Period", list(NIFTY_BARS), default="15m", key="nifty_bar", width="content") or "15m"
        candles = st.segmented_control("Price as", ["Line", "Candles"], default="Line", key="mcx_kind", width="content") == "Candles"
    rec = recorder()
    df, minutes = rec.bars(top["key"], NIFTY_BARS[bar], before), rec.bars(top["key"], 60, before, None).dropna(subset=["OI"])
    both = df.dropna(subset=["OI"])

    def change(hours):
        """Percent and lots against the last reading at least that old, so over a night or weekend it uses the last close."""
        old = minutes[minutes["t"] <= time.time() - hours * 3600]
        if old.empty:
            return "n/a", None
        then = old["OI"].iloc[-1]
        return f"{(top['oi'] / then - 1) * 100:+.2f}%", f"{top['oi'] - then:+,.0f} lots"

    over = lambda x, k: "n/a" if len(x) < 2 else f"{(x[k].iloc[-1] / x[k].iloc[0] - 1) * 100:+.2f}%"
    with tiles:
        st.metric("Open interest, lots", f"{top['oi']:,.0f}", None if gap is None else f"{gap:+,.0f} ({gap / top['prev'] * 100:+.2f}%) on the day",
                  width="content")
        for hours in (4, 24):
            value, lots = change(hours)
            st.metric(f"OI change, {hours}h", value, lots, width="content")
        st.metric("Volume, lots", f"{top['volume']:,.0f}", width="content")
        st.metric("OI over the chart", over(both, "OI"), width="content")
        st.metric("Price over the chart", over(df, "Price"), width="content")
    if len(df) < 2:
        st.info("The graph needs two readings. It fills in while NSE is open.")
    else:
        draw(df, top, bar, candles, "Nifty future", 1, "")
    df = pd.DataFrame([{"Contract": x["symbol"], "Expiry": x["expiry"], "Price": f"{x['price']:,.1f}",
                        "Change today": "n/a" if x["pct"] is None else f"{x['pct']:+.2f}%",
                        "Open interest, lots": f"{x['oi']:,.0f}", "Volume today, lots": f"{x['volume']:,.0f}"} for x in rows])
    st.dataframe(df, hide_index=True, width="stretch")


@st.fragment(run_every=10)
def nifty_page():
    st.header("Nifty futures (NSE), current month")
    rec = recorder()
    if not rec:
        st.error("Add KOTAK_TOKEN and MCX_PIN in Streamlit secrets to load Nifty futures.")
        return
    fut, problem = attempt(lambda: rec.current("NIFTY"))
    is_open = unlocked()
    if problem:
        st.warning(problem)
        return
    rows, read, unit = fut
    top = rows[0] | {"lot": rec.known["NIFTY"][2][0]}
    before, trouble = nifty_past(top)
    for t, v in rec.stored("NIFTY", top).items():  # Kotak's own candles, with the open interest the sheet has saved
        before[t] = [*before[t][:4], v[4]] if t in before else v
    if is_open:
        show_nifty([top, *rows[1:]], before)
    with_oi = [t for t, v in before.items() if v[4]]
    source = (f"{len(before):,} past minutes from Kotak since {datetime.fromtimestamp(min(before), IST):%d %b %H:%M}, "
              + (f"{len(with_oi):,} of them with open interest" if len(with_oi) > 2 else "prices only. Kotak sends no past open interest, so the "
                 "line joins the last closing figures and fills in from live readings")
              if before else f"no past data from Kotak ({trouble})")
    traded = max(x["traded"] for x in rows)
    st.caption(f"{top['symbol']}, expiry {top['expiry']}; {len(rows)} contract months. It moves to the next month by itself after expiry. "
               f"Price in index points, open interest and volume in lots of {top['lot']:g}, from Kotak Neo. {shut(rows)}Last trade "
               f"{f'{datetime.fromtimestamp(traded, IST):%d %b %H:%M:%S}' if traded else 'n/a'}, read {clock(read)} IST, refreshes every "
               f"10 seconds while NSE is open (9:15 to 15:30). Graph: {source}. {rec.sheet_note or 'Google Sheet not connected'}.")
    st.header("Nifty options, monthly expiry")
    token = secret("KOTAK_TOKEN")
    opt, problem = attempt(lambda: (day := expiry(token, f"{datetime.now(IST):%Y-%m-%d}", "NIFTY"), in_lots(totals(token, day, "NIFTY"))))
    if problem:
        st.warning(problem)
    else:
        day, d = opt
        if is_open:
            show_options(d)
        st.caption(f"Nifty options, expiry {datetime.strptime(day, '%Y-%m-%d'):%d %b %Y}, {d['calls']} call and {d['puts']} put strikes "
                   f"added up, in lots of {d['lot']}. From Kotak Neo, read {clock(d['t'])} IST, refreshes every minute.")
    st.caption("Not investment advice.")
