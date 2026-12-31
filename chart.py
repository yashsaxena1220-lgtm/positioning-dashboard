"""Open interest and price chart with zoom: mouse wheel, drag, slider and buttons."""
import streamlit as st

import display

HTML = """
<div class="bar"><span class="keys"><i class="oi"></i>Open interest<i class="px"></i><b></b></span>
<span><button data-z="in" title="Zoom in">+</button><button data-z="out" title="Zoom out">&minus;</button><button data-z="all">Reset</button></span></div>
<div class="plot"></div>
"""
CSS = """
:host { display: block; }
.bar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
       font: 1rem "Source Sans", "Source Sans Pro", sans-serif; }
.keys i { display: inline-block; width: 22px; height: 0; border-top: 4px solid; margin: 0 7px 4px 0; }
.keys i.px { margin-left: 18px; border-top-width: 4px; }
.keys b { font-weight: 400; }
button { font: inherit; color: inherit; background: transparent; border: 1px solid #8886; border-radius: 6px;
         min-width: 2.3em; min-height: 2.1em; padding: 0 10px; margin-left: 6px; cursor: pointer; }
button:hover { background: #8882; }
.plot { width: 100%; height: 600px; }
"""
JS = r"""
const LIB = "https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.esm.min.js";
const brief = v => { const a = Math.abs(v);
  for (const [u, d] of [["B", 1e9], ["M", 1e6], ["K", 1e3]]) if (a >= d) return (v / d).toFixed(a < 10 * d ? 2 : 1) + u;
  return v.toFixed(a < 10 ? 2 : 0); };
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const two = n => String(n).padStart(2, "0");
const ist = t => { const d = new Date((+t + 19800) * 1000);
  return { day: d.getUTCDate() + " " + MON[d.getUTCMonth()], year: d.getUTCFullYear(), time: two(d.getUTCHours()) + ":" + two(d.getUTCMinutes()) }; };

function options(d, c, width) {
  // follows the page's text size; a little smaller on phones so the plot keeps its room
  const k = parseFloat(getComputedStyle(document.documentElement).fontSize) / 16 * (width < 560 ? .8 : 1), f = n => Math.round(n * k);
  const left = f(92), right = f(d.post ? 122 : 92), low = f(56);
  const short = d.whole ? v => Math.round(v).toLocaleString("en-US") : brief;
  const money = (v, sign) => (sign ? (v < 0 ? "-" : "+") : "") + d.pre + short(sign ? Math.abs(v) : v) + d.post;
  const price = v => d.cur + v.toLocaleString("en-US", { minimumFractionDigits: d.decimals, maximumFractionDigits: d.decimals });
  const tick = v => d.cur + v.toLocaleString("en-US", { maximumFractionDigits: 2 });
  const oiInk = d.ohlc ? c.oi : c.up;  // candles are green and red, so open interest turns purple
  const lastOi = d.oi.findLast(v => v != null), lastPx = d.px[d.px.length - 1];
  const tag = (y, text, color, position) => ({ silent: true, symbol: "none", animation: false, data: [{ yAxis: y }],
    lineStyle: { color, type: "dotted", opacity: .8, width: 1.2 },
    label: { opacity: 1, position, formatter: text, color: c.ink, backgroundColor: c.bg, borderColor: color, borderWidth: 2,
             borderRadius: 4, padding: [5, 7], fontSize: f(15), fontWeight: 700 } });
  const xAxis = (i, show) => ({ type: "category", gridIndex: i, data: d.t, boundaryGap: true, axisTick: { show: false },
    axisLine: { lineStyle: { color: c.grid } }, axisPointer: { label: { show: false } },
    axisLabel: { show, color: c.faint, fontSize: f(13.5), hideOverlap: true, lineHeight: f(17),
      formatter: t => { const x = ist(t); return d.daily ? x.day + "\n" + x.year : x.day + "\n" + x.time; } } });
  const axis = o => Object.assign({ scale: true, splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false },
    axisPointer: { show: false } }, o);
  return {
    animation: false, textStyle: { fontFamily: '"Source Sans", "Source Sans Pro", sans-serif' },
    grid: [{ left, right, top: 22, bottom: low + 160 }, { left, right, bottom: low + 48, height: 84 }],
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: c.ink, type: "dashed", width: 1.5 } },
    tooltip: { trigger: "axis", confine: true, backgroundColor: c.bg, borderColor: c.faint, borderWidth: 1, padding: [f(10), f(14)], textStyle: { color: c.ink, fontSize: f(18), lineHeight: f(27) },
      formatter: ps => { const i = ps[0].dataIndex, x = ist(d.t[i]), v = d.chg[i], k = d.ohlc && d.ohlc[i];
        const row = (dot, name, val) => `<div style="display:flex;gap:${f(22)}px;justify-content:space-between;align-items:baseline"><span><span style="color:${dot}">&#9679;</span> ${name}</span><b style="font-size:${f(21)}px">${val}</b></div>`;
        return `<div style="margin-bottom:4px;font-weight:600">${x.day} ${x.year}${d.daily ? "" : ", " + x.time}</div>` + (d.oi[i] == null ? "" : row(oiInk, "Open interest", money(d.oi[i]))) +
          (k ? row(k[1] < k[0] ? c.down : c.up, "Open", price(k[0])) + row("transparent", "High", price(k[3])) +
               row("transparent", "Low", price(k[2])) + row("transparent", "Close", price(k[1])) : row(c.price, d.name, price(d.px[i]))) + (v == null ? "" : row(v < 0 ? c.down : c.up, "OI change", money(v, true))); } },
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1], zoomOnMouseWheel: true, moveOnMouseMove: true, preventDefaultMouseMove: false, minValueSpan: 12 },
      { type: "slider", xAxisIndex: [0, 1], bottom: 6, height: 34, left, right, minValueSpan: 12, brushSelect: false, showDetail: false,
        borderColor: c.grid, fillerColor: "rgba(128,128,128,.18)", handleStyle: { color: c.bg, borderColor: c.faint }, handleSize: "90%",
        dataBackground: { lineStyle: { color: c.up, opacity: .7 }, areaStyle: { opacity: 0 } },
        selectedDataBackground: { lineStyle: { color: c.up }, areaStyle: { opacity: 0 } } }],
    xAxis: [xAxis(0, false), xAxis(1, true)],
    yAxis: [
      axis({ gridIndex: 0, position: "right", splitNumber: 5, minInterval: d.whole ? 1 : 0, splitLine: { show: true, lineStyle: { color: c.grid } },
             axisLabel: { color: c.faint, fontSize: f(14.5), formatter: v => d.pre + short(v) } }),
      axis({ gridIndex: 0, position: "left", splitNumber: 5, axisLabel: { color: c.faint, fontSize: f(14.5), formatter: tick } }),
      axis({ gridIndex: 1, position: "right", scale: false, splitNumber: 2, minInterval: d.whole ? 1 : 0, axisLabel: { color: c.faint, fontSize: f(13), formatter: v => v ? short(v) : "0" } })],
    series: [
      { name: "oi", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: d.oi, showSymbol: false, connectNulls: true, lineStyle: { color: oiInk, width: 3 }, itemStyle: { color: oiInk },
        areaStyle: d.ohlc ? undefined : { origin: "start", color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: c.fill }, { offset: 1, color: c.fade }] } },
        markLine: lastOi == null ? undefined : tag(lastOi, money(lastOi), oiInk, "end") },
      Object.assign({ name: "px", xAxisIndex: 0, yAxisIndex: 1, markLine: tag(lastPx, price(lastPx), c.price, "start") }, d.ohlc ?
        { type: "candlestick", data: d.ohlc, barMaxWidth: 16, itemStyle: { color: c.up, color0: c.down, borderColor: c.up, borderColor0: c.down } } :
        { type: "line", data: d.px, showSymbol: false, lineStyle: { color: c.price, width: 2.6 }, itemStyle: { color: c.price } }),
      { name: "chg", type: "bar", xAxisIndex: 1, yAxisIndex: 2, large: false, barMinWidth: 1, data: d.chg.map(v => ({ value: v, itemStyle: { color: v < 0 ? c.down : c.up } })) }]
  };
}

export default function (component) {
  const { data, parentElement: root } = component;
  const box = root.querySelector(".plot"), c = data.colors;
  root.querySelector(".bar").style.color = c.ink;
  root.querySelector(".oi").style.color = data.ohlc ? c.oi : c.up;
  root.querySelector(".px").style.color = c.price;
  root.querySelector(".keys b").textContent = data.name;
  box._data = data;
  const draw = () => {
    const chart = box._chart, old = chart.getOption(), next = options(box._data, box._data.colors, box.clientWidth);
    const z = old && old.dataZoom && old.dataZoom[0], n = box._data.t.length;
    if (z && box._id === box._data.id) {            // new data for the same view: keep the zoom
      const live = z.end > 99.9;                    // at the right edge, stay on the newest bar
      const a = box._data.t.indexOf(box._t[Math.round(z.startValue)]), b = live ? n - 1 : box._data.t.indexOf(box._t[Math.round(z.endValue)]);
      if (z.start > .1 || !live) next.dataZoom.forEach(q => { q.startValue = Math.max(a, 0); q.endValue = b < 0 ? n - 1 : b; });
    }
    box._id = box._data.id; box._t = box._data.t;
    chart.setOption(next, true);
  };
  if (box._chart) { draw(); }
  else if (!box._loading) {
    box._loading = import(LIB).then(lib => {
      if (box._gone) return;
      box._chart = lib.init(box, null, { renderer: "canvas" });
      box._size = new ResizeObserver(() => box._chart.resize()); box._size.observe(box);
      box._chart.getZr().on("dblclick", () => box._chart.dispatchAction({ type: "dataZoom", start: 0, end: 100 }));
      window.addEventListener("dashboard-text-size", box._redraw = draw);
      draw();
    }).catch(() => { box.textContent = "The chart could not load. Check the connection and reload the page."; });
  }
  root.querySelectorAll("button").forEach(b => b.onclick = () => {
    const chart = box._chart; if (!chart) return;
    const z = chart.getOption().dataZoom[0], span = z.end - z.start;
    if (b.dataset.z === "all") return chart.dispatchAction({ type: "dataZoom", start: 0, end: 100 });
    const w = Math.min(100, b.dataset.z === "in" ? span / 2 : span * 2), end = Math.min(100, Math.max(w, z.end > 99.9 ? 100 : (z.start + z.end + w) / 2));
    chart.dispatchAction({ type: "dataZoom", start: end - w, end });
  });
  return () => { box._gone = true; window.removeEventListener("dashboard-text-size", box._redraw); if (box._size) box._size.disconnect(); if (box._chart) box._chart.dispose(); box._chart = null; };
}
"""
mount = st.components.v2.component("oi_price_chart", html=HTML, css=CSS, js=JS)


def show(df, name, decimals, pre, post, view, dark, cur="$", whole=False, candles=False):
    """df columns: t (unix seconds), OI, Price, Change. The zoom is kept while `view` stays the same.
    cur is the price currency; whole shows open interest in full, not as K or M;
    candles needs Open, High and Low columns too."""
    colors = (dict(ink="#ffffff", faint="#d6d5d1", grid="#383734", bg="#171614", up="#22c55e", down="#ff6b6b", price="#6fb1ff", oi="#c792ff",
                   fill="rgba(34,197,94,.30)", fade="rgba(34,197,94,.02)") if dark else
              dict(ink="#111111", faint="#3f3f3f", grid="#e4e4e4", bg="#ffffff", up="#008a17", down="#d62f30", price="#1747d1", oi="#7c3aed",
                   fill="rgba(0,138,23,.24)", fade="rgba(0,138,23,.02)"))
    t = df["t"].astype(int).tolist()
    mount(key=f"chart_{view}", height="content", data={
        "id": view, "t": t, "oi": [None if v != v else float(f"{v:.8g}") for v in df["OI"]], "px": [float(f"{v:.8g}") for v in df["Price"]],
        "chg": [None if v != v else float(f"{v:.6g}") for v in df["Change"]], "name": name, "decimals": decimals,
        "pre": pre, "post": post, "cur": cur, "whole": whole,
        "ohlc": df[["Open", "Price", "Low", "High"]].astype(float).values.tolist() if candles else None, "daily": len(t) > 1 and t[-1] - t[-2] >= 86400, "colors": colors})
