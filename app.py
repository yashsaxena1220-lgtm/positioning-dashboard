"""
Positioning Dashboard: Gold, Silver, WTI, Brent, BTC, ETH

1. Crypto (BTC, ETH): Binance, Bybit perps via Coinalyze.
   Long/short, open interest, funding rate: now + 4h / 24h / 7d.
2. CME official (COMEX gold, silver; NYMEX WTI): CFTC Commitments of Traders.
   CME publishes no live long/short and no funding rate; positions come out twice a week.
3. Live proxy for metals and oil: Binance perps (gold, silver, WTI, Brent), same windows as crypto.

Needs COINALYZE_API_KEY in Streamlit secrets.
"""
import time
from datetime import datetime, timedelta, timezone

import requests
import streamlit as st

import market

IST = timezone(timedelta(hours=5, minutes=30))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "application/json"}
CA = "https://api.coinalyze.net/v1"

# asset: base-asset names Coinalyze may use
BASES = {
    "Bitcoin": ["BTC"],
    "Ethereum": ["ETH"],
    "Gold": ["XAU", "PAXG", "XAUT"],
    "Silver": ["XAG"],
    "WTI Crude": ["CL", "WTI", "USOIL"],
    "Brent Crude": ["BZ", "BRENTOIL", "BRENT", "UKOIL"],
}
CRYPTO_EX = ["Binance", "Bybit"]
PROXY = ["Gold", "Silver", "WTI Crude", "Brent Crude"]  # Binance perps
COT = {  # asset: (CFTC code, venue)
    "Gold": ("088691", "COMEX"),
    "Silver": ("084691", "COMEX"),
    "WTI Crude": ("067651", "NYMEX"),
}
WINDOWS = [("4h", 4), ("24h", 24), ("7d", 168)]

st.set_page_config(page_title="Positioning Dashboard", layout="wide")


# ---------------- data ----------------
def ca_key(name="COINALYZE_API_KEY"):
    try:
        return st.secrets.get(name)
    except Exception:
        return None


def ca_get(path, key, **params):
    for _ in range(3):
        r = requests.get(CA + path, params=params, headers={"api_key": key}, timeout=20)
        if r.status_code == 429:  # rate limit: wait as told, then retry
            time.sleep(min(int(r.headers.get("Retry-After", "5")), 30))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def is_base(m, bases):
    b = (m.get("base_asset") or "").upper()
    sym = (m.get("symbol") or "").upper()
    return b in bases or any(sym.startswith(x + s) for x in bases for s in ("USDT", "-USDT", "_USDT"))


@st.cache_data(ttl=3600)
def pick_markets(key, wanted):
    """wanted: tuple of (asset, exchange). Returns {(asset, exchange): symbol} for USDT perps."""
    exchanges = {e["code"]: e["name"] for e in ca_get("/exchanges", key)}
    markets = ca_get("/future-markets", key)
    out = {}
    for asset, exname in wanted:
        bases = BASES[asset]
        cands = [m for m in markets
                 if m.get("is_perpetual") and is_base(m, bases)
                 and (m.get("quote_asset") or "").upper() == "USDT"
                 and exname.lower() == exchanges.get(m["exchange"], "").lower()]
        if cands:
            cands.sort(key=lambda m: (0 if m.get("has_long_short_ratio_data") else 1,
                                      bases.index((m.get("base_asset") or "").upper())
                                      if (m.get("base_asset") or "").upper() in bases else 9))
            out[(asset, exname)] = cands[0]["symbol"]
    return out


@st.cache_data(ttl=300)
def history(key, symbols):
    """1-hour history for the last 7 days: open interest (USD), long/short, funding."""
    now = int(time.time())
    p = dict(symbols=",".join(symbols), interval="1hour", **{"from": now - 7 * 86400 - 7200, "to": now})
    oi = {x["symbol"]: x["history"] for x in ca_get("/open-interest-history", key, convert_to_usd="true", **p)}
    ls = {x["symbol"]: x["history"] for x in ca_get("/long-short-ratio-history", key, **p)}
    fr = {x["symbol"]: x["history"] for x in ca_get("/funding-rate-history", key, **p)}
    return oi, ls, fr


@st.cache_data(ttl=1800)
def cot(code):
    rows = requests.get("https://publicreporting.cftc.gov/resource/72hh-3qpy.json",
                        params={"cftc_contract_market_code": code,
                                "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 20},
                        headers=UA, timeout=15).json()
    out = []
    for r in rows:
        L, S = float(r["m_money_positions_long_all"]), float(r["m_money_positions_short_all"])
        out.append({"date": r["report_date_as_yyyy_mm_dd"][:10], "oi": float(r["open_interest_all"]),
                    "long": L, "short": S, "ls": L / S if S else None})
    return out


def value_at(hist, field, ts):
    """Last value at or before ts."""
    pts = [h for h in hist if h["t"] <= ts]
    return (pts[-1] if pts else hist[0])[field] if hist else None


def avg_since(hist, field, ts):
    pts = [h[field] for h in hist if h["t"] >= ts]
    return sum(pts) / len(pts) if pts else None


def metrics(oi, ls, fr):
    now = int(time.time())
    m = {}
    if ls:
        m["ls"] = ls[-1]["r"]
        m["long"], m["short"] = ls[-1]["l"], ls[-1]["s"]
        for k, h in WINDOWS:
            m[f"ls_{k}"] = m["ls"] - value_at(ls, "r", now - h * 3600)
    if oi:
        m["oi"] = oi[-1]["c"]
        for k, h in WINDOWS:
            past = value_at(oi, "c", now - h * 3600)
            m[f"oi_{k}"] = (m["oi"] / past - 1) * 100 if past else None
    if fr:
        m["fr"] = fr[-1]["c"]
        for k, h in WINDOWS:
            m[f"fr_{k}"] = avg_since(fr, "c", now - h * 3600)
    return m


# ---------------- formatting ----------------
GREEN, RED, AMBER = "#16a34a", "#dc2626", "#ca8a04"


def usd(x):
    for u, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if x >= d:
            return f"${x/d:.2f}{u}"
    return f"${x:,.0f}"


def colored(v, fmt, suffix=""):
    if v is None:
        return "<span class='na'>n/a</span>"
    c = GREEN if v > 0 else RED if v < 0 else "inherit"
    arrow = "&#9650;" if v > 0 else "&#9660;" if v < 0 else ""
    return f"<span style='color:{c};font-weight:700'>{arrow} {fmt.format(v)}{suffix}</span>"


def lean(r):
    if r is None:
        return ""
    c, t = (GREEN, "Long") if r > 1.1 else (RED, "Short") if r < 0.9 else (AMBER, "Neutral")
    return f"<span style='color:{c};font-weight:700'>{t}</span>"


CSS = """<style>
.dt{width:100%;border-collapse:collapse;font-size:19px}
.dt th{font-size:15px;text-align:left;padding:8px 10px;border-bottom:2px solid #888;white-space:nowrap}
.dt th.grp{text-align:center;border-bottom:1px solid #888;font-size:16px}
.dt td{padding:7px 10px;border-bottom:1px solid rgba(128,128,128,.25);white-space:nowrap}
.dt tr.first td{border-top:2px solid rgba(128,128,128,.6)}
.dt .na{opacity:.45;font-size:15px}
.wrap{overflow-x:auto}
</style>"""
NA = "<span class=na>n/a</span>"


def live_table(rows):
    head1 = ("<tr><th rowspan=2>Asset</th><th rowspan=2>Exchange</th>"
             "<th class=grp colspan=6>Long / short (accounts)</th>"
             "<th class=grp colspan=4>Open interest</th>"
             "<th class=grp colspan=4>Funding rate (%)</th></tr>")
    head2 = ("<tr><th>L/S</th><th>Long % / Short %</th><th>Lean</th><th>4h chg</th><th>24h chg</th><th>7d chg</th>"
             "<th>Now</th><th>4h</th><th>24h</th><th>7d</th>"
             "<th>Now</th><th>4h avg</th><th>24h avg</th><th>7d avg</th></tr>")
    body = []
    for asset, ex, m, first in rows:
        cls = " class=first" if first else ""
        if m is None:
            body.append(f"<tr{cls}><td><b>{asset if first else ''}</b></td><td>{ex}</td>"
                        f"<td colspan=14 class=na>not listed on Coinalyze</td></tr>")
            continue
        pct = (f"<span style='color:{GREEN};font-weight:700'>{m['long']:.1f}%</span> / "
               f"<span style='color:{RED};font-weight:700'>{m['short']:.1f}%</span>") if "long" in m else NA
        cells = [f"{m['ls']:.2f}" if "ls" in m else NA, pct, lean(m.get("ls"))]
        cells += [colored(m.get(f"ls_{k}"), "{:+.2f}") for k, _ in WINDOWS]
        cells += [usd(m["oi"]) if "oi" in m else NA]
        cells += [colored(m.get(f"oi_{k}"), "{:+.2f}", "%") for k, _ in WINDOWS]
        cells += [colored(m.get("fr"), "{:+.4f}")]
        cells += [colored(m.get(f"fr_{k}"), "{:+.4f}") for k, _ in WINDOWS]
        body.append(f"<tr{cls}><td><b>{asset if first else ''}</b></td><td>{ex}</td>"
                    + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return f"{CSS}<div class=wrap><table class=dt><thead>{head1}{head2}</thead><tbody>{''.join(body)}</tbody></table></div>"


def cot_table():
    head = ("<tr><th>Asset</th><th>Exchange</th><th>Funds L/S</th><th>Lean</th><th>Long % / Short %</th>"
            "<th>L/S vs last report</th><th>L/S vs ~1 month</th><th>Open interest (contracts)</th>"
            "<th>OI vs last report</th><th>OI vs ~1 month</th><th>4h / 24h</th><th>Funding</th><th>Report date</th></tr>")
    body = []
    for asset, (code, venue) in COT.items():
        try:
            r = cot(code)
            cur, prev = r[0], r[1]
            cutoff = f"{datetime.fromisoformat(cur['date']) - timedelta(days=28):%Y-%m-%d}"
            month = next((x for x in r if x["date"] <= cutoff), r[-1])
            cells = [f"{cur['ls']:.2f}", lean(cur["ls"]),
                     f"<span style='color:{GREEN};font-weight:700'>{cur['long'] / (cur['long'] + cur['short']) * 100:.1f}%</span> / "
                     f"<span style='color:{RED};font-weight:700'>{cur['short'] / (cur['long'] + cur['short']) * 100:.1f}%</span>",
                     colored(cur["ls"] - prev["ls"], "{:+.2f}"), colored(cur["ls"] - month["ls"], "{:+.2f}"),
                     f"{cur['oi']:,.0f}",
                     colored((cur["oi"] / prev["oi"] - 1) * 100, "{:+.2f}", "%"),
                     colored((cur["oi"] / month["oi"] - 1) * 100, "{:+.2f}", "%"),
                     "<span class=na>not published by CME</span>", "<span class=na>none on CME futures</span>",
                     cur["date"]]
        except Exception as e:
            cells = [f"<span class=na>CFTC unavailable ({e})</span>"] + [""] * 10
        body.append(f"<tr class=first><td><b>{asset}</b></td><td>{venue}</td>"
                    + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return f"{CSS}<div class=wrap><table class=dt><thead>{head}</thead><tbody>{''.join(body)}</tbody></table></div>"


# ---------------- page ----------------
st.title("Positioning Dashboard")
view = st.segmented_control("Market", ["Gold", "Silver", "Crude oil", "Bitcoin", "Ethereum", "Other markets"], default="Gold", label_visibility="collapsed") or "Gold"
PAGES = {"Gold": market.GOLD, "Silver": market.SILVER, "Crude oil": market.WTI, "Bitcoin": market.BTC, "Ethereum": market.ETH}
if view in PAGES:
    market.render(PAGES[view], ca_key())
    st.stop()


@st.fragment(run_every=300)
def live():
    key = ca_key()
    st.caption(f"Updated {datetime.now(IST):%d %b %Y %H:%M:%S} IST · refreshes every 5 min")
    if not key:
        st.error("Add COINALYZE_API_KEY in Streamlit secrets to load live data.")
        return
    wanted = tuple([(a, e) for a in ("Bitcoin", "Ethereum") for e in CRYPTO_EX] +
                   [(a, "Binance") for a in PROXY])
    try:
        syms = pick_markets(key, wanted)
        oi, ls, fr = history(key, tuple(sorted(set(syms.values()))))
    except Exception as e:
        st.error(f"Coinalyze error: {e}")
        return

    def rows_for(pairs):
        rows, last = [], None
        for asset, ex in pairs:
            sym = syms.get((asset, ex))
            m = metrics(oi.get(sym), ls.get(sym), fr.get(sym)) if sym else None
            rows.append((asset, ex, m, asset != last))
            last = asset
        return rows

    st.subheader("1. Bitcoin & Ethereum: Binance, Bybit")
    st.markdown(live_table(rows_for([(a, e) for a in ("Bitcoin", "Ethereum") for e in CRYPTO_EX])),
                unsafe_allow_html=True)
    st.caption("L/S = accounts long ÷ accounts short (all traders). Lean: above 1.1 Long, below 0.9 Short. "
               "L/S chg = change in the ratio. OI = open positions in USD and % change. "
               "Funding = rate per funding period, in %; positive means longs pay shorts.")

    st.subheader("2. Live proxy for metals & oil: Binance perps")
    st.markdown(live_table(rows_for([(a, "Binance") for a in PROXY])), unsafe_allow_html=True)
    st.caption("These are Binance perpetual contracts that track COMEX gold and silver, NYMEX WTI and ICE Brent. "
               "They are the only source of 4h / 24h / 7d long/short, open interest and funding for these assets. "
               "Traders here are mostly retail, not CME funds.")


live()

st.subheader("3. CME official: gold, silver (COMEX), WTI (NYMEX)")
st.markdown(cot_table(), unsafe_allow_html=True)
st.caption("Source: CFTC Commitments of Traders, managed money (funds), futures only. CME does not publish a live "
           "long/short ratio, publishes open interest once a day, and has no funding rate (futures expire instead). "
           "Positions come out twice a week, so 4h and 24h figures do not exist for CME.")
st.caption("Not investment advice.")
