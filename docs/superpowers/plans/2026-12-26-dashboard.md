# Local dashboard implementation plan

**Goal:** `regimebot dashboard` shows every paper session with live candles, trades, balance, costs and reasons.

**Architecture:** `regimebot/dashboard/` holds four modules: `bots` (discovery and figures), `explain` (plain words), `market` (cached candles) and `server` (standard library HTTP on loopback). The page in `static/` polls JSON and listens to Kraken's trade feed.

**Tech stack:** Python standard library, SQLAlchemy, ccxt, Lightweight Charts 5.4.0.

**Spec:** [2026-12-26-dashboard-design.md](../specs/2026-12-26-dashboard-design.md)

## Global constraints

- No new Python dependency. Python 3.11 and 3.12. `ruff`, `mypy --strict` and `pytest` pass.
- Tests use no network and no real clock.
- Every API answer is strict JSON: no `NaN`.

## Review focus

1. A session that stopped or crashed: shown as such, with its last figures.
2. The exchange does not answer: the chart says so, and every other figure still loads.
3. A position without stop and target (daily trend): no lines, no `NaN`.
4. A config whose database is missing: skipped, and no file is created.
5. A web page on another site that points a hostname at 127.0.0.1: refused.

## Tasks

- [x] **1. Read-only engine.** `make_engine(url, read_only=False)` in `regimebot/db/session.py`; `PaperStatus.marks`. Test: a write through a read-only engine raises, and a missing SQLite file is not created.
- [x] **2. Figures.** `find_bots(config_dir) -> dict[str, Bot]`, `overview(bots, now)`, `detail(bot, daily, now)`, `chart(bot, bars, symbol, timeframe)`. Tests: balance equals the engine's equity; before costs minus fees, slippage and funding equals the result; orders split over minutes count as one.
- [x] **3. Words.** `explain.title`, `about`, `order_reason`, `outlook`, `event_text`. Tests: open, flip, trim, close, stop, safety limit.
- [x] **4. Candles.** `CcxtExchange.fetch_chart_candles` (includes the forming bar, display only) and `Market` with a short cache. Tests: the forming bar is present; two requests inside the cache time make one call.
- [x] **5. Server and command.** `regimebot dashboard [--port 8765] [--no-open]`. Tests: foreign `Host` refused, unknown path 404, exchange failure 502, security headers present.
- [x] **6. Page.** `static/index.html`, `app.css`, `app.js`, `live.js`. Test: `applyTrade` updates, appends and ignores (run with Node). Check in a real browser, light and dark, phone and desktop.
- [x] **7. Docs.** `docs/usage.md`, `README.md`.
