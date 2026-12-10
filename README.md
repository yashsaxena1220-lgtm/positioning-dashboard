# Positioning Dashboard

Streamlit app showing open interest and long/short positioning for Gold, Silver, WTI crude, BTC and ETH, using the biggest exchange for each.

| Asset | Exchange | Data | Updates |
|---|---|---|---|
| Gold | COMEX | CME daily OI + CFTC COT managed money | Daily / weekly |
| Silver | COMEX | CME daily OI + CFTC COT managed money | Daily / weekly |
| WTI | NYMEX | CME daily OI + CFTC COT managed money | Daily / weekly |
| BTC | Binance | L/S account ratio + OI, last 4h | Live, every 5 min |
| ETH | Binance | L/S account ratio + OI, last 4h | Live, every 5 min |

CME only publishes open interest once a day, so intraday COMEX OI does not exist. If Binance blocks the server's region, crypto falls back to OKX.

## Run locally

```
pip install -r requirements.txt
streamlit run app.py
```

`market_positioning_report.py` is the same report as a terminal script.

## Live data for all 5 assets (Coinalyze)

1. Get a free API key at coinalyze.net (account > API).
2. Streamlit Cloud: app > Settings > Secrets, add:
   `COINALYZE_API_KEY = "your-key"`
3. The live table then shows gold, silver, WTI, BTC and ETH perps from the biggest exchange listing each.

Without a key, the live section shows BTC and ETH only (Binance, OKX fallback).
