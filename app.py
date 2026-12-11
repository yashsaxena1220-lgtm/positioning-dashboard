"""
Positioning Dashboard: Gold, Silver, Brent, BTC, ETH
Biggest exchange per asset:
  Gold, Silver -> COMEX (CME Group): daily OI + CFTC COT funds positioning; Brent from Coinalyze perps
  Live perps (all 5) -> Coinalyze API, biggest exchange per asset (needs free COINALYZE_API_KEY in secrets)
  No key             -> Gold/Silver/BTC/ETH straight from Binance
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
COMMOD = {  # name: (CME product id or None, CFTC code, COT report)
    "Gold (COMEX GC)": (437, "088691", "disagg"),
    "Silver (COMEX SI)": (458, "084691", "disagg"),
    "WTI Crude (NYMEX CL)": (425, "067651", "disagg"),
}
# Commodities: managed money (funds). Crypto: leveraged funds (hedge funds), from Traders in Financial Futures.
COT_SRC = {
    "disagg": ("72hh-3qpy", "m_money_positions_long_all", "m_money_positions_short_all"),
    "tff": ("gpe5-46if", "lev_money_positions_long", "lev_money_positions_short"),
}

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


def get(url, **params):
    r = requests.get(url, params=params, headers=UA, timeout=12)
    r.raise_for_status()
    return r.json()


# ---------- Crypto fallback (no Coinalyze key): Binance only ----------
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


@st.cache_data(ttl=240)
def crypto(symbol, ccy):
    return crypto_binance(symbol)  # Binance only


# ---------- Coinalyze (optional, free API key): live perps for all 5 assets ----------
CA = "https://api.coinalyze.net/v1"
# name: base-asset candidates as Coinalyze lists them
PERPS = {
    "Gold": ["XAU", "PAXG", "XAUT"],
    "Silver": ["XAG"],
    "Brent Crude": ["BZ", "BRENTOIL", "BRENT", "UKOIL"],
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


def is_base(m, bases):
    """Match a market to an asset by base asset, or by contract name (e.g. BZUSDT for Brent)."""
    b = (m.get("base_asset") or "").upper()
    sym = (m.get("symbol") or "").upper()
    return b in bases or any(sym.startswith(x + "USDT") or sym.startswith(x + "-USDT") or sym.startswith(x + "_USDT")
                             for x in bases)


def base_rank(m, bases):
    b = (m.get("base_asset") or "").upper()
    return bases.index(b) if b in bases else len(bases)


@st.cache_data(ttl=3600)
def ca_symbols(key, assets=tuple((k, tuple(v)) for k, v in PERPS.items())):
    """Pick one perp per asset: USDT-margined, on the biggest exchange that lists it."""
    exchanges = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    markets = ca_get("/future-markets", key)
    picks = {}
    for name, bases in assets:
        bases = list(bases)
        cands = [m for m in markets
                 if m.get("is_perpetual") and is_base(m, bases)
                 and (m.get("quote_asset") or "").upper() in ("USDT", "USD")]
        def rank(m):
            ex = exchanges.get(m["exchange"], "")
            pos = next((i for i, p in enumerate(EXCHANGE_PREF) if p.lower() in ex.lower()), 99)
            return (pos, 0 if (m.get("quote_asset") or "").upper() == "USDT" else 1,
                    base_rank(m, bases),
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
def cot(code, report="disagg"):
    ds, long_f, short_f = COT_SRC[report]
    rows = get(f"https://publicreporting.cftc.gov/resource/{ds}.json",
               cftc_contract_market_code=code,
               **{"$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 8})
    out = []
    for r in rows:
        L, S = float(r[long_f]), float(r[short_f])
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
st.caption("Live perps refresh every 5 min. COMEX open interest is daily, CFTC funds data weekly.")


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


# Summary: crypto from Binance only; commodities from several sources for a firmer read.
SUMMARY = [  # asset, COT code (None for crypto), exchanges to use on Coinalyze
    ("Gold", "088691", ["Binance", "Bybit", "OKX"]),
    ("Silver", "084691", ["Binance", "Bybit", "OKX"]),
    ("Brent Crude", None, ["Binance", "Bybit", "OKX"]),
    ("Bitcoin", None, ["Binance"]),
    ("Ethereum", None, ["Binance"]),
]
COT_VENUE = {"Gold": "COMEX", "Silver": "COMEX"}


@st.cache_data(ttl=3600)
def ca_multi(key, spec=tuple((a, tuple(w)) for a, _, w in SUMMARY)):
    """For each summary asset, one USDT perp with long/short data per wanted exchange."""
    exchanges = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    markets = ca_get("/future-markets", key)
    out = {}
    for asset, wanted in spec:
        bases = PERPS[asset]
        found = []
        for exname in wanted:
            cands = [m for m in markets
                     if m.get("is_perpetual") and m.get("has_long_short_ratio_data")
                     and is_base(m, bases)
                     and (m.get("quote_asset") or "").upper() == "USDT"
                     and exname.lower() in exchanges.get(m["exchange"], "").lower()]
            if cands:
                best = sorted(cands, key=lambda m: base_rank(m, bases))[0]
                found.append((best["symbol"], exname))
        out[asset] = found
    return out


def lean(ls):
    if ls is None:
        return "n/a"
    return "Long" if ls > 1.1 else "Short" if ls < 0.9 else "Neutral"


def summary_rows(key):
    multi = ca_multi(key) if key else {}
    syms = tuple(sym for v in multi.values() for sym, _ in v)
    oi, ls = ca_live(key, syms) if syms else ({}, {})
    rows = []
    for asset, code, _ in SUMMARY:
        srcs = []
        for sym, ex in multi.get(asset, []):
            h = ls.get(sym) or []
            o = oi.get(sym) or []
            if h:
                x = {"Source": f"{ex} perp (all traders)", "Long %": h[-1]["l"], "Short %": h[-1]["s"],
                     "L/S": h[-1]["r"], "Updates": "Live"}
                if o and o[0]["c"]:
                    x["OI"] = o[-1]["c"]
                    x["OI 4h %"] = (o[-1]["c"] / o[0]["c"] - 1) * 100
                srcs.append(x)
        if code:
            try:
                c = cot(code).iloc[0]
                tot = c.funds_long + c.funds_short
                srcs.append({"Source": f"{COT_VENUE[asset]} funds (CFTC)", "Long %": c.funds_long / tot * 100,
                             "Short %": c.funds_short / tot * 100, "L/S": c.ls, "Updates": f"Weekly, {c.date}"})
            except Exception:
                pass
        if not srcs:
            rows.append({"Asset": asset, "Source": "unavailable", "kind": "src"})
            continue
        for i, x in enumerate(srcs):
            rows.append({"Asset": asset if i == 0 else "", **x, "Lean": lean(x["L/S"]), "kind": "src"})
        if len(srcs) == 1:
            continue  # single source: no verdict row needed
        leans = [lean(x["L/S"]) for x in srcs]
        nl, ns, nn = leans.count("Long"), leans.count("Short"), leans.count("Neutral")
        side = "Long" if nl > ns else "Short" if ns > nl else "Mixed"
        verdict = f"{side} ({nl} long, {ns} short, {nn} neutral)"
        rows.append({"Asset": "", "Source": "Verdict", "Long %": sum(x["Long %"] for x in srcs) / len(srcs),
                     "Short %": sum(x["Short %"] for x in srcs) / len(srcs), "L/S": None,
                     "Updates": "", "Lean": verdict, "kind": "verdict"})
    return rows


def summary_html(rows):
    color = {"Long": "#16a34a", "Short": "#dc2626", "Neutral": "#ca8a04", "Mixed": "#ca8a04"}
    head = "".join(f"<th>{h}</th>" for h in ["Asset", "Source", "Long %", "Short %", "L/S", "Lean",
                                               "Open interest", "OI last 4h", "Updates"])
    body = []
    for r in rows:
        f = lambda k, fmt: (fmt.format(r[k]) if r.get(k) is not None else "")
        ln = r.get("Lean", "")
        c = color.get(ln.split(" ")[0], "inherit")
        cls = ' class="verdict"' if r["kind"] == "verdict" else (' class="first"' if r["Asset"] else "")
        oi_txt = usd(r["OI"]) if r.get("OI") is not None else ""
        ch = r.get("OI 4h %")
        if ch is None:
            chg = ""
        elif ch >= 0:
            chg = f"<span style='color:#16a34a;font-weight:700'>&#9650; Up {ch:+.2f}%</span>"
        else:
            chg = f"<span style='color:#dc2626;font-weight:700'>&#9660; Down {ch:+.2f}%</span>"
        body.append(f"<tr{cls}><td><b>{r['Asset']}</b></td><td>{r['Source']}</td>"
                    f"<td>{f('Long %', '{:.1f}')}</td><td>{f('Short %', '{:.1f}')}</td>"
                    f"<td>{f('L/S', '{:.2f}')}</td><td style='color:{c};font-weight:700'>{ln}</td>"
                    f"<td>{oi_txt}</td><td>{chg}</td><td>{r.get('Updates', '')}</td></tr>")
    return ("<style>.sumtbl{width:100%;border-collapse:collapse;font-size:21px}"
            ".sumtbl th{font-size:18px;text-align:left;padding:10px 12px;border-bottom:2px solid #888}"
            ".sumtbl td{padding:8px 12px;border-bottom:1px solid rgba(128,128,128,.25)}"
            ".sumtbl tr.first td{border-top:2px solid rgba(128,128,128,.6)}"
            ".sumtbl tr.verdict td{font-weight:700;background:rgba(128,128,128,.12)}</style>"
            f"<table class='sumtbl'><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>")


def summary_section(key):
    st.subheader("Summary: long/short by asset")
    try:
        st.markdown(summary_html(summary_rows(key)), unsafe_allow_html=True)
    except Exception as e:
        st.warning(f"Summary unavailable: {e}")
    st.caption("Crypto: Binance only. Gold, silver, Brent: Binance, Bybit and OKX perps where listed (live, all traders); "
               "gold and silver also show COMEX funds (weekly). Lean: L/S above 1.1 = Long, below 0.9 = Short. "
               "Verdict = what most sources say. Open interest = live, from Coinalyze; "
               "OI last 4h = whether open positions grew or shrank over the last 4 hours. Not investment advice.")
    st.divider()


@st.fragment(run_every=300)
def live_section():
    key = ca_key()
    summary_section(key)
    if key:
        try:
            coinalyze_section(key)
            return
        except Exception as e:
            st.warning(f"Coinalyze failed ({e}). Showing Binance data instead.")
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
st.subheader("Reference: COMEX/NYMEX official data (gold, silver, WTI)")
st.caption("Long/short for the last 4h is in the live section above. Below is the official exchange data, which only exists daily (CME OI) and weekly (CFTC positions).")
for name, (pid, code, report) in COMMOD.items():
    st.markdown(f"**{name}**")
    a, b, c, d = st.columns(4)
    o = None
    try:
        o = cme_oi(pid) if pid else None
    except Exception:
        pass
    if o:
        a.metric("CME open interest", f"{int(o['oi']):,}" if str(o['oi']).isdigit() else o["oi"],
                 f"{o['chg']} day" if o["chg"] else None)
        a.caption(f"Trade date {o['date']}")
    who = "Funds" if report == "disagg" else "Hedge funds"
    try:
        df = cot(code, report)
        cur, prev = df.iloc[0], df.iloc[1]
        if not o:  # CME daily OI unavailable: show CME open interest from the weekly COT report
            a.metric("CME open interest (weekly)", f"{int(cur.total_oi):,}",
                     f"{int(cur.total_oi - prev.total_oi):+,} wk")
        b.metric(f"{who} long", f"{cur.funds_long:,.0f}", f"{cur.funds_long - prev.funds_long:+,.0f} wk")
        c.metric(f"{who} short", f"{cur.funds_short:,.0f}", f"{cur.funds_short - prev.funds_short:+,.0f} wk")
        d.metric(f"{who} L/S", f"{cur.ls:.2f}", f"{cur.ls - prev.ls:+.2f} wk")
        d.caption(f"COT as of {cur.date}")
        with st.expander("Last 8 COT reports"):
            st.dataframe(df, hide_index=True, width='stretch')
    except Exception as e:
        if not o:
            a.metric("CME open interest", "n/a")
        b.error(f"COT error: {e}")

st.caption("Crypto data: Binance only (via Coinalyze). Commodities reference: CME Group, CFTC. Not investment advice.")
