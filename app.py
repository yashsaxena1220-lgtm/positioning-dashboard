"""
Positioning Dashboard: Gold, Silver, WTI, BTC, ETH
Biggest exchange per asset:
  Gold, Silver -> COMEX | WTI -> NYMEX (CME Group): daily OI + CFTC COT funds positioning
  Live perps (all 5) -> Coinalyze API, biggest exchange per asset (needs free COINALYZE_API_KEY in secrets)
  No key             -> BTC/ETH from Binance, OKX fallback
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

IST = timezone(timedelta(hours=5, minutes=30))
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}
CRYPTO = {"Gold": ("XAUUSDT", "XAU"), "Silver": ("XAGUSDT", "XAG"),
          "Bitcoin": ("BTCUSDT", "BTC"), "Ethereum": ("ETHUSDT", "ETH")}
COMMOD = {  # name: (CME product id, CFTC code)
    "Gold (COMEX GC)": (437, "088691"),
    "Silver (COMEX SI)": (458, "084691"),
    "WTI Crude (NYMEX CL)": (425, "067651"),
}

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


def get(url, **params):
    r = requests.get(url, params=params, headers=UA, timeout=12)
    r.raise_for_status()
    return r.json()


# ---------- Crypto: Binance, fallback OKX ----------
def crypto_binance(symbol):
    b = "https://fapi.binance.com"
    price = float(get(b + "/fapi/v1/ticker/price", symbol=symbol)["price"])
    oi = get(b + "/futures/data/openInterestHist", symbol=symbol, period="15m", limit=17)
    ls = get(b + "/futures/data/globalLongShortAccountRatio", symbol=symbol, period="15m", limit=17)
    df = pd.DataFrame({
        "time": pd.to_datetime([x["timestamp"] for x in oi], unit="ms", utc=True).tz_convert(IST),
        "oi_usd": [float(x["sumOpenInterestValue"]) for x in oi],
    })
    df["ls"] = [float(x["longShortRatio"]) for x in ls][: len(df)]
    last = ls[-1]
    return {
        "source": "Binance",
        "price": price,
        "long": float(last["longAccount"]) * 100,
        "short": float(last["shortAccount"]) * 100,
        "df": df,
    }


def crypto_okx(ccy):
    o = "https://www.okx.com/api/v5"
    price = float(get(o + "/market/ticker", instId=f"{ccy}-USDT-SWAP")["data"][0]["last"])
    ls = get(o + "/rubik/stat/contracts/long-short-account-ratio", ccy=ccy, period="5m")["data"]
    oi = get(o + "/rubik/stat/contracts/open-interest-volume", ccy=ccy, period="5m")["data"]
    ls, oi = ls[:49][::-1], oi[:49][::-1]  # 4h of 5-min points, oldest first
    n = min(len(ls), len(oi))
    df = pd.DataFrame({
        "time": pd.to_datetime([int(x[0]) for x in oi[-n:]], unit="ms", utc=True).tz_convert(IST),
        "oi_usd": [float(x[1]) for x in oi[-n:]],
        "ls": [float(x[1]) for x in ls[-n:]],
    })
    r = df["ls"].iloc[-1]
    return {"source": "OKX (fallback)", "price": price,
            "long": r / (1 + r) * 100, "short": 100 / (1 + r), "df": df}


@st.cache_data(ttl=240)
def crypto(symbol, ccy):
    try:
        return crypto_binance(symbol)
    except Exception:
        return crypto_okx(ccy)


# ---------- Coinalyze (optional, free API key): live perps for all 5 assets ----------
CA = "https://api.coinalyze.net/v1"
# name: base-asset candidates as Coinalyze lists them
PERPS = {
    "Gold": ["XAU", "PAXG", "XAUT"],
    "Silver": ["XAG"],
    "WTI Crude": ["CL", "WTI", "USOIL", "OIL"],
    "Bitcoin": ["BTC"],
    "Ethereum": ["ETH"],
}
EXCHANGE_PREF = ["Binance", "Bybit", "OKX"]  # biggest first


def ca_key():
    try:
        return st.secrets.get("COINALYZE_API_KEY")
    except Exception:
        return None


def ca_get(path, key, **params):
    r = requests.get(CA + path, params=params, headers={"api_key": key}, timeout=15)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=86400)
def ca_symbols(key):
    """Pick one perp per asset: USDT-margined, on the biggest exchange that lists it."""
    exchanges = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    markets = ca_get("/future-markets", key)
    picks = {}
    for name, bases in PERPS.items():
        cands = [m for m in markets
                 if m.get("is_perpetual") and m.get("base_asset", "").upper() in bases
                 and m.get("quote_asset", "").upper() in ("USDT", "USD")]
        def rank(m):
            ex = exchanges.get(m["exchange"], "")
            pos = next((i for i, p in enumerate(EXCHANGE_PREF) if p.lower() in ex.lower()), 99)
            return (pos, 0 if m.get("quote_asset", "").upper() == "USDT" else 1,
                    bases.index(m["base_asset"].upper()),
                    0 if m.get("has_long_short_ratio_data") else 1)
        if cands:
            best = sorted(cands, key=rank)[0]
            picks[name] = (best["symbol"], exchanges.get(best["exchange"], best["exchange"]))
    return picks


@st.cache_data(ttl=240)
def ca_live(key, symbols):
    now = int(datetime.now(timezone.utc).timestamp())
    p = dict(symbols=",".join(symbols), interval="15min", **{"from": now - 4 * 3600 - 900, "to": now})
    oi = {x["symbol"]: x["history"] for x in ca_get("/open-interest-history", key, convert_to_usd="true", **p)}
    ls = {x["symbol"]: x["history"] for x in ca_get("/long-short-ratio-history", key, **p)}
    return oi, ls


# ---------- Commodities: CME daily OI + CFTC COT ----------
@st.cache_data(ttl=3600)
def cme_oi(pid):
    for back in range(8):
        d = (datetime.now(timezone.utc) - timedelta(days=back)).strftime("%Y%m%d")
        try:
            t = get(f"https://www.cmegroup.com/CmeWS/mvc/Volume/Details/F/{pid}/{d}/P").get("totals") or {}
            if t.get("atClose"):
                return {"date": d, "oi": t["atClose"], "chg": t.get("change", "")}
        except Exception:
            continue
    return None


@st.cache_data(ttl=3600)
def cot(code):
    rows = get("https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
               cftc_contract_market_code=code,
               **{"$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 8})
    out = []
    for r in rows:
        L, S = float(r["m_money_positions_long_all"]), float(r["m_money_positions_short_all"])
        out.append({"date": r["report_date_as_yyyy_mm_dd"][:10], "total_oi": int(float(r["open_interest_all"])),
                    "funds_long": L, "funds_short": S, "ls": L / S if S else None, "net": L - S})
    return pd.DataFrame(out)


def usd(x):
    for u, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if x >= d:
            return f"${x/d:.2f}{u}"
    return f"${x:,.0f}"


# ---------- UI ----------
st.title("Positioning Dashboard")
st.caption("Live perps refresh every 5 min. COMEX/NYMEX open interest is daily, CFTC funds data weekly.")


def coinalyze_section(key):
    st.subheader("Live perps: OI + long/short, last 4 hours")
    st.caption(f"Source: Coinalyze · biggest exchange per asset · updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST")
    picks = ca_symbols(key)
    if not picks:
        st.warning("Coinalyze returned no matching markets.")
        return
    oi, ls = ca_live(key, tuple(sym for sym, _ in picks.values()))
    rows = []
    for name in PERPS:
        if name not in picks:
            rows.append({"Asset": name, "Exchange": "not listed"})
            continue
        sym, ex = picks[name]
        o, l = oi.get(sym, []), ls.get(sym, [])
        row = {"Asset": name, "Exchange": ex, "Contract": sym}
        if o:
            row["OI (USD)"] = usd(o[-1]["c"])
            row["OI 4h %"] = round((o[-1]["c"] / o[0]["c"] - 1) * 100, 2) if o[0]["c"] else None
        if l:
            row["Long %"] = round(l[-1]["l"], 1)
            row["Short %"] = round(l[-1]["s"], 1)
            row["L/S now"] = round(l[-1]["r"], 2)
            row["L/S 4h ago"] = round(l[0]["r"], 2)
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, width='stretch')
    with st.expander("4-hour charts"):
        for name, (sym, ex) in picks.items():
            o, l = oi.get(sym, []), ls.get(sym, [])
            if not o:
                continue
            df = pd.DataFrame({"time": pd.to_datetime([x["t"] for x in o], unit="s", utc=True).tz_convert(IST),
                               "OI (USD)": [x["c"] for x in o]}).set_index("time")
            st.markdown(f"**{name}** · {ex}")
            a, b = st.columns(2)
            a.line_chart(df, height=150)
            if l:
                lf = pd.DataFrame({"time": pd.to_datetime([x["t"] for x in l], unit="s", utc=True).tz_convert(IST),
                                   "L/S": [x["r"] for x in l]}).set_index("time")
                b.line_chart(lf, height=150)


@st.fragment(run_every=300)
def live_section():
    key = ca_key()
    if key:
        try:
            coinalyze_section(key)
            return
        except Exception as e:
            st.warning(f"Coinalyze failed ({e}). Showing Binance/OKX crypto instead.")
    crypto_section()


def crypto_section():
    st.subheader("Live long/short + OI, last 4 hours")
    st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST")
    items = list(CRYPTO.items())
    cols = [c for _ in range(0, len(items), 2) for c in st.columns(2)]
    for col, (name, (sym, ccy)) in zip(cols, items):
        with col:
            try:
                r = crypto(sym, ccy)
                df = r["df"]
                oi_chg = (df["oi_usd"].iloc[-1] / df["oi_usd"].iloc[0] - 1) * 100
                ls_now, ls_old = df["ls"].iloc[-1], df["ls"].iloc[0]
                st.markdown(f"**{name}** · {r['source']}")
                a, b, c = st.columns(3)
                a.metric("Price", f"{r['price']:,.2f}")
                b.metric("Open interest", usd(df["oi_usd"].iloc[-1]), f"{oi_chg:+.2f}% 4h")
                c.metric("L/S ratio", f"{ls_now:.2f}", f"{ls_now - ls_old:+.2f} 4h")
                st.progress(min(max(r["long"] / 100, 0.0), 1.0),
                            text=f"Long {r['long']:.1f}% · Short {r['short']:.1f}%")
                st.line_chart(df.set_index("time")[["oi_usd"]], height=160)
                st.line_chart(df.set_index("time")[["ls"]], height=160)
            except Exception as e:
                st.error(f"{name}: {e}")


live_section()

st.divider()
st.subheader("Reference: COMEX/NYMEX official data")
st.caption("Long/short for the last 4h is in the live section above. Below is the official exchange data, which only exists daily (CME OI) and weekly (CFTC funds positions).")
for name, (pid, code) in COMMOD.items():
    st.markdown(f"**{name}**")
    a, b, c, d = st.columns(4)
    o = None
    try:
        o = cme_oi(pid)
    except Exception:
        pass
    if o:
        a.metric("CME open interest", f"{int(o['oi']):,}" if str(o['oi']).isdigit() else o["oi"],
                 f"{o['chg']} day" if o["chg"] else None)
        a.caption(f"Trade date {o['date']}")
    else:
        a.metric("CME open interest", "n/a")
        a.caption("CME blocked the request")
    try:
        df = cot(code)
        cur, prev = df.iloc[0], df.iloc[1]
        b.metric("Funds long", f"{cur.funds_long:,.0f}", f"{cur.funds_long - prev.funds_long:+,.0f} wk")
        c.metric("Funds short", f"{cur.funds_short:,.0f}", f"{cur.funds_short - prev.funds_short:+,.0f} wk")
        d.metric("Funds L/S", f"{cur.ls:.2f}", f"{cur.ls - prev.ls:+.2f} wk")
        d.caption(f"COT as of {cur.date}")
        with st.expander("Last 8 COT reports"):
            st.dataframe(df, hide_index=True, width='stretch')
    except Exception as e:
        b.error(f"COT error: {e}")

st.caption("Data: Binance / OKX public APIs, CME Group, CFTC. Not investment advice.")
"""
Positioning Dashboard: Gold, Silver, WTI, BTC, ETH
Biggest exchange per asset:
  Gold, Silver -> COMEX | WTI -> NYMEX (CME Group): daily OI + CFTC COT funds positioning
  Live perps (all 5) -> Coinalyze API, biggest exchange per asset (needs free COINALYZE_API_KEY in secrets)
  No key             -> BTC/ETH from Binance, OKX fallback
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

IST = timezone(timedelta(hours=5, minutes=30))
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}
CRYPTO = {"Gold": ("XAUUSDT", "XAU"), "Silver": ("XAGUSDT", "XAG"),
          "Bitcoin": ("BTCUSDT", "BTC"), "Ethereum": ("ETHUSDT", "ETH")}
COMMOD = {  # name: (CME product id, CFTC code)
    "Gold (COMEX GC)": (437, "088691"),
    "Silver (COMEX SI)": (458, "084691"),
    "WTI Crude (NYMEX CL)": (425, "067651"),
}

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


def get(url, **params):
    r = requests.get(url, params=params, headers=UA, timeout=12)
    r.raise_for_status()
    return r.json()


# ---------- Crypto: Binance, fallback OKX ----------
def crypto_binance(symbol):
    b = "https://fapi.binance.com"
    price = float(get(b + "/fapi/v1/ticker/price", symbol=symbol)["price"])
    oi = get(b + "/futures/data/openInterestHist", symbol=symbol, period="15m", limit=17)
    ls = get(b + "/futures/data/globalLongShortAccountRatio", symbol=symbol, period="15m", limit=17)
    df = pd.DataFrame({
        "time": pd.to_datetime([x["timestamp"] for x in oi], unit="ms", utc=True).tz_convert(IST),
        "oi_usd": [float(x["sumOpenInterestValue"]) for x in oi],
    })
    df["ls"] = [float(x["longShortRatio"]) for x in ls][: len(df)]
    last = ls[-1]
    return {
        "source": "Binance",
        "price": price,
        "long": float(last["longAccount"]) * 100,
        "short": float(last["shortAccount"]) * 100,
        "df": df,
    }


def crypto_okx(ccy):
    o = "https://www.okx.com/api/v5"
    price = float(get(o + "/market/ticker", instId=f"{ccy}-USDT-SWAP")["data"][0]["last"])
    ls = get(o + "/rubik/stat/contracts/long-short-account-ratio", ccy=ccy, period="5m")["data"]
    oi = get(o + "/rubik/stat/contracts/open-interest-volume", ccy=ccy, period="5m")["data"]
    ls, oi = ls[:49][::-1], oi[:49][::-1]  # 4h of 5-min points, oldest first
    n = min(len(ls), len(oi))
    df = pd.DataFrame({
        "time": pd.to_datetime([int(x[0]) for x in oi[-n:]], unit="ms", utc=True).tz_convert(IST),
        "oi_usd": [float(x[1]) for x in oi[-n:]],
        "ls": [float(x[1]) for x in ls[-n:]],
    })
    r = df["ls"].iloc[-1]
    return {"source": "OKX (fallback)", "price": price,
            "long": r / (1 + r) * 100, "short": 100 / (1 + r), "df": df}


@st.cache_data(ttl=240)
def crypto(symbol, ccy):
    try:
        return crypto_binance(symbol)
    except Exception:
        return crypto_okx(ccy)


# ---------- Coinalyze (optional, free API key): live perps for all 5 assets ----------
CA = "https://api.coinalyze.net/v1"
# name: base-asset candidates as Coinalyze lists them
PERPS = {
    "Gold": ["XAU", "PAXG", "XAUT"],
    "Silver": ["XAG"],
    "WTI Crude": ["CL", "WTI", "USOIL", "OIL"],
    "Bitcoin": ["BTC"],
    "Ethereum": ["ETH"],
}
EXCHANGE_PREF = ["Binance", "Bybit", "OKX"]  # biggest first


def ca_key():
    try:
        return st.secrets.get("COINALYZE_API_KEY")
    except Exception:
        return None


def ca_get(path, key, **params):
    r = requests.get(CA + path, params=params, headers={"api_key": key}, timeout=15)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=86400)
def ca_symbols(key):
    """Pick one perp per asset: USDT-margined, on the biggest exchange that lists it."""
    exchanges = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    markets = ca_get("/future-markets", key)
    picks = {}
    for name, bases in PERPS.items():
        cands = [m for m in markets
                 if m.get("is_perpetual") and m.get("base_asset", "").upper() in bases
                 and m.get("quote_asset", "").upper() in ("USDT", "USD")]
        def rank(m):
            ex = exchanges.get(m["exchange"], "")
            pos = next((i for i, p in enumerate(EXCHANGE_PREF) if p.lower() in ex.lower()), 99)
            return (pos, bases.index(m["base_asset"].upper()),
                    0 if m.get("has_long_short_ratio_data") else 1)
        if cands:
            best = sorted(cands, key=rank)[0]
            picks[name] = (best["symbol"], exchanges.get(best["exchange"], best["exchange"]))
    return picks


@st.cache_data(ttl=240)
def ca_live(key, symbols):
    now = int(datetime.now(timezone.utc).timestamp())
    p = dict(symbols=",".join(symbols), interval="15min", **{"from": now - 4 * 3600 - 900, "to": now})
    oi = {x["symbol"]: x["history"] for x in ca_get("/open-interest-history", key, convert_to_usd="true", **p)}
    ls = {x["symbol"]: x["history"] for x in ca_get("/long-short-ratio-history", key, **p)}
    return oi, ls


# ---------- Commodities: CME daily OI + CFTC COT ----------
@st.cache_data(ttl=3600)
def cme_oi(pid):
    for back in range(8):
        d = (datetime.now(timezone.utc) - timedelta(days=back)).strftime("%Y%m%d")
        try:
            t = get(f"https://www.cmegroup.com/CmeWS/mvc/Volume/Details/F/{pid}/{d}/P").get("totals") or {}
            if t.get("atClose"):
                return {"date": d, "oi": t["atClose"], "chg": t.get("change", "")}
        except Exception:
            continue
    return None


@st.cache_data(ttl=3600)
def cot(code):
    rows = get("https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
               cftc_contract_market_code=code,
               **{"$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 8})
    out = []
    for r in rows:
        L, S = float(r["m_money_positions_long_all"]), float(r["m_money_positions_short_all"])
        out.append({"date": r["report_date_as_yyyy_mm_dd"][:10], "total_oi": int(float(r["open_interest_all"])),
                    "funds_long": L, "funds_short": S, "ls": L / S if S else None, "net": L - S})
    return pd.DataFrame(out)


def usd(x):
    for u, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if x >= d:
            return f"${x/d:.2f}{u}"
    return f"${x:,.0f}"


# ---------- UI ----------
st.title("Positioning Dashboard")
st.caption("Live perps refresh every 5 min. COMEX/NYMEX open interest is daily, CFTC funds data weekly.")


def coinalyze_section(key):
    st.subheader("Live perps: OI + long/short, last 4 hours")
    st.caption(f"Source: Coinalyze · biggest exchange per asset · updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST")
    picks = ca_symbols(key)
    if not picks:
        st.warning("Coinalyze returned no matching markets.")
        return
    oi, ls = ca_live(key, tuple(sym for sym, _ in picks.values()))
    rows = []
    for name in PERPS:
        if name not in picks:
            rows.append({"Asset": name, "Exchange": "not listed"})
            continue
        sym, ex = picks[name]
        o, l = oi.get(sym, []), ls.get(sym, [])
        row = {"Asset": name, "Exchange": ex}
        if o:
            row["OI (USD)"] = usd(o[-1]["c"])
            row["OI 4h %"] = round((o[-1]["c"] / o[0]["c"] - 1) * 100, 2) if o[0]["c"] else None
        if l:
            row["Long %"] = round(l[-1]["l"], 1)
            row["Short %"] = round(l[-1]["s"], 1)
            row["L/S now"] = round(l[-1]["r"], 2)
            row["L/S 4h ago"] = round(l[0]["r"], 2)
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, width='stretch')
    with st.expander("4-hour charts"):
        for name, (sym, ex) in picks.items():
            o, l = oi.get(sym, []), ls.get(sym, [])
            if not o:
                continue
            df = pd.DataFrame({"time": pd.to_datetime([x["t"] for x in o], unit="s", utc=True).tz_convert(IST),
                               "OI (USD)": [x["c"] for x in o]}).set_index("time")
            st.markdown(f"**{name}** · {ex}")
            a, b = st.columns(2)
            a.line_chart(df, height=150)
            if l:
                lf = pd.DataFrame({"time": pd.to_datetime([x["t"] for x in l], unit="s", utc=True).tz_convert(IST),
                                   "L/S": [x["r"] for x in l]}).set_index("time")
                b.line_chart(lf, height=150)


@st.fragment(run_every=300)
def live_section():
    key = ca_key()
    if key:
        try:
            coinalyze_section(key)
            return
        except Exception as e:
            st.warning(f"Coinalyze failed ({e}). Showing Binance/OKX crypto instead.")
    crypto_section()


def crypto_section():
    st.subheader("Live long/short + OI, last 4 hours (Binance)")
    st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST")
    items = list(CRYPTO.items())
    cols = [c for _ in range(0, len(items), 2) for c in st.columns(2)]
    for col, (name, (sym, ccy)) in zip(cols, items):
        with col:
            try:
                r = crypto(sym, ccy)
                df = r["df"]
                oi_chg = (df["oi_usd"].iloc[-1] / df["oi_usd"].iloc[0] - 1) * 100
                ls_now, ls_old = df["ls"].iloc[-1], df["ls"].iloc[0]
                st.markdown(f"**{name}** · {r['source']}")
                a, b, c = st.columns(3)
                a.metric("Price", f"{r['price']:,.2f}")
                b.metric("Open interest", usd(df["oi_usd"].iloc[-1]), f"{oi_chg:+.2f}% 4h")
                c.metric("L/S ratio", f"{ls_now:.2f}", f"{ls_now - ls_old:+.2f} 4h")
                st.progress(min(max(r["long"] / 100, 0.0), 1.0),
                            text=f"Long {r['long']:.1f}% · Short {r['short']:.1f}%")
                st.line_chart(df.set_index("time")[["oi_usd"]], height=160)
                st.line_chart(df.set_index("time")[["ls"]], height=160)
            except Exception as e:
                st.error(f"{name}: {e}")


live_section()

st.divider()
st.subheader("Reference: COMEX/NYMEX official data")
st.caption("Long/short for the last 4h is in the live section above. Below is the official exchange data, which only exists daily (CME OI) and weekly (CFTC funds positions).")
for name, (pid, code) in COMMOD.items():
    st.markdown(f"**{name}**")
    a, b, c, d = st.columns(4)
    o = None
    try:
        o = cme_oi(pid)
    except Exception:
        pass
    if o:
        a.metric("CME open interest", f"{int(o['oi']):,}" if str(o['oi']).isdigit() else o["oi"],
                 f"{o['chg']} day" if o["chg"] else None)
        a.caption(f"Trade date {o['date']}")
    else:
        a.metric("CME open interest", "n/a")
        a.caption("CME blocked the request")
    try:
        df = cot(code)
        cur, prev = df.iloc[0], df.iloc[1]
        b.metric("Funds long", f"{cur.funds_long:,.0f}", f"{cur.funds_long - prev.funds_long:+,.0f} wk")
        c.metric("Funds short", f"{cur.funds_short:,.0f}", f"{cur.funds_short - prev.funds_short:+,.0f} wk")
        d.metric("Funds L/S", f"{cur.ls:.2f}", f"{cur.ls - prev.ls:+.2f} wk")
        d.caption(f"COT as of {cur.date}")
        with st.expander("Last 8 COT reports"):
            st.dataframe(df, hide_index=True, width='stretch')
    except Exception as e:
        b.error(f"COT error: {e}")

st.caption("Data: Binance / OKX public APIs, CME Group, CFTC. Not investment advice.")
