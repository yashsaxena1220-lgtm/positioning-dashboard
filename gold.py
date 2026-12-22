"""Gold (XAU) view: full open interest chart, live Hyperliquid OI, long/short, CME positioning."""
import time
from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import requests
import streamlit as st

IST = timezone(timedelta(hours=5, minutes=30))
CA = "https://api.coinalyze.net/v1"
CG = "https://open-api-v4.coinglass.com/api/futures"
HL = "https://api.hyperliquid.xyz/info"
CFTC = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
HL_COIN = "xyz:GOLD"
MAIN = ["Binance", "OKX", "Bybit"]
SERIES = MAIN + ["Other"]
WITH_DATA = set(MAIN) | {"Deribit", "Huobi", "Kraken"}  # Coinalyze lists more, but has no gold OI for them
DAY = 86400
# range: (seconds, Coinalyze interval, CoinGlass interval, Hyperliquid candle interval)
RANGES = {"24H": (DAY, "15min", "4h", "15m"), "7D": (7 * DAY, "1hour", "4h", "1h"),
          "30D": (30 * DAY, "4hour", "4h", "4h"), "All": (3 * 365 * DAY, "daily", "1d", "1d")}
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
    """{symbol: (exchange, has long/short data, quote)} for every XAU perpetual."""
    names = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    return {m["symbol"]: (names.get(m["exchange"], m["exchange"]), bool(m.get("has_long_short_ratio_data")),
                          (m.get("quote_asset") or "").upper())
            for m in ca_get("/future-markets", key)
            if m.get("is_perpetual") and (m.get("base_asset") or "").upper() == "XAU"
            and names.get(m["exchange"]) in WITH_DATA}


@st.cache_data(ttl=300, show_spinner=False)
def ca_history(key, path, symbols, interval, span):
    now = int(time.time())
    extra = {"convert_to_usd": "true"} if "open-interest" in path else {}
    data = ca_get(path, key, symbols=",".join(symbols), interval=interval, **{"from": now - span, "to": now}, **extra)
    return {x["symbol"]: x["history"] for x in data}


def to_time(values, unit):
    return pd.to_datetime(pd.Series(values, dtype="float64"), unit=unit, utc=True).dt.tz_convert(IST)


def oi_by_exchange(key, rng):
    """Wide table: time index, one USD column per exchange group."""
    span, interval = RANGES[rng][:2]
    mk = markets(key)
    cols = {}
    for sym, h in ca_history(key, "/open-interest-history", tuple(sorted(mk)), interval, span).items():
        if h:
            name = mk[sym][0] if mk[sym][0] in MAIN else "Other"
            cols.setdefault(name, []).append(pd.Series([p["c"] for p in h], index=[p["t"] for p in h], dtype=float))
    if not cols:
        return pd.DataFrame()
    # fill gaps per contract before adding, so one late feed does not look like a drop
    wide = {n: pd.concat(s, axis=1).sort_index().ffill().sum(axis=1) for n, s in cols.items()}
    df = pd.concat(wide, axis=1).sort_index().ffill().fillna(0)
    return df[[c for c in SERIES if c in df]]


def long_pct(key, rng):
    span, interval = RANGES[rng][:2]
    syms = {}
    for s, (ex, has_ls, quote) in markets(key).items():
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
def hl_candles(interval, span):
    now = int(time.time() * 1000)
    rows = hl_post(type="candleSnapshot", req={"coin": HL_COIN, "interval": interval,
                                               "startTime": now - span * 1000, "endTime": now})
    return pd.DataFrame({"Time": to_time([r["t"] for r in rows], "ms"), "Price": [float(r["c"]) for r in rows]})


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


def pct(new, old):
    return f"{(new / old - 1) * 100:+.2f}%" if old else None


def time_axis():
    return alt.X("Time:T", title=None)


USD_AXIS = alt.Axis(title=None, labelExpr="'$' + replace(format(datum.value, '.3~s'), 'G', 'B')", tickCount=5)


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


def stacked(df):
    pal = palette()
    wide = df.reset_index(names="t")
    wide["Time"] = to_time(wide["t"], "s")
    names = list(df.columns)
    wide["Total"] = wide[names].sum(axis=1)
    long = wide.melt(["Time"], names, "Exchange", "OI")
    long["o"] = long["Exchange"].map({n: i for i, n in enumerate(SERIES)})
    hover = alt.selection_point(on="pointermove", nearest=True, encodings=["x"], empty=False)
    area = alt.Chart(long).mark_area(stroke="#191919" if dark() else "#ffffff", strokeWidth=1).encode(
        x=time_axis(), y=alt.Y("OI:Q", stack=True, axis=USD_AXIS), order="o:Q",
        color=alt.Color("Exchange:N", scale=alt.Scale(domain=names, range=[pal[n] for n in names]),
                        legend=alt.Legend(orient="top", title=None)))
    rule = alt.Chart(wide).mark_rule(color="#888").encode(
        x=time_axis(), opacity=alt.condition(hover, alt.value(.8), alt.value(0)),
        tooltip=[alt.Tooltip("Time:T", format="%d %b %Y %H:%M"), alt.Tooltip("Total:Q", format="$,.0f")]
        + [alt.Tooltip(f"{n}:Q", format="$,.0f") for n in names]).add_params(hover)
    return (area + rule).properties(height=380)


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
def section_oi(key, cg_key):
    st.header("Open interest by exchange")
    rng = st.segmented_control("Range", list(RANGES), default="7D", key="oi_range", label_visibility="collapsed") or "7D"
    span, _, cg_int, hl_int = RANGES[rng]
    drawn = False
    if cg_key:
        try:
            rows = cg_history(cg_key, "/open-interest/aggregated-history", symbol="XAU", interval=cg_int, limit=1000)
            d = pd.DataFrame({"Time": to_time([r["time"] for r in rows], "ms"), "OI": [float(r["close"]) for r in rows]})
            d = d[d["Time"] >= pd.Timestamp.now(IST) - pd.Timedelta(seconds=span)]
            st.metric("Total open interest", usd(d["OI"].iloc[-1]), f"{pct(d['OI'].iloc[-1], d['OI'].iloc[0])} over {rng}")
            show(line(d, "OI", USD_AXIS, "$,.0f", 380, zero=True))
            st.caption("Source: CoinGlass API, every exchange it tracks.")
            drawn = True
        except Exception as e:
            st.warning(f"CoinGlass API: {e}. Showing exchange data from Coinalyze instead.")
    if not drawn:
        df = oi_by_exchange(key, rng)
        if df.empty:
            st.info("No open interest returned for this range.")
            return
        total = df.sum(axis=1)
        cols = st.columns(1 + len(df.columns))
        partial = rng == "All"  # exchanges join at different dates, so a % change would mislead
        cols[0].metric("Total", usd(total.iloc[-1]),
                       None if partial else f"{pct(total.iloc[-1], total.iloc[0])} over {rng}")
        for c, n in zip(cols[1:], df.columns):
            c.metric(n, usd(df[n].iloc[-1]), None if partial else pct(df[n].iloc[-1], df[n].iloc[0]))
        show(stacked(df))
        others = sorted({v[0] for v in markets(key).values()} - set(MAIN))
        st.caption(f"XAU perpetuals in USD, via Coinalyze. Other = {', '.join(others) or 'none'}. "
                   "CoinGlass also counts MEXC, Gate, Bitget and Hyperliquid, so its total is higher. "
                   + ("The step up in July 2026 is where Binance history begins, not new money. " if partial else "") +
                   "[Open the CoinGlass chart](https://www.coinglass.com/open-interest/XAU)")
    try:
        px = hl_candles(hl_int, span)
        st.subheader("Gold price, same period")
        show(line(px, "Price", alt.Axis(title=None, format="$,.0f", tickCount=4), "$,.1f", 170))
        st.caption("OI up with price up: new longs driving. OI up with price down: new shorts driving. "
                   "OI down: positions closing. Price is Hyperliquid's gold contract.")
    except Exception as e:
        st.caption(f"Price chart unavailable: {e}")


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
    a, b, c, e = st.columns(4)
    a.metric("Open interest", usd(d["usd"]), f"{d['oi']:,.0f} oz", delta_color="off", delta_arrow="off")
    b.metric("Price", f"${d['px']:,.1f}", f"{d['chg']:+.2f}% 24h")
    c.metric("Funding, per hour", f"{d['funding']:+.4f}%", "longs pay shorts" if d["funding"] > 0 else "shorts pay longs",
             delta_color="off", delta_arrow="off")
    e.metric("24h volume", usd(d["vol"]))
    if len(s) > 4:
        show(line(pd.DataFrame({"Time": to_time([x["t"] for x in s], "s"), "OI": [x["usd"] for x in s]}),
                  "OI", USD_AXIS, "$,.0f", 170))
    st.caption(f"Read {datetime.fromtimestamp(d['t'], IST):%H:%M:%S} IST, refreshes every 10 seconds. Market xyz:GOLD. "
               "Hyperliquid publishes only the current figure, so the line builds up while this page is open. "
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


def render(key, cg_key=None):
    def live():
        st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST. Exchange data refreshes every 5 minutes.")
        try:
            section_oi(key, cg_key)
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
