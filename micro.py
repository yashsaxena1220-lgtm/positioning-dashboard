"""CME Micro WTI crude (MCL): daily volume bars and open interest line, like the chart on CME's own page.
CME does not allow its page to be read by a program, so the figures come from FinzData (free key, last 30 days)."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import streamlit as st

import display
import mcx

API = "https://api.finzdata.com/v1/futures/"
PAGE = "https://www.cmegroup.com/markets/energy/crude-oil/micro-wti-crude-oil.volume.html"
DAYS = 45

HTML = """<div class="keys"><i class="vol"></i>Volume<i class="oi"></i>Open interest<i class="px"></i>Price</div><div class="plot"></div>"""
CSS = """
:host { display: block; }
.keys { font: 1rem "Source Sans", "Source Sans Pro", sans-serif; }
.keys i { display: inline-block; margin-right: 7px; }
.keys i.vol { width: 14px; height: 14px; vertical-align: -1px; }
.keys i.oi, .keys i.px { width: 28px; height: 6px; border-radius: 3px; margin-left: 20px; vertical-align: 3px; }
.plot { width: 100%; height: 480px; }
"""
JS = r"""
const LIB = "https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.esm.min.js";
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const full = v => v == null ? "awaiting FinzData" : Math.round(v).toLocaleString("en-US");
const brief = v => v >= 1000 ? (v / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 }) + "K" : String(v);

function options(d, width) {
  const c = d.colors, k = parseFloat(getComputedStyle(document.documentElement).fontSize) / 16 * (width < 560 ? .8 : 1), f = n => Math.round(n * k);
  const day = s => { const [y, m, n] = s.split("-"); return +n + " " + MON[m - 1]; };
  const axis = (position, name, o) => Object.assign({ position, name, nameLocation: "end", nameGap: f(14), splitNumber: 5, axisLine: { show: false }, axisTick: { show: false },
    nameTextStyle: { color: c.ink, fontSize: f(14), fontWeight: 600, align: position === "left" ? "left" : "right", padding: position === "left" ? [0, 0, 0, -f(48)] : [0, -f(48), 0, 0] },
    axisLabel: { color: c.faint, fontSize: f(14.5), formatter: brief }, splitLine: { show: false }, axisPointer: { show: false } }, o);
  const wide = width >= 560;  // phones: no room for a third scale, the price is in the hover box
  return {
    animation: false, textStyle: { fontFamily: '"Source Sans", "Source Sans Pro", sans-serif' },
    grid: { left: f(58), right: f(wide ? 128 : 58), top: f(46), bottom: f(34) },
    tooltip: { trigger: "axis", confine: true, backgroundColor: c.bg, borderColor: c.faint, borderWidth: 1, padding: [f(10), f(14)],
      textStyle: { color: c.ink, fontSize: f(18), lineHeight: f(27) }, axisPointer: { type: "line", lineStyle: { color: c.ink, type: "dashed", width: 1.5 } },
      formatter: ps => { const i = ps[0].dataIndex, chg = d.chg[i];
        const row = (dot, name, val) => `<div style="display:flex;gap:${f(22)}px;justify-content:space-between;align-items:baseline"><span><span style="color:${dot}">&#9679;</span> ${name}</span><b style="font-size:${f(21)}px">${val}</b></div>`;
        return `<div style="margin-bottom:4px;font-weight:600">${day(d.day[i])} ${d.day[i].slice(0, 4)}</div>` + row(c.price, "Price", d.px[i] == null ? "n/a" : "$" + d.px[i].toFixed(2)) +
          row(c.vol, "Volume", full(d.vol[i])) + row(c.oi, "Open interest", full(d.oi[i])) + (chg == null ? "" : row("transparent", "OI change", (chg < 0 ? "-" : "+") + full(Math.abs(chg)))); } },
    xAxis: { type: "category", data: d.day, axisTick: { show: false }, axisLine: { lineStyle: { color: c.grid } },
      axisLabel: { color: c.faint, fontSize: f(13.5), hideOverlap: true, formatter: day } },
    yAxis: [axis("left", "Volume", { splitLine: { show: true, lineStyle: { color: c.grid } } }), axis("right", "Open interest", {}),
      axis("right", "Price", { show: wide, scale: true, offset: f(76), nameTextStyle: { color: c.ink, fontSize: f(14), fontWeight: 600, align: "left" }, axisLabel: { color: c.price, fontSize: f(14.5), fontWeight: 600, formatter: v => "$" + v } })],
    series: [
      { name: "Volume", type: "bar", yAxisIndex: 0, data: d.vol, barWidth: "62%", itemStyle: { color: c.vol, borderRadius: [3, 3, 0, 0] } },
      { name: "Open interest", type: "line", yAxisIndex: 1, data: d.oi, connectNulls: true, symbol: "circle", symbolSize: 10,
        lineStyle: { color: c.oi, width: 6, cap: "round", join: "round" }, itemStyle: { color: c.oi, borderColor: c.bg, borderWidth: 1.5 } },
      { name: "Price", type: "line", yAxisIndex: 2, data: d.px, connectNulls: true, symbol: "circle", symbolSize: 8,
        lineStyle: { color: c.price, width: 4, cap: "round", join: "round" }, itemStyle: { color: c.price, borderColor: c.bg, borderWidth: 1.5 } }]
  };
}

export default function (component) {
  const { data, parentElement: root } = component, box = root.querySelector(".plot"), c = data.colors;
  root.querySelector(".keys").style.color = c.ink;
  root.querySelector(".vol").style.background = c.vol;
  root.querySelector(".oi").style.background = c.oi;
  root.querySelector(".px").style.background = c.price;
  box._data = data;
  const draw = () => box._chart && box._chart.setOption(options(box._data, box.clientWidth), true);
  if (box._chart) draw();
  else if (!box._loading) box._loading = import(LIB).then(lib => {
    if (box._gone) return;
    box._chart = lib.init(box, null, { renderer: "canvas" });
    box._size = new ResizeObserver(() => box._chart.resize()); box._size.observe(box);
    window.addEventListener("dashboard-text-size", box._redraw = draw);
    draw();
  }).catch(() => { box.textContent = "The chart could not load. Check the connection and reload the page."; });
  return () => { box._gone = true; window.removeEventListener("dashboard-text-size", box._redraw); if (box._size) box._size.disconnect(); if (box._chart) box._chart.dispose(); box._chart = null; };
}
"""
mount = st.components.v2.component("micro_volume_oi", html=HTML, css=CSS, js=JS)


class FinzError(Exception):
    """Its text is safe to show."""


def get(path, key, **params):
    try:
        r = requests.get(API + path, params={"root": "MCL", "format": "json", **params}, headers={"X-API-Key": key}, timeout=20)
    except requests.RequestException:
        raise FinzError("no connection") from None
    if r.status_code != 200:
        raise FinzError({401: "the key was not accepted, check FINZDATA_KEY in Secrets", 403: "the plan does not include this data",
                         429: "today's free limit is used up"}.get(r.status_code, f"error {r.status_code}"))
    return r.json().get("data") or []


def tidy(rows):
    d = pd.DataFrame(rows)
    d = d.rename(columns={"settle": "close", "settlement": "close", "symbol": "contract", "openinterest": "open_interest"})
    missing = {"date", "close", "volume", "open_interest"} - set(d.columns)
    if missing:
        raise FinzError("the reply had no " + ", ".join(sorted(missing)))
    if "contract" not in d:
        d["contract"] = "MCL"
    d["date"] = d["date"].astype(str).str[:10]
    for c in ("close", "volume", "open_interest"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    return d.drop_duplicates(["date", "contract"])


@st.cache_data(ttl=1800, show_spinner=False)
def read(key):
    """(one row per day over all contract months, whether every month was counted, months with open interest on the newest day, months that day)."""
    start = f"{datetime.now(timezone.utc) - timedelta(days=DAYS):%Y-%m-%d}"
    try:
        d = tidy(get("daily", key, start=start, limit=10000))
    except FinzError as e:
        if not str(e).startswith("error 4"):
            raise
        d = pd.DataFrame()
    if d.empty or d["contract"].nunique() < 3:  # it gave only the front month: ask for each month by name
        rows = []
        for x in get("contracts", key):
            last = max((str(v)[:10] for k, v in x.items() if "last" in k or "end" in k), default="9999")
            name = x.get("contract") or x.get("symbol")
            if name and last >= start and len(rows) < 20000:
                rows += [{"contract": name, **r} for r in get("daily", key, contract=name, start=start)]
        if rows:
            d = tidy(rows)
    if d.empty:
        raise FinzError("no rows in the reply")
    newest = d[d["date"] == d["date"].max()]
    return daily(d), d["contract"].nunique() >= 3, int((newest["open_interest"] > 0).sum()), len(newest)


def daily(d):
    main = d.loc[d.dropna(subset=["volume"]).groupby("date")["volume"].idxmax()].set_index("date")
    out = pd.DataFrame({"Volume": d.groupby("date")["volume"].sum(min_count=1), "OI": d.groupby("date")["open_interest"].sum(min_count=1)})
    out["Price"], out["Contract"] = main["close"], main["contract"]
    # open interest is published after volume, so the newest day can still be empty
    out.loc[(main["open_interest"].fillna(0) <= 0).reindex(out.index, fill_value=True), "OI"] = float("nan")
    return out[out["Volume"] > 0].sort_index()


def section():
    st.subheader("Micro WTI crude futures (MCL): daily volume and open interest")
    key = mcx.secret("FINZDATA_KEY")
    if not key:
        st.info("Not connected yet. Get a free key at finzdata.com, then add FINZDATA_KEY in the app's Secrets.")
        return
    try:
        d, every, have, months = read(key)
    except FinzError as e:
        st.warning(f"Micro WTI data not available right now ({e}).")
        return
    except Exception as e:
        st.warning(f"Micro WTI data not available right now ({type(e).__name__}).")
        return
    day = lambda x: f"{datetime.fromisoformat(x):%d %b}"
    done = d["OI"].dropna().index
    if len(done) and done[-1] < d.index[-1]:
        st.info(f"Open interest is in up to {day(done[-1])}. FinzData has sent the {day(d.index[-1])} volume, but its open interest for only {have} of "
                f"{months} contract months. The point fills in by itself once FinzData adds it. Until then, see [CME's own page]({PAGE}).")
    if not st.session_state.get("mcx_ok"):  # FinzData's free plan is for personal use, so the figures are not public
        st.info("Enter the PIN in the MCX section above to see this graph.")
        return
    show(d)
    last = d.iloc[-1]
    st.caption(f"All contract months added up{'' if every else ' where available (main month only today)'}. Price is the daily close of the "
               f"most traded month, now {last['Contract']}. One contract is 100 barrels. Daily figures, latest {datetime.fromisoformat(d.index[-1]):%d %b %Y}. "
               f"Data provided by FinzData. Compare with [CME's own page]({PAGE}).")


def show(d):
    dark = display.dark()
    colors = (dict(ink="#ffffff", faint="#d6d5d1", grid="#383734", bg="#171614", vol="#3f7fd6", oi="#22e06a", price="#ff4d4d") if dark else
              dict(ink="#111111", faint="#3f3f3f", grid="#e4e4e4", bg="#ffffff", vol="#8db4e8", oi="#007a14", price="#e01020"))
    blank = lambda s: [None if v != v else float(v) for v in s]
    mount(key="micro_wti", height="content", data={"day": d.index.tolist(), "vol": blank(d["Volume"]), "oi": blank(d["OI"]),
                                                   "px": blank(d["Price"]), "chg": blank(d["OI"].diff()), "colors": colors})
