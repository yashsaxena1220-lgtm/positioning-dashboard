"""Text size and light/dark buttons. Both are remembered by the browser, so each person keeps their own."""
import streamlit as st

SIZES = [1, 1.1, 1.2, 1.3, 1.45, 1.6, 1.8]  # 1 is the smallest: the size the dashboard started with

HTML = """<div class="set"><span>Text size</span><button data-a="-" aria-label="Smaller text">A&minus;</button><b></b>
<button data-a="+" aria-label="Bigger text">A+</button><button data-a="theme"></button></div>"""
CSS = """
:host { display: block; }
.set { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font: 600 .95rem "Source Sans", "Source Sans Pro", sans-serif;
       color: var(--st-text-color); }
.set span { font-weight: 400; }
b { min-width: 3.1em; text-align: center; font-variant-numeric: tabular-nums; }
button { font: inherit; color: inherit; background: transparent; border: 1px solid #8888; border-radius: 8px; min-height: 2.4rem;
         padding: 0 .8em; cursor: pointer; }
button:hover:enabled { background: #8883; }
button:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: 2px; }
button:disabled { opacity: .35; cursor: default; }
[data-a=theme] { margin-left: 10px; }
"""
JS = r"""
const KEY = "dashboardTextSize", THEME = "stActiveTheme-" + location.pathname + "-v2";
const read = k => { try { return localStorage.getItem(k); } catch { return null; } };
const save = (k, v) => { try { localStorage.setItem(k, v); return true; } catch { return false; } };
export default function ({ data, parentElement: root, setStateValue }) {
  const at = s => root.querySelector(`[data-a="${s}"]`), sizes = data.sizes;
  let size = sizes.includes(+read(KEY)) ? +read(KEY) : root._size || 1;
  const apply = () => {
    root._size = size;
    document.documentElement.style.setProperty("font-size", size * 100 + "%", "important");
    root.querySelector("b").textContent = Math.round(size * 100) + "%";
    at("-").disabled = size === sizes[0];
    at("+").disabled = size === sizes[sizes.length - 1];
    window.dispatchEvent(new Event("dashboard-text-size"));
    if (size !== data.size) setStateValue("size", size);   // the long/short charts are drawn by the server
  };
  const step = n => () => { size = sizes[Math.min(sizes.length - 1, Math.max(0, sizes.indexOf(size) + n))]; save(KEY, size); apply(); };
  at("-").onclick = step(-1);
  at("+").onclick = step(1);
  at("theme").textContent = data.dark ? "\u2600 Light" : "\u263E Dark";
  at("theme").onclick = () => { if (save(THEME, JSON.stringify(data.dark ? "Light" : "Dark"))) location.reload(); };
  apply();
}
"""
controls = st.components.v2.component("display_controls", html=HTML, css=CSS, js=JS)


def dark():
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def size():
    """How much bigger than the starting size the text is, 1 to 1.8."""
    return float(st.session_state.get("text_size", 1))


def buttons():
    now = size()
    got = controls(key="display", data={"sizes": SIZES, "size": now, "dark": dark()}, default={"size": now},
                   width="content", on_size_change=lambda: None).size
    if got in SIZES and got != now:
        st.session_state["text_size"] = got
        st.rerun()


def style():
    """The bar with the page and size buttons stays in view on computers. Notes and chart pop-ups get stronger, bigger text."""
    st.html("""<style>
      [data-testid=stCaptionContainer], [data-testid=stCaptionContainer] p { color: inherit !important; opacity: .86; }
      #vg-tooltip-element { font-size: 1.15rem !important; padding: 10px 14px !important; }
      #vg-tooltip-element table tr td { font-size: 1.15rem !important; padding: 3px 6px !important; }
      #vg-tooltip-element table tr td.value { font-weight: 700; max-width: none !important; }
      @media (min-width: 800px) { [data-testid=stLayoutWrapper]:has(> .st-key-topbar) { position: sticky; top: 3.75rem; z-index: 90;
        padding: .5rem 0; background: """ + ("#171614" if dark() else "#ffffff") + """; } }
    </style>""")
