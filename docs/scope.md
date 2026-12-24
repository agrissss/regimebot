# Scope

What was left out on purpose, what does not apply, and what is still open.

## What the original brief asked for that is deliberately not built

- Live exchange adapter and real orders: research first, and no edge has been shown ([ADR 0003](adr/0003-no-live-orders-in-v1.md)).
- Per-regime playbook fields beyond allowed strategies, size multiplier, entry permission and force-close (required stop distance, minimum reward-to-risk and maximum spread per regime): these are global per strategy and per config (`regime.max_spread_bps`).
- Strategy-specific forced-exit conditions: exits are stop, target, trailing stop, maximum hold time, a regime force-close (`liquidity_stress`) and the kill switch.
- Automatic deleveraging of already-open positions in high volatility: new entries are blocked or reduced (expansion halves the size) and open positions keep their stops.
- Regime inputs from funding extremes, order-book imbalance, open interest, cross-asset correlation and time of day: not used. Event windows exist as a config list (`regime.event_windows`, empty by default) and a return shock threshold also triggers `event_risk`.
- Exchange status and trading-pair metadata checks.
- An anomaly-detection module (bad polled bars are dropped and counted, nothing more).
- An explicit latency parameter: the next-1-minute-open fill rule is the latency model.
- Simple benchmark strategies other than buy and hold and random entry.
- A "comparable historical setups" model for the 5% target: strategies apply a volatility-based plausibility check (`plausibility_mult`), and the regime study answers the question at regime level.
- WebSocket data: REST polling is used.
- A web dashboard: there is a CLI and HTML reports.
- News, sentiment and on-chain data.
- A weekly research summary as a separate report.

Also not built: open-interest and liquidation history, implied volatility, separate staging and production environments and PR preview deploys (this is a local tool).

Dry-run mode is paper trading: no order is ever submitted anywhere.

## Not applicable

Authentication, tenancy and tenant isolation, SSO and SCIM, rate limiting on public endpoints, SLOs, uptime monitoring as a service, Sentry and GDPR data export and erasure paths do not apply. This is a single-user local research tool with no server, no users and no personal data; the database holds only public market data and simulated trades. If it were ever deployed for others, all of these would need to be done first.

## Known follow-ups

Recorded and not fixed:

- Paper trading has not yet completed a supervised 24-hour soak with a live decision, entry, exit, stop/resume and kill. Do that before leaving it unattended.
- Raising `features.pctile_window` above about 2,900 in a backtest also requires raising `paper.warmup_bars` (the default is 3400).
- Any live adapter needs a legal check for the user's jurisdiction first (see ADR 0003).
- In backtests the spread is modelled as a constant, so the `liquidity_stress` regime can only be triggered by the illiquidity percentile there, while paper uses the live quoted spread. Results by regime are therefore not strictly comparable between the two.
