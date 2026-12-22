"""Gold (XAU) view: full open interest chart, live Hyperliquid OI, long/short, CME positioning."""
import io
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

IST = timezone(timedelta(hours=5, minutes=30))
CA = "https://api.coinalyze.net/v1"
CG = "https://open-api-v4.coinglass.com/api/futures"
HL = "https://api.hyperliquid.xyz/info"
CFTC = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
HL_COIN = "xyz:GOLD"
RECORDED = "https://raw.githubusercontent.com/yashsaxena1220-lgtm/positioning-dashboard/data/gold_oi.csv"
PINAX = "https://api.pinax.network/v1/hyperliquid/markets/oi"
# chart period: (seconds per bar, Coinalyze name, bars shown)
PERIODS = {"5m": (300, "5min", 1000), "15m": (900, "15min", 1000), "1h": (3600, "1hour", 1000),
           "4h": (14400, "4hour", 1000), "1d": (86400, "daily", 1000)}
MAIN = ["Binance", "OKX", "Bybit"]
SERIES = MAIN + ["Other"]
WITH_DATA = set(MAIN) | {"Deribit", "Huobi", "Kraken"}  # Coinalyze lists more, but has no gold OI for them
DAY = 86400
# long/short range: (seconds, Coinalyze interval, CoinGlass interval)
RANGES = {"24H": (DAY, "15min", "4h"), "7D": (7 * DAY, "1hour", "4h"),
          "30D": (30 * DAY, "4hour", "4h"), "All": (3 * 365 * DAY, "daily", "1d")}
GROUPS = {  # CFTC trader group: (long field, short field)
    "Funds (managed money)": ("m_money_positions_long_all", "m_money_positions_short_all"),
    "Banks / swap dealers": ("swap_positions_long_all", "swap__positions_short_all"),
    "Producers / merchants": ("prod_merc_positions_long", "prod_merc_positions_short"),
    "Other large traders": ("other_rept_positions_long", "other_rept_positions_short"),
    "Small traders": ("nonrept_positions_long_all", "nonrept_positions_short_all"),
}


# ---------------- data ----------------
def ca_get(path, key, **params):
    for _ in range(3):
        r = requests.get(CA + path, params=params, headers={"api_key": key}, timeout=20)
        if r.status_code != 429:
            break
        time.sleep(min(float(r.headers.get("Retry-After", 5)), 30))
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=3600, show_spinner=False)
def markets(key):
    """{symbol: (exchange, has long/short data, quote, OI is in ounces)} for every XAU perpetual."""
    names = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    return {m["symbol"]: (names.get(m["exchange"], m["exchange"]), bool(m.get("has_long_short_ratio_data")),
                          (m.get("quote_asset") or "").upper(), m.get("oi_lq_vol_denominated_in") == "BASE_ASSET")
            for m in ca_get("/future-markets", key)
            if m.get("is_perpetual") and (m.get("base_asset") or "").upper() == "XAU"
            and names.get(m["exchange"]) in WITH_DATA}


@st.cache_data(ttl=300, show_spinner=False)
def ca_history(key, path, symbols, interval, span, in_usd=False):
    now = int(time.time())
    extra = {"convert_to_usd": "true"} if in_usd else {}
    data = ca_get(path, key, symbols=",".join(symbols), interval=interval, **{"from": now - span, "to": now}, **extra)
    return {x["symbol"]: x["history"] for x in data}


def to_time(values, unit):
    return pd.to_datetime(pd.Series(values, dtype="float64"), unit=unit, utc=True).dt.tz_convert(IST)


def coinalyze_oi(key, exchange, period, px):
    """Open interest in ounces, indexed by bar time."""
    bar, name, bars = PERIODS[period]
    mk = {s: m for s, m in markets(key).items() if exchange == "All" or m[0] == exchange}
    cols = {}
    for ounces in (True, False):
        syms = tuple(sorted(s for s, m in mk.items() if m[3] == ounces))
        if not syms:
            continue
        for sym, h in ca_history(key, "/open-interest-history", syms, name, bar * bars, not ounces).items():
            if h:
                x = pd.Series([p["c"] for p in h], index=[int(p["t"]) for p in h], dtype=float)
                cols.setdefault(mk[sym][0], []).append(x if ounces else x / px.reindex(x.index, method="nearest"))
    if not cols:
        return pd.Series(dtype=float)
    # fill gaps per contract before adding, so one late feed does not look like a drop
    wide = pd.concat({n: pd.concat(s, axis=1).sort_index().ffill().sum(axis=1, min_count=1)
                      for n, s in cols.items()}, axis=1).sort_index().ffill()
    big = [n for n in MAIN if n in wide]
    return wide.dropna(subset=big or None).sum(axis=1)  # start where every big exchange has data


@st.cache_resource
def pinax_store():
    return {}


def pinax_oi(key, period):
    """Hyperliquid history. Finished bars are kept, so a refresh only asks for the newest ones."""
    period = period if period in ("1h", "4h", "1d") else "1h"
    bar, _, bars = PERIODS[period]
    bars = min(bars, 500)
    store, now = pinax_store().setdefault(period, {}), int(time.time())
    first = max(store) - bar if store else now - bar * bars
    if store and now - pinax_store().get(period + "_read", 0) < 240:
        return pd.Series(store).sort_index()

    def page(a):  # free plan returns 10 rows per request
        r = requests.get(PINAX, params={"coin": HL_COIN, "interval": period, "start_time": a,
                                        "end_time": a + bar * 10 - 1, "limit": 10},
                         headers={"Authorization": f"Bearer {key}", "X-Api-Key": key}, timeout=20)
        r.raise_for_status()
        return r.json().get("data", [])

    with ThreadPoolExecutor(6) as pool:
        for rows in pool.map(page, range(first // bar * bar, now, bar * 10)):
            for x in rows:
                t = x["timestamp"]
                t = int(t if isinstance(t, (int, float)) else pd.Timestamp(t, tz="UTC").timestamp())
                store[t] = float(x["long_size"])  # one side only: every long has a matching short
    pinax_store()[period + "_read"] = now
    return pd.Series(store, dtype=float).sort_index()


def coinglass_oi(key, exchange, period):
    rows = cg_history(key, "/open-interest/aggregated-history", symbol="GOLD" if exchange == "Hyperliquid" else "XAU",
                      interval=period, limit=1000, unit="coin")
    return pd.Series([float(r["close"]) for r in rows], index=[int(r["time"]) // 1000 for r in rows])


def long_pct(key, rng):
    span, interval = RANGES[rng][:2]
    syms = {}
    for s, (ex, has_ls, quote, _) in markets(key).items():
        if has_ls and quote == "USDT":
            syms[s] = ex
    if not syms:
        return pd.DataFrame()
    data = ca_history(key, "/long-short-ratio-history", tuple(sorted(syms)), interval, span)
    return pd.concat([pd.DataFrame({"t": [p["t"] for p in h], "Exchange": syms[s], "Long %": [p["l"] for p in h],
                                    "Short %": [p["s"] for p in h], "L/S": [p["r"] for p in h]})
                      for s, h in data.items() if h] or [pd.DataFrame()])


@st.cache_data(ttl=300, show_spinner=False)
def cg_history(key, path, **params):
    r = requests.get(CG + path, params=params, headers={"CG-API-KEY": key}, timeout=20)
    r.raise_for_status()
    j = r.json()
    if str(j.get("code")) != "0":
        raise RuntimeError(j.get("msg") or "CoinGlass refused the request")
    return j["data"]


def hl_post(**body):
    r = requests.post(HL, json=body, timeout=10)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=8, show_spinner=False)
def hl_live():
    meta, ctxs = hl_post(type="metaAndAssetCtxs", dex="xyz")
    i = next(i for i, a in enumerate(meta["universe"]) if a["name"] == HL_COIN)
    c = ctxs[i]
    px, oi = float(c["markPx"]), float(c["openInterest"])
    return {"t": time.time(), "px": px, "oi": oi, "usd": oi * px, "funding": float(c["funding"]) * 100,
            "chg": (px / float(c["prevDayPx"]) - 1) * 100, "vol": float(c["dayNtlVlm"])}


@st.cache_resource
def hl_samples():
    return []  # Hyperliquid has no OI history, so readings are kept while the app is awake


@st.cache_data(ttl=300, show_spinner=False)
def recorded():
    """Readings saved every 15 minutes by .github/workflows/record.yml."""
    r = requests.get(RECORDED, timeout=20)
    if r.status_code == 404:  # nothing saved yet
        return pd.DataFrame(columns=["t", "oi", "px"], dtype=float)
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text))


def hl_readings():
    """Saved readings plus this app's own newer ones."""
    live = pd.DataFrame(hl_samples(), columns=["t", "oi", "px"])
    return pd.concat([x for x in (recorded(), live) if len(x)] or [live]).astype(float).sort_values("t")


def hl_change(d, hours):
    """(OI change in %, same in USD) against the reading nearest that many hours ago, or (n/a, when it will be ready)."""
    h, want = hl_readings(), d["t"] - hours * 3600
    near = h[(h["t"] - want).abs() <= 1800]
    if len(near):
        x = near.loc[(near["t"] - want).abs().idxmin()]
        gap = d["usd"] - x["oi"] * x["px"]
        return pct(d["usd"], x["oi"] * x["px"]), f"{'-' if gap < 0 else '+'}${short(abs(gap))}", "normal"
    ready = h["t"].min() + hours * 3600 if len(h) else 0
    when = f"ready {datetime.fromtimestamp(ready, IST):%d %b, %H:%M} IST" if ready > d["t"] else "no reading then"
    return "n/a", when, "off"


def hl_history(period):
    """Last reading per bar."""
    bar, _, bars = PERIODS[period]
    df = hl_readings()
    df = df.groupby(df["t"] // bar * bar).last().tail(bars)
    df.index = df.index.astype(int)
    return df


@st.cache_data(ttl=60, show_spinner=False)
def gold_price(period):
    bar, _, bars = PERIODS[period]
    now = int(time.time() * 1000)
    rows = hl_post(type="candleSnapshot", req={"coin": HL_COIN, "interval": period,
                                               "startTime": now - bar * bars * 1000, "endTime": now})
    return pd.Series([float(r["c"]) for r in rows], index=[int(r["t"]) // 1000 for r in rows], dtype=float)


@st.cache_data(ttl=1800, show_spinner=False)
def cme():
    fields = ["report_date_as_yyyy_mm_dd", "open_interest_all"] + [f for g in GROUPS.values() for f in g]
    r = requests.get(CFTC, params={"cftc_contract_market_code": "088691", "$select": ",".join(fields),
                                   "$order": "report_date_as_yyyy_mm_dd", "$limit": 5000}, timeout=20)
    r.raise_for_status()
    df = pd.DataFrame(r.json())
    df["Date"] = pd.to_datetime(df.pop("report_date_as_yyyy_mm_dd"))
    df[fields[1:]] = df[fields[1:]].astype(float)
    return df


# ---------------- charts ----------------
def dark():
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def palette():
    hues = ["#338ced", "#e76624", "#00a888", "#d28e05"] if dark() else ["#257de0", "#f47230", "#00b894", "#f2a600"]
    return dict(zip(SERIES, hues))


def usd(x):
    for u, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(x) >= d:
            return f"${x / d:,.2f}{u}"
    return f"${x:,.0f}"


def short(x):
    for u, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(x) >= d:
            return f"{x / d:,.1f}{u}"
    return f"{x:,.0f}"


def pct(new, old):
    return f"{(new / old - 1) * 100:+.2f}%" if old else None


def time_axis():
    return alt.X("Time:T", title=None)


def line(df, y, axis, tip_fmt, height=200, zero=False, color=None):
    """Single line with crosshair and tooltip."""
    hover = alt.selection_point(on="pointermove", nearest=True, encodings=["x"], empty=False)
    base = alt.Chart(df).encode(x=time_axis())
    enc = alt.Y(f"{y}:Q", axis=axis, scale=alt.Scale(zero=zero))
    c = color or palette()["Binance"]
    tip = [alt.Tooltip("Time:T", format="%d %b %Y %H:%M"), alt.Tooltip(f"{y}:Q", format=tip_fmt)]
    return alt.layer(
        base.mark_line(strokeWidth=2, color=c).encode(y=enc),
        base.mark_rule(color="#888").encode(opacity=alt.condition(hover, alt.value(.6), alt.value(0)), tooltip=tip)
        .add_params(hover),
        base.mark_point(size=70, filled=True, color=c).encode(
            y=enc, opacity=alt.condition(hover, alt.value(1), alt.value(0)), tooltip=tip),
    ).properties(height=height)


def oi_price_chart(df, unit):
    """Open interest as an area (right axis), price as a line (left axis), change per bar below."""
    d = dark()
    ink, faint, grid = ("#efefef", "#9c9c9c", "#303030") if d else ("#191919", "#666666", "#e7e7e7")
    up, down, price = ("#0aac23", "#eb6263", "#d5d5d5") if d else ("#008a17", "#dc3c3d", "#444444")
    x = to_time(df["t"], "s").dt.tz_localize(None)
    pre = "$" if unit == "USD" else ""
    lo, hi = df["OI"].min(), df["OI"].max()
    pad = (hi - lo) * .12 or hi * .01
    plo, phi = df["Price"].min(), df["Price"].max()
    ppad = (phi - plo) * .08 or 1
    f = go.Figure()
    f.add_scatter(x=x, y=df["OI"], name="Open interest", line=dict(color=up, width=2), fill="tozeroy",
                  fillgradient=dict(type="vertical", start=lo - pad, stop=hi, colorscale=[[0, "rgba(10,172,35,.04)"], [1, "rgba(10,172,35,.45)"]]),
                  text=[pre + short(v) for v in df["OI"]], hovertemplate="%{text}", mode="lines")
    f.add_scatter(x=x, y=df["Price"], name="Gold price", yaxis="y2", line=dict(color=price, width=1.6),
                  hovertemplate="$%{y:,.1f}")
    f.add_bar(x=x, y=df["Change"], name="OI change", yaxis="y3", hovertext=[f"{'+' if v >= 0 else '-'}{pre}{short(abs(v))}" for v in df["Change"].fillna(0)], marker=dict(
        color=[up if v >= 0 else down for v in df["Change"].fillna(0)], line_width=0), hovertemplate="%{hovertext}")
    for value, axis, side, text, line in ((df["OI"].iloc[-1], "y", 1, f"{pre}{short(df['OI'].iloc[-1])}", up),
                                          (df["Price"].iloc[-1], "y2", 0, f"${df['Price'].iloc[-1]:,.0f}", price)):
        f.add_annotation(xref="paper", x=side, yref=axis, y=value, text=f"<b>{text}</b>", showarrow=False,
                         xanchor="left" if side else "right", bgcolor="#191919" if d else "#ffffff",
                         bordercolor=line, borderpad=3, font=dict(color=ink, size=13))
    axis = dict(showgrid=False, zeroline=False, tickfont=dict(color=faint, size=13), fixedrange=True)
    f.update_layout(
        height=620, margin=dict(l=62, r=80, t=36, b=56), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        hovermode="x unified", hoverlabel=dict(bgcolor="#262626" if d else "#ffffff", font=dict(color=ink, size=14)),
        legend=dict(orientation="h", x=0, y=1.08, font=dict(color=ink, size=14)), bargap=.15, uirevision="keep",
        xaxis=dict(tickfont=dict(color=faint, size=13), showgrid=False, anchor="y3", hoverformat="%d %b %Y, %H:%M",
                   spikecolor=faint, spikethickness=1, spikedash="dot"),
        yaxis=axis | dict(domain=[.24, 1], side="right", range=[lo - pad, hi + pad], showgrid=True, gridcolor=grid,
                          exponentformat="B", tickprefix=pre),
        yaxis2=axis | dict(overlaying="y", side="left", range=[plo - ppad, phi + ppad], tickformat=",.0f", tickprefix="$"),
        yaxis3=axis | dict(domain=[0, .17], side="right", anchor="x", exponentformat="B", nticks=4, zeroline=True,
                           zerolinecolor=grid))
    return f


def ls_chart(df):
    d = df.assign(Time=to_time(df["t"].values, "s").values)
    d["Time"] = pd.to_datetime(d["Time"], utc=True).dt.tz_convert(IST)
    pal, names = palette(), [n for n in SERIES if n in set(d["Exchange"])]
    lines = alt.Chart(d).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=60, opacity=0)).encode(
        x=time_axis(), y=alt.Y("Long %:Q", scale=alt.Scale(zero=False), axis=alt.Axis(title=None, format=".0f",
                                                                                 labelExpr="datum.label + '%'")),
        color=alt.Color("Exchange:N", scale=alt.Scale(domain=names, range=[pal[n] for n in names]),
                        legend=alt.Legend(orient="top", title=None)),
        tooltip=[alt.Tooltip("Time:T", format="%d %b %Y %H:%M"), "Exchange:N",
                 alt.Tooltip("Long %:Q", format=".1f"), alt.Tooltip("Short %:Q", format=".1f"),
                 alt.Tooltip("L/S:Q", format=".2f")])
    even = alt.Chart(pd.DataFrame({"y": [50]})).mark_rule(color="#888", strokeDash=[4, 4]).encode(y="y:Q")
    return (lines + even).properties(height=260)


def show(chart):
    st.altair_chart(chart, width="stretch")


# ---------------- sections ----------------
def load_oi(key, cg_key, px_key, ex, period):
    """(open interest in ounces, gold price, note), both indexed by bar time."""
    px = gold_price(period)
    if cg_key and ex in ("All", "Hyperliquid"):
        try:
            return coinglass_oi(cg_key, ex, period), px, "Open interest from the CoinGlass API."
        except Exception:
            pass  # not covered by the plan: use the free sources
    if ex == "Hyperliquid":
        if px_key:
            return pinax_oi(px_key, period), px, "Hyperliquid history from Pinax, one point per hour at the finest."
        h = hl_history(period)
        return h["oi"], h["px"], "Recorded by this dashboard about every 15 minutes since 22 Dec 2026."
    return coinalyze_oi(key, ex, period, px), px, (
        "Binance, OKX, Bybit, Deribit, HTX and Kraken added together, via Coinalyze. "
        "Starts where all the big three have data." if ex == "All" else f"{ex}, via Coinalyze.")


def oi_change(oi, px, unit, hours):
    """(now, then) for a true look-back of that many hours; then is None if there is no reading near it."""
    y = oi * px.reindex(oi.index, method="nearest") if unit == "USD" else oi
    want = y.index[-1] - hours * 3600
    past = y[(y.index <= want) & (y.index >= want - 3600)]
    return y.iloc[-1], past.iloc[-1] if len(past) else None


def section_oi(key, cg_key, px_key):
    st.header("Gold open interest and price")
    a, b = st.columns(2)
    ex = a.segmented_control("Exchange", ["All", "Hyperliquid"] + MAIN, default="All", key="oi_ex") or "All"
    period = b.segmented_control("Period", list(PERIODS), default="15m", key="oi_period") or "15m"
    unit = "USD"
    try:
        oi, px, note = load_oi(key, cg_key, px_key, ex, period)
        # look-backs always use 15-minute bars, whatever the chart shows
        oi15, px15, _ = (oi, px, note) if period == "15m" else load_oi(key, cg_key, px_key, ex, "15m")
    except Exception as e:
        st.warning(f"Open interest not reachable right now: {e}")
        return
    if ex == "Hyperliquid" and len(oi) < 3:
        st.info("Hyperliquid publishes no open interest history, so this dashboard records its own every "
                "15 minutes, from 22 Dec 2026. Not enough readings for this period yet: try a shorter one.")
        return
    if oi.empty or px.empty:
        st.info("No data returned for this choice.")
        return
    df = pd.DataFrame({"t": oi.index, "OI": oi.values})
    df["Price"] = px.reindex(df["t"], method="nearest").values
    df = df[df["t"] >= px.index[0]].reset_index(drop=True)
    if unit == "USD":
        df["OI"] *= df["Price"]
    df["Change"] = df["OI"].diff()
    first, last = df.iloc[0], df.iloc[-1]
    pre, post = ("$", "") if unit == "USD" else ("", " oz")
    with st.container(horizontal=True, gap="large"):
        st.metric("Open interest", f"{pre}{short(last['OI'])}{post}", width="content")
        for hours in (4, 24):
            now, then = oi_change(oi15, px15, unit, hours) if len(oi15) else (None, None)
            gap = None if then is None else now - then
            st.metric(f"OI change, {hours}h", "n/a" if gap is None else pct(now, then), None if gap is None else
                      f"{'-' if gap < 0 else '+'}{pre}{short(abs(gap))}{post}", width="content")
        now, then = oi_change(px15, px15, "price", 24) if len(px15) else (last["Price"], None)
        st.metric("Gold price", f"${last['Price']:,.1f}", None if then is None else f"{pct(now, then)} 24h", width="content")
        st.metric("OI over the chart", pct(last["OI"], first["OI"]), width="content")
        st.metric("Price over the chart", pct(last["Price"], first["Price"]), width="content")
    st.plotly_chart(oi_price_chart(df, unit), width="stretch", theme=None, key=f"oi_{ex}_{period}_{unit}",
                    config={"displaylogo": False, "modeBarButtonsToRemove": ["select2d", "lasso2d"]})
    st.caption(note + " Green area = open interest, right axis. Line = Hyperliquid gold price, left axis. Bars = change in "
               "open interest per period. Drag across the chart to zoom, double-click to reset.")


@st.fragment(run_every=10)
def section_hl():
    st.header("Hyperliquid, live")
    try:
        d = hl_live()
    except Exception as e:
        st.warning(f"Hyperliquid not reachable right now: {e}")
        return
    s = hl_samples()
    if not s or d["t"] - s[-1]["t"] >= 55:
        s.append(d)
        del s[:-4320]
    with st.container(horizontal=True, gap="large"):
        st.metric("Open interest", usd(d["usd"]), width="content")
        for hours in (4, 24):
            try:
                value, gap, color = hl_change(d, hours)
            except Exception:
                value, gap, color = "n/a", "saved readings not reachable", "off"
            st.metric(f"OI change, {hours}h", value, gap, delta_color=color,
                      delta_arrow="auto" if color == "normal" else "off", width="content")
        st.metric("Price", f"${d['px']:,.1f}", f"{d['chg']:+.2f}% 24h", width="content")
        st.metric("Funding, per hour", f"{d['funding']:+.4f}%",
                  "longs pay shorts" if d["funding"] > 0 else "shorts pay longs",
                  delta_color="off", delta_arrow="off", width="content")
        st.metric("24h volume", usd(d["vol"]), width="content")
    st.caption(f"Read {datetime.fromtimestamp(d['t'], IST):%H:%M:%S} IST, refreshes every 10 seconds. Market xyz:GOLD. "
               "[Open on Hyperliquid](https://app.hyperliquid.xyz/trade/xyz:GOLD)")


def section_ls(key, cg_key):
    st.header("Long / short, traders on exchanges")
    rng = st.segmented_control("Range", list(RANGES), default="7D", key="ls_range", label_visibility="collapsed") or "7D"
    df, src = pd.DataFrame(), "Coinalyze"
    if cg_key:
        try:
            parts = []
            for ex, sym in (("Binance", "XAUUSDT"), ("OKX", "XAU-USDT-SWAP"), ("Bybit", "XAUUSDT")):
                try:
                    rows = cg_history(cg_key, "/global-long-short-account-ratio/history", exchange=ex, symbol=sym,
                                      interval=RANGES[rng][2], limit=1000)
                except RuntimeError:
                    continue  # pair not covered on this exchange
                parts.append(pd.DataFrame({
                    "t": [r["time"] / 1000 for r in rows], "Exchange": ex,
                    "Long %": [float(r["global_account_long_percent"]) for r in rows],
                    "Short %": [float(r["global_account_short_percent"]) for r in rows],
                    "L/S": [float(r["global_account_long_short_ratio"]) for r in rows]}))
            df, src = pd.concat(parts), "CoinGlass"
            df = df[df["t"] >= time.time() - RANGES[rng][0]]
        except Exception as e:
            st.warning(f"CoinGlass API: {e}. Showing Coinalyze instead.")
            df = pd.DataFrame()
    if df.empty:
        df, src = long_pct(key, rng), "Coinalyze"
    if df.empty:
        st.info("No long/short data returned for this range.")
        return
    names = [n for n in SERIES if n in set(df["Exchange"])]
    for c, n in zip(st.columns(max(len(names), 3)), names):
        h = df[df["Exchange"] == n].sort_values("t")
        last, first = h.iloc[-1], h.iloc[0]
        c.metric(f"{n}: long / short", f"{last['Long %']:.1f}% / {last['Short %']:.1f}%",
                 f"L/S {last['L/S']:.2f}, {last['L/S'] - first['L/S']:+.2f} over {rng}",
                 delta_color="off", delta_arrow="off")
    show(ls_chart(df))
    st.caption(f"Share of accounts that are long, from the exchanges via {src}. Dashed line = 50/50. "
               "Counts accounts, not money, so it mostly shows small traders.")


def section_cme():
    st.header("Long / short, CME Group (COMEX gold futures)")
    try:
        df = cme()
    except Exception as e:
        st.warning(f"CFTC data unavailable: {e}")
        return
    cur, prev = df.iloc[-1], df.iloc[-2]
    lf, sf = GROUPS["Funds (managed money)"]
    a, b, c = st.columns(3)
    share = cur[lf] / (cur[lf] + cur[sf]) * 100
    a.metric("Funds: long / short", f"{share:.1f}% / {100 - share:.1f}%",
             f"L/S {cur[lf] / cur[sf]:.2f}, {cur[lf] / cur[sf] - prev[lf] / prev[sf]:+.2f} vs last report",
             delta_color="off", delta_arrow="off")
    b.metric("Open interest, contracts", f"{cur['open_interest_all']:,.0f}",
             f"{cur['open_interest_all'] - prev['open_interest_all']:+,.0f} vs last report")
    c.metric("Positions as of", f"{cur['Date']:%d %b %Y}", f"previous {prev['Date']:%d %b %Y}",
             delta_color="off", delta_arrow="off")
    st.dataframe(pd.DataFrame([{
        "Trader group": g, "Long": cur[lo], "Short": cur[sh], "Net": cur[lo] - cur[sh],
        "Net change": (cur[lo] - cur[sh]) - (prev[lo] - prev[sh]), "L/S": cur[lo] / cur[sh] if cur[sh] else None}
        for g, (lo, sh) in GROUPS.items()]), hide_index=True, width="stretch",
        column_config={k: st.column_config.NumberColumn(format="localized") for k in ("Long", "Short", "Net", "Net change")}
        | {"L/S": st.column_config.NumberColumn(format="%.2f")})
    years = {"1Y": 1, "5Y": 5, "All": 100}
    pick = st.segmented_control("Range", list(years), default="1Y", key="cme_range", label_visibility="collapsed") or "1Y"
    d = df[df["Date"] >= cur["Date"] - pd.Timedelta(days=min(365 * years[pick], 36500))]
    left, right = st.columns(2)
    with left:
        st.subheader("Funds, % long")
        show(line(pd.DataFrame({"Time": d["Date"], "Long %": d[lf] / (d[lf] + d[sf]) * 100}), "Long %",
                  alt.Axis(title=None, labelExpr="datum.label + '%'"), ".1f", 220))
    with right:
        st.subheader("Open interest, contracts")
        show(line(pd.DataFrame({"Time": d["Date"], "Contracts": d["open_interest_all"]}), "Contracts",
                  alt.Axis(title=None, format="~s"), ",.0f", 220))
    st.caption("CME itself publishes no long/short ratio. This is the official CFTC count of who holds COMEX gold futures, "
               "now released twice a week (Wednesday and Friday, US time). CME's own daily open interest is on "
               "[its gold page](https://www.cmegroup.com/markets/metals/precious/gold.volume.html).")


def render(key, cg_key=None, px_key=None):
    def live():
        st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST. Exchange data refreshes every 5 minutes.")
        try:
            section_oi(key, cg_key, px_key)
        except Exception as e:
            st.warning(f"Open interest unavailable: {e}")

    def ls():
        try:
            section_ls(key, cg_key)
        except Exception as e:
            st.warning(f"Long/short unavailable: {e}")

    if key:
        st.fragment(live, run_every=300)()
    else:
        st.error("Add COINALYZE_API_KEY in Streamlit secrets to load exchange data.")
    section_hl()
    if key:
        st.fragment(ls, run_every=300)()
    section_cme()
    st.caption("Not investment advice.")
