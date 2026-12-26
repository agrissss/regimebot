# Local dashboard: design

Approved by the owner on 2026-12-26.

## Why

Ten paper sessions run at once and the only view of them is `regimebot paper status` in a terminal. The owner wants to see live candles and understand what each bot is doing, why, and where the money goes.

## What it is

`regimebot dashboard` starts a web page on this computer and opens it in the browser.

- A list of every paper session: result, and whether it is running.
- Live candles for the selected bot and coin (1m, 15m, 1h, 4h, 1d), with the bot's trades marked and its stop and target drawn.
- The account balance over time.
- The result split into profit before costs, fees, slippage and funding.
- What the bot did last and why, in plain words, and what it sees now.

## Not part of it

- No trading, no start, stop or kill buttons, no real money.
- No access from other devices, no accounts.
- No change to how any session trades.

It has failed if it can change a session's database, or if a number on it differs from the session's own books.

## Approaches

1. **A page served by the existing Python package, with TradingView Lightweight Charts (chosen).** No new Python dependency and no build step. The page is plain HTML, CSS and JavaScript.
2. A separate web app (Next.js or similar). A second language, build and set of dependencies for one local page.
3. A dashboard framework (Streamlit, Grafana). Quick tables, weak live candles and trade markers.

## Decisions

- **Read-only by construction.** Database connections refuse writes (`PRAGMA query_only`, or a read-only transaction on Postgres), and a missing SQLite file is an error instead of being created.
- **This computer only.** The server binds to 127.0.0.1 and refuses any `Host` other than localhost, which blocks DNS rebinding from a web page.
- **Bots are discovered, not listed.** Every file in `config/` whose database holds a paper run is a bot.
- **Balance** is cash plus open positions at the session's own last marks, the engine's definition of equity. A daily session takes marks once an hour and at each fill, and a playbook session at each decision and fill. The page says how often that is. It does not show a time of valuation, because sessions do not store one.
- **Candles** come from the exchange's public history. The last candle moves with Kraken's public trade feed `wss://uws.kraken.com/v2/public`; the older `futures.kraken.com/ws/v1` feed ends on 2027-03-01 according to Kraken's documentation.
- **The chart library is stored in the repository** (Apache 2.0, version 5.4.0), so the page loads no third-party script. Its attribution logo stays on, as its licence notice asks.
