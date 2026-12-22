"""One market page: open interest with price, live Hyperliquid OI, long/short, CME positioning."""
import io
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

import mcx

IST = timezone(timedelta(hours=5, minutes=30))
CA = "https://api.coinalyze.net/v1"
HL = "https://api.hyperliquid.xyz/info"
CFTC = "https://publicreporting.cftc.gov/resource/"
RECORDED = "https://raw.githubusercontent.com/yashsaxena1220-lgtm/positioning-dashboard/data/"
# chart period: (seconds per bar, Coinalyze name, bars shown)
PERIODS = {"5m": (300, "5min", 1000), "15m": (900, "15min", 1000), "1h": (3600, "1hour", 1000),
           "4h": (14400, "4hour", 1000), "1d": (86400, "daily", 1000)}
MAIN = ["Binance", "OKX", "Bybit"]
SERIES = MAIN + ["Other"]
WITH_DATA = set(MAIN) | {"Deribit", "Huobi", "Kraken"}  # Coinalyze lists more, but has no OI for them
DAY = 86400
# long/short range: (seconds, Coinalyze interval)
RANGES = {"24H": (DAY, "15min"), "7D": (7 * DAY, "1hour"),
          "30D": (30 * DAY, "4hour"), "All": (3 * 365 * DAY, "daily")}
COMMODITY = ("72hh-3qpy", {  # CFTC report, then trader group: (long field, short field); funds come first
    "Funds (managed money)": ("m_money_positions_long_all", "m_money_positions_short_all"),
    "Banks / swap dealers": ("swap_positions_long_all", "swap__positions_short_all"),
    "Producers / merchants": ("prod_merc_positions_long", "prod_merc_positions_short"),
    "Other large traders": ("other_rept_positions_long", "other_rept_positions_short"),
    "Small traders": ("nonrept_positions_long_all", "nonrept_positions_short_all"),
})
FINANCIAL = ("gpe5-46if", {
    "Hedge funds (leveraged)": ("lev_money_positions_long", "lev_money_positions_short"),
    "Asset managers": ("asset_mgr_positions_long", "asset_mgr_positions_short"),
    "Dealers / banks": ("dealer_positions_long_all", "dealer_positions_short_all"),
    "Other large traders": ("other_rept_positions_long", "other_rept_positions_short"),
    "Small traders": ("nonrept_positions_long_all", "nonrept_positions_short_all"),
})


@dataclass(frozen=True)
class Market:
    id: str          # widget keys and the recorded file name
    title: str
    price: str       # name of the price line
    base: str        # base asset on Coinalyze, open interest
    exchanges: tuple  # main exchanges for it, as buttons
    ls_base: str     # base asset on Coinalyze, long/short
    coin: str        # Hyperliquid market
    hl_url: str
    cftc: str        # CFTC contract code
    venue: str       # official futures
    cme_url: str
    decimals: int    # in prices
    tag_decimals: int  # in price axis labels
    since: str       # first saved Hyperliquid reading
    liquidations: bool = False  # show the liquidations table
    mcx_options: bool = False  # show MCX option totals
    only: tuple = ()  # count just these exchanges; empty means every one with data
    report: tuple = COMMODITY  # which CFTC report covers it


GOLD = Market("gold", "Gold", "Gold price", "XAU", ("Binance", "OKX", "Bybit"), "XAU", "xyz:GOLD", "https://app.hyperliquid.xyz/trade/xyz:GOLD",
              "088691", "COMEX gold", "https://www.cmegroup.com/markets/metals/precious/gold.volume.html", 1, 0, "22 Dec 2026", liquidations=True)
SILVER = Market("silver", "Silver", "Silver price", "XAG", ("Binance", "OKX", "Bybit"), "XAG", "xyz:SILVER",
                "https://app.hyperliquid.xyz/trade/xyz:SILVER", "084691", "COMEX silver",
                "https://www.cmegroup.com/markets/metals/precious/silver.volume.html", 3, 1, "22 Dec 2026", liquidations=True)
WTI = Market("wti", "WTI crude oil (WTIOIL)", "WTI price", "WTIOIL", ("Kraken", "Deribit"), "CL", "xyz:CL", "https://app.hyperliquid.xyz/trade/xyz:WTIOIL",
             "067651", "NYMEX WTI crude", "https://www.cmegroup.com/markets/energy/crude-oil/light-sweet-crude.volume.html",
             2, 1, "22 Dec 2026", mcx_options=True)

BTC = Market("btc", "Bitcoin", "BTC price", "BTC", ("Binance", "Bybit", "Hyperliquid"), "BTC", "BTC",
             "https://app.hyperliquid.xyz/trade/BTC", "133741", "CME Bitcoin",
             "https://www.cmegroup.com/markets/cryptocurrencies/bitcoin/bitcoin.volume.html", 0, 0, "", liquidations=True,
             only=("Binance", "Bybit", "Hyperliquid"), report=FINANCIAL)
ETH = Market("eth", "Ethereum", "ETH price", "ETH", ("Binance", "Bybit", "Hyperliquid"), "ETH", "ETH",
             "https://app.hyperliquid.xyz/trade/ETH", "146021", "CME Ether",
             "https://www.cmegroup.com/markets/cryptocurrencies/ether/ether.volume.html", 1, 0, "", liquidations=True,
             only=("Binance", "Bybit", "Hyperliquid"), report=FINANCIAL)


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
def markets(key, base, only=()):
    """{symbol: (exchange, has long/short data, quote, OI is in units of the asset)} for every perpetual on it."""
    names = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    return {m["symbol"]: (names.get(m["exchange"], m["exchange"]), bool(m.get("has_long_short_ratio_data")),
                          (m.get("quote_asset") or "").upper(), m.get("oi_lq_vol_denominated_in") == "BASE_ASSET")
            for m in ca_get("/future-markets", key)
            if m.get("is_perpetual") and (m.get("base_asset") or "").upper() == base
            and names.get(m["exchange"]) in (only or WITH_DATA)}


@st.cache_data(ttl=300, show_spinner=False)
def ca_history(key, path, symbols, interval, span, in_usd=False):
    now = int(time.time())
    extra = {"convert_to_usd": "true"} if in_usd else {}
    data = ca_get(path, key, symbols=",".join(symbols), interval=interval, **{"from": now - span, "to": now}, **extra)
    return {x["symbol"]: x["history"] for x in data}


def to_time(values, unit):
    return pd.to_datetime(pd.Series(values, dtype="float64"), unit=unit, utc=True).dt.tz_convert(IST)


def coinalyze_oi(mkt, key, exchange, period, px):
    """Open interest in units of the asset (ounces, barrels), indexed by bar time."""
    bar, name, bars = PERIODS[period]
    mk = {s: m for s, m in markets(key, mkt.base, mkt.only).items() if exchange == "All" or m[0] == exchange}
    cols = {}
    for in_units in (True, False):
        syms = tuple(sorted(s for s, m in mk.items() if m[3] == in_units))
        if not syms:
            continue
        for sym, h in ca_history(key, "/open-interest-history", syms, name, bar * bars, not in_units).items():
            if h:
                x = pd.Series([p["c"] for p in h], index=[int(p["t"]) for p in h], dtype=float)
                cols.setdefault(mk[sym][0], []).append(x if in_units else x / px.reindex(x.index, method="nearest"))
    if not cols:
        return pd.Series(dtype=float)
    # fill gaps per contract before adding, so one late feed does not look like a drop
    wide = pd.concat({n: pd.concat(s, axis=1).sort_index().ffill().sum(axis=1, min_count=1)
                      for n, s in cols.items()}, axis=1).sort_index().ffill()
    big = [n for n in mkt.exchanges if n in wide]
    return wide.dropna(subset=big or None).sum(axis=1)  # start where every big exchange has data


def long_pct(mkt, key, rng):
    span, interval = RANGES[rng]
    syms = {}
    for s, (ex, has_ls, quote, _) in markets(key, mkt.ls_base, mkt.only).items():
        if has_ls and quote == "USDT":
            syms[s] = ex
    if not syms:
        return pd.DataFrame()
    data = ca_history(key, "/long-short-ratio-history", tuple(sorted(syms)), interval, span)
    return pd.concat([pd.DataFrame({"t": [p["t"] for p in h], "Exchange": syms[s], "Long %": [p["l"] for p in h],
                                    "Short %": [p["s"] for p in h], "L/S": [p["r"] for p in h]})
                      for s, h in data.items() if h] or [pd.DataFrame()])


def hl_post(**body):
    r = requests.post(HL, json=body, timeout=10)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=4, show_spinner=False)
def hl_live(coin):
    meta, ctxs = hl_post(type="metaAndAssetCtxs", **({"dex": coin.split(":")[0]} if ":" in coin else {}))
    i = next(i for i, a in enumerate(meta["universe"]) if a["name"] == coin)
    c = ctxs[i]
    px, oi = float(c["markPx"]), float(c["openInterest"])
    return {"t": time.time(), "px": px, "oi": oi, "usd": oi * px, "funding": float(c["funding"]) * 100,
            "chg": (px / float(c["prevDayPx"]) - 1) * 100, "vol": float(c["dayNtlVlm"])}


@st.cache_resource
def hl_samples(coin):
    return []  # Hyperliquid has no OI history, so readings are kept while the app is awake


@st.cache_data(ttl=300, show_spinner=False)
def recorded(market_id):
    """Readings saved every 15 minutes by .github/workflows/record.yml."""
    r = requests.get(f"{RECORDED}{market_id}_oi.csv", timeout=20)
    if r.status_code == 404:  # nothing saved yet
        return pd.DataFrame(columns=["t", "oi", "px"], dtype=float)
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text))


def hl_readings(mkt, key=None):
    """Coinalyze history where it covers Hyperliquid, else saved readings plus this app's own newer ones."""
    if key and "Hyperliquid" in mkt.only:
        px = price(mkt.coin, "15m")
        oi = coinalyze_oi(mkt, key, "Hyperliquid", "15m", px)
        return pd.DataFrame({"t": [min(t + PERIODS["15m"][0], time.time()) for t in oi.index], "oi": oi.values,
                             "px": px.reindex(oi.index, method="nearest").values})
    live = pd.DataFrame(hl_samples(mkt.coin), columns=["t", "oi", "px"])
    return pd.concat([x for x in (recorded(mkt.id), live) if len(x)] or [live]).astype(float).sort_values("t")


def hl_change(mkt, d, hours, key=None):
    """(OI change in %, same in USD) against the reading nearest that many hours ago, or (n/a, when it will be ready)."""
    h, want = hl_readings(mkt, key), d["t"] - hours * 3600
    near = h[(h["t"] - want).abs() <= 1800]
    if len(near):
        x = near.loc[(near["t"] - want).abs().idxmin()]
        gap = d["usd"] - x["oi"] * x["px"]
        return pct(d["usd"], x["oi"] * x["px"]), f"{'-' if gap < 0 else '+'}${short(abs(gap))}", "normal"
    ready = h["t"].min() + hours * 3600 if len(h) else 0
    when = f"ready {datetime.fromtimestamp(ready, IST):%d %b, %H:%M} IST" if ready > d["t"] else "no reading then"
    return "n/a", when, "off"


def hl_history(mkt, period):
    """Last reading per bar."""
    bar, _, bars = PERIODS[period]
    df = hl_readings(mkt)
    df = df.groupby(df["t"] // bar * bar).last().tail(bars)
    df.index = df.index.astype(int)
    return df


@st.cache_data(ttl=60, show_spinner=False)
def price(coin, period):
    bar, _, bars = PERIODS[period]
    now = int(time.time() * 1000)
    rows = hl_post(type="candleSnapshot", req={"coin": coin, "interval": period,
                                               "startTime": now - bar * bars * 1000, "endTime": now})
    return pd.Series([float(r["c"]) for r in rows], index=[int(r["t"]) // 1000 for r in rows], dtype=float)


@st.cache_data(ttl=1800, show_spinner=False)
def cme(report, code):
    fields = ["report_date_as_yyyy_mm_dd", "open_interest_all"] + [f for g in dict(report[1]).values() for f in g]
    r = requests.get(f"{CFTC}{report[0]}.json", params={"cftc_contract_market_code": code, "$select": ",".join(fields),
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
            return f"{x / d:,.{2 if abs(x) < 10 * d else 1}f}{u}"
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


def oi_price_chart(mkt, df):
    """Open interest as an area (right axis), price as a line (left axis), change per bar below."""
    d = dark()
    ink, faint, grid = ("#efefef", "#9c9c9c", "#303030") if d else ("#191919", "#666666", "#e7e7e7")
    up, down, line_color = ("#0aac23", "#eb6263", "#d5d5d5") if d else ("#008a17", "#dc3c3d", "#444444")
    x = to_time(df["t"], "s").dt.tz_localize(None)
    lo, hi = df["OI"].min(), df["OI"].max()
    pad = (hi - lo) * .12 or hi * .01
    plo, phi = df["Price"].min(), df["Price"].max()
    ppad = (phi - plo) * .08 or 1
    f = go.Figure()
    f.add_scatter(x=x, y=df["OI"], name="Open interest", line=dict(color=up, width=2), fill="tozeroy",
                  fillgradient=dict(type="vertical", start=lo - pad, stop=hi, colorscale=[[0, "rgba(10,172,35,.04)"], [1, "rgba(10,172,35,.45)"]]),
                  text=["$" + short(v) for v in df["OI"]], hovertemplate="%{text}", mode="lines")
    f.add_scatter(x=x, y=df["Price"], name=mkt.price, yaxis="y2", line=dict(color=line_color, width=1.6),
                  hovertemplate=f"$%{{y:,.{mkt.decimals}f}}")
    f.add_bar(x=x, y=df["Change"], name="OI change", yaxis="y3", hovertext=[f"{'+' if v >= 0 else '-'}${short(abs(v))}" for v in df["Change"].fillna(0)], marker=dict(
        color=[up if v >= 0 else down for v in df["Change"].fillna(0)], line_width=0), hovertemplate="%{hovertext}")
    for value, axis, side, text, line in ((df["OI"].iloc[-1], "y", 1, f"${short(df['OI'].iloc[-1])}", up),
                                          (df["Price"].iloc[-1], "y2", 0, f"${df['Price'].iloc[-1]:,.{mkt.tag_decimals}f}", line_color)):
        f.add_annotation(xref="paper", x=side, yref=axis, y=value, text=f"<b>{text}</b>", showarrow=False,
                         xanchor="left" if side else "right", bgcolor="#191919" if d else "#ffffff",
                         bordercolor=line, borderpad=3, font=dict(color=ink, size=13))
    axis = dict(showgrid=False, zeroline=False, tickfont=dict(color=faint, size=13), fixedrange=True)
    f.update_layout(
        height=620, margin=dict(l=80, r=80, t=36, b=56), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        hovermode="x unified", hoverlabel=dict(bgcolor="#262626" if d else "#ffffff", font=dict(color=ink, size=14)),
        legend=dict(orientation="h", x=0, y=1.08, font=dict(color=ink, size=14)), bargap=.15, uirevision="keep",
        xaxis=dict(tickfont=dict(color=faint, size=13), showgrid=False, anchor="y3", hoverformat="%d %b %Y, %H:%M",
                   spikecolor=faint, spikethickness=1, spikedash="dot"),
        yaxis=axis | dict(domain=[.24, 1], side="right", range=[lo - pad, hi + pad], showgrid=True, gridcolor=grid,
                          exponentformat="B", tickprefix="$"),
        yaxis2=axis | dict(overlaying="y", side="left", range=[plo - ppad, phi + ppad], tickformat=f",.{mkt.tag_decimals}f", tickprefix="$"),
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
def load_oi(mkt, key, ex, period):
    """(open interest in units of the asset, price, note), both indexed by bar time."""
    if ex == "Hyperliquid" and ex not in mkt.only:
        h = hl_history(mkt, period)
        return h["oi"], h["px"], f"Recorded by this dashboard about every 15 minutes since {mkt.since}."
    px = price(mkt.coin, period)
    names = sorted({m[0] for m in markets(key, mkt.base, mkt.only).values()}, key=lambda n: (n not in mkt.exchanges, n))
    names = [n.replace("Huobi", "HTX") for n in names]
    return coinalyze_oi(mkt, key, ex, period, px), px, (
        f"{', '.join(names[:-1])} and {names[-1]} added together, via Coinalyze. "
        f"Starts where {', '.join(mkt.exchanges)} all have data." if ex == "All" and len(names) > 1 else f"{ex}, via Coinalyze.")


def look_back(y, hours):
    """(now, then) for a true look-back of that many hours; then is None if there is no reading near it."""
    bar = PERIODS["15m"][0]  # a bar carries its start time but its closing value, so step one bar further back
    want = min(time.time(), y.index[-1] + bar) - hours * 3600 - bar
    past = y[(y.index <= want) & (y.index >= want - 3600)]
    return y.iloc[-1], past.iloc[-1] if len(past) else None


def section_oi(mkt, key):
    st.header(f"{mkt.title} open interest and price")
    a, b = st.columns(2)
    ex = a.segmented_control("Exchange", list(dict.fromkeys(["All", *mkt.exchanges, "Hyperliquid"])), default="All", key=f"{mkt.id}_oi_ex") or "All"
    period = b.segmented_control("Period", list(PERIODS), default="15m", key=f"{mkt.id}_oi_period") or "15m"
    try:
        oi, px, note = load_oi(mkt, key, ex, period)
        # look-backs always use 15-minute bars, whatever the chart shows
        oi15, px15, _ = (oi, px, note) if period == "15m" else load_oi(mkt, key, ex, "15m")
    except Exception as e:
        st.warning(f"Open interest not reachable right now: {e}")
        return
    if ex == "Hyperliquid" and len(oi) < 3:
        st.info("Hyperliquid publishes no open interest history, so this dashboard records its own every "
                f"15 minutes, from {mkt.since}. Not enough readings for this period yet: try a shorter one.")
        return
    if oi.empty or px.empty:
        st.info("No data returned for this choice.")
        return
    df = pd.DataFrame({"t": oi.index, "OI": oi.values})
    df["Price"] = px.reindex(df["t"], method="nearest").values
    df = df[df["t"] >= px.index[0]].reset_index(drop=True)
    df["OI"] *= df["Price"]  # shown in USD
    df["Change"] = df["OI"].diff()
    first, last = df.iloc[0], df.iloc[-1]
    with st.container(horizontal=True, gap="large"):
        st.metric("Open interest", f"${short(last['OI'])}", width="content")
        for hours in (4, 24):
            now, then = look_back(oi15 * px15.reindex(oi15.index, method="nearest"), hours) if len(oi15) else (None, None)
            gap = None if then is None else now - then
            st.metric(f"OI change, {hours}h", "n/a" if gap is None else pct(now, then), None if gap is None else
                      f"{'-' if gap < 0 else '+'}${short(abs(gap))}", width="content")
        now, then = look_back(px15, 24) if len(px15) else (last["Price"], None)
        st.metric(mkt.price, f"${last['Price']:,.{mkt.decimals}f}", None if then is None else f"{pct(now, then)} 24h", width="content")
        st.metric("OI over the chart", pct(last["OI"], first["OI"]), width="content")
        st.metric("Price over the chart", pct(last["Price"], first["Price"]), width="content")
    st.plotly_chart(oi_price_chart(mkt, df), width="stretch", theme=None, key=f"{mkt.id}_oi_{ex}_{period}",
                    config={"displaylogo": False, "modeBarButtonsToRemove": ["select2d", "lasso2d"]})
    st.caption(note + " Green area = open interest, right axis. Line = Hyperliquid price, left axis. Bars = change in "
               "open interest per period. Drag across the chart to zoom, double-click to reset.")


@st.fragment(run_every=5)
def live_price(mkt):
    try:
        d = hl_live(mkt.coin)
    except Exception:
        st.caption("Live price not reachable right now, retrying.")
        return
    up = d["chg"] >= 0
    color = ("#0aac23" if up else "#eb6263") if dark() else ("#008a17" if up else "#dc3c3d")
    st.html(f"<div style='font-size:1.3rem;font-weight:600'>{mkt.title}, live price</div>"
            f"<div style='display:flex;flex-wrap:wrap;align-items:baseline;column-gap:22px;line-height:1.15'>"
            f"<span style='font-size:clamp(3.2rem,9vw,5.5rem);font-weight:700;font-variant-numeric:tabular-nums'>"
            f"${d['px']:,.{mkt.decimals}f}</span>"
            f"<span style='font-size:1.8rem;font-weight:600;color:{color}'>{'▲' if up else '▼'} {d['chg']:+.2f}% 24h</span></div>")
    st.caption(f"Hyperliquid, read {datetime.fromtimestamp(d['t'], IST):%H:%M:%S} IST, refreshes every 5 seconds.")


def section_liquidations(mkt, key):
    """Positions the exchanges force-closed, in USD, over the last 1, 4, 12 and 24 hours."""
    mk = markets(key, mkt.base, mkt.only)
    data = ca_history(key, "/liquidation-history", tuple(sorted(mk)), "5min", DAY, True)
    rows = pd.DataFrame([(p["t"], p["l"], p["s"], mk[s][0]) for s, h in data.items() for p in h],
                        columns=["t", "Long", "Short", "Exchange"])
    st.subheader(f"{mkt.title} total liquidations")
    if rows.empty:
        st.info("No liquidation data returned.")
        return
    green, red, edge = ("#0aac23", "#eb6263", "#3a3a3a") if dark() else ("#008a17", "#dc3c3d", "#dcdcdc")

    def card(hours):
        x = rows[rows["t"] >= time.time() - hours * 3600]
        items = ((f"<b>{hours}h total</b>", x["Long"].sum() + x["Short"].sum(), "inherit"),
                 ("Long", x["Long"].sum(), green), ("Short", x["Short"].sum(), red))
        return f"<div style='border:1px solid {edge};border-radius:8px;padding:14px 20px'>" + "".join(
            f"<div style='display:flex;justify-content:space-between;font-size:1.15rem;line-height:1.9'>"
            f"<span>{name}</span><span style='color:{c};font-weight:600'>{usd(v)}</span></div>" for name, v, c in items) + "</div>"

    st.html("<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px'>"
            + "".join(card(h) for h in (1, 4, 12, 24)) + "</div>")
    names = [n.replace("Huobi", "HTX") for n in sorted(set(rows["Exchange"]))]
    st.caption(f"Positions force-closed by the exchange, in USD. {', '.join(names)}, via Coinalyze. "
               "Long = buyers closed out by a falling price. Short = sellers closed out by a rising price.")


@st.fragment(run_every=10)
def section_hl(mkt, key=None):
    st.header("Hyperliquid, live")
    try:
        d = hl_live(mkt.coin)
    except Exception as e:
        st.warning(f"Hyperliquid not reachable right now: {e}")
        return
    s = hl_samples(mkt.coin)
    if not s or d["t"] - s[-1]["t"] >= 55:
        s.append(d)
        del s[:-4320]
    with st.container(horizontal=True, gap="large"):
        st.metric("Open interest", usd(d["usd"]), width="content")
        for hours in (4, 24):
            try:
                value, gap, color = hl_change(mkt, d, hours, key)
            except Exception:
                value, gap, color = "n/a", "saved readings not reachable", "off"
            st.metric(f"OI change, {hours}h", value, gap, delta_color=color,
                      delta_arrow="auto" if color == "normal" else "off", width="content")
        st.metric("Price", f"${d['px']:,.{mkt.decimals}f}", f"{d['chg']:+.2f}% 24h", width="content")
        st.metric("Funding, per hour", f"{d['funding']:+.4f}%",
                  "longs pay shorts" if d["funding"] > 0 else "shorts pay longs",
                  delta_color="off", delta_arrow="off", width="content")
        st.metric("24h volume", usd(d["vol"]), width="content")
    st.caption(f"Read {datetime.fromtimestamp(d['t'], IST):%H:%M:%S} IST, refreshes every 10 seconds. Market {mkt.coin}. "
               f"[Open on Hyperliquid]({mkt.hl_url})")


def section_ls(mkt, key):
    st.header("Long / short, traders on exchanges")
    rng = st.segmented_control("Range", list(RANGES), default="7D", key=f"{mkt.id}_ls_range",
                               label_visibility="collapsed") or "7D"
    df = long_pct(mkt, key, rng)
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
    st.caption(f"Share of accounts that are long, from the exchanges via Coinalyze. Dashed line = 50/50. "
               "Counts accounts, not money, so it mostly shows small traders.")


def section_cme(mkt):
    st.header(f"Long / short, CME Group ({mkt.venue} futures)")
    try:
        df = cme(mkt.report, mkt.cftc)
    except Exception as e:
        st.warning(f"CFTC data unavailable: {e}")
        return
    cur, prev = df.iloc[-1], df.iloc[-2]
    groups = mkt.report[1]
    lead = next(iter(groups))
    lf, sf = groups[lead]
    lead = lead.split(" (")[0]
    a, b, c = st.columns(3)
    share = cur[lf] / (cur[lf] + cur[sf]) * 100
    a.metric(f"{lead}: long / short", f"{share:.1f}% / {100 - share:.1f}%",
             f"L/S {cur[lf] / cur[sf]:.2f}, {cur[lf] / cur[sf] - prev[lf] / prev[sf]:+.2f} vs last report",
             delta_color="off", delta_arrow="off")
    b.metric("Open interest, contracts", f"{cur['open_interest_all']:,.0f}",
             f"{cur['open_interest_all'] - prev['open_interest_all']:+,.0f} vs last report")
    c.metric("Positions as of", f"{cur['Date']:%d %b %Y}", f"previous {prev['Date']:%d %b %Y}",
             delta_color="off", delta_arrow="off")
    st.dataframe(pd.DataFrame([{
        "Trader group": g, "Long": cur[lo], "Short": cur[sh], "Net": cur[lo] - cur[sh],
        "Net change": (cur[lo] - cur[sh]) - (prev[lo] - prev[sh]), "L/S": cur[lo] / cur[sh] if cur[sh] else None}
        for g, (lo, sh) in groups.items()]), hide_index=True, width="stretch",
        column_config={k: st.column_config.NumberColumn(format="localized") for k in ("Long", "Short", "Net", "Net change")}
        | {"L/S": st.column_config.NumberColumn(format="%.2f")})
    years = {"1Y": 1, "5Y": 5, "All": 100}
    pick = st.segmented_control("Range", list(years), default="1Y", key=f"{mkt.id}_cme_range", label_visibility="collapsed") or "1Y"
    d = df[df["Date"] >= cur["Date"] - pd.Timedelta(days=min(365 * years[pick], 36500))]
    left, right = st.columns(2)
    with left:
        st.subheader(f"{lead}, % long")
        show(line(pd.DataFrame({"Time": d["Date"], "Long %": d[lf] / (d[lf] + d[sf]) * 100}), "Long %",
                  alt.Axis(title=None, labelExpr="datum.label + '%'"), ".1f", 220))
    with right:
        st.subheader("Open interest, contracts")
        show(line(pd.DataFrame({"Time": d["Date"], "Contracts": d["open_interest_all"]}), "Contracts",
                  alt.Axis(title=None, format="~s"), ",.0f", 220))
    st.caption("CME itself publishes no long/short ratio. This is the official CFTC count of who "
               f"holds {mkt.venue} futures, "
               "now released twice a week (Wednesday and Friday, US time). CME's own daily open interest is on "
               f"[its own page]({mkt.cme_url}).")


def render(mkt, key):
    def live():
        st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST. Exchange data refreshes every 5 minutes.")
        try:
            section_oi(mkt, key)
        except Exception as e:
            st.warning(f"Open interest unavailable: {e}")
        if mkt.liquidations:
            try:
                section_liquidations(mkt, key)
            except Exception as e:
                st.warning(f"Liquidations unavailable: {e}")

    def ls():
        try:
            section_ls(mkt, key)
        except Exception as e:
            st.warning(f"Long/short unavailable: {e}")

    # Emptying every slot first clears the previous market at once, so its figures never sit under the new name.
    top, oi, hl, options, ratio, futures = [st.empty() for _ in range(6)]
    with top.container():
        live_price(mkt)
    with oi.container():
        if key:
            st.fragment(live, run_every=300)()
        else:
            st.error("Add COINALYZE_API_KEY in Streamlit secrets to load exchange data.")
    with hl.container():
        section_hl(mkt, key)
    if mkt.mcx_options:
        with options.container():
            mcx.section()
    if key:
        with ratio.container():
            st.fragment(ls, run_every=300)()
    with futures.container():
        section_cme(mkt)
        st.caption("Not investment advice.")
