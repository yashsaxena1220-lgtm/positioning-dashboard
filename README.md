# Positioning Dashboard

Streamlit app for open interest and long/short positioning. One page per market, all built by `market.py`.

| Section | Source | Updates |
|---|---|---|
| Open interest and price | Coinalyze (Binance, OKX, Bybit and others), price from Hyperliquid | 5 min |
| Hyperliquid, live | Hyperliquid API, plus readings saved by `.github/workflows/record.yml` on the `data` branch | 10 sec |
| Long / short, exchanges | Coinalyze | 5 min |
| Long / short, CME | CFTC Commitments of Traders | Twice a week |

To add a market: add a `Market(...)` in `market.py`, list it in `PAGES` in `app.py`, and add its pair to `record.yml`.

## Setup

Get a free API key at coinalyze.net and add `COINALYZE_API_KEY = "your-key"` in Streamlit secrets.

    pip install -r requirements.txt
    streamlit run app.py
