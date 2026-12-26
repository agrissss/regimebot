# regimebot

<p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/scorecard-dark.svg"><img src="docs/assets/scorecard-light.svg" width="100%" alt="Every strategy so far failed its own test. Criteria met: regime playbook 1 of 5, 1-hour breakout 3 of 6, daily trend 5 of 7."></picture></p>

regimebot tests crypto trading strategies and tries to prove them wrong. The pass criteria are written down and dated before each test, the test runs once, and the result is published whatever it says.

So far three rule sets have been tested and all three failed.

**It cannot trade real money.** No code in this repository can place an order, and nothing here needs an API key.

[![CI](https://github.com/agrissss/regimebot/actions/workflows/ci.yml/badge.svg)](https://github.com/agrissss/regimebot/actions/workflows/ci.yml)

## The three tests

| Rule set | While developing | On unseen data |
|---|---|---|
| **Regime playbook** | -45.47%<br>2024-2025 | -39.84%<br>2026 |
| **1-hour breakout** | +24.67%<br>2024-2026 | -9.12%<br>2021-2023 |
| **Daily trend** | +129.90%<br>BTC, ETH, SOL | +112.22%<br>ten other coins |

The playbook combines breakout, trend and mean reversion on 15-minute bars. Daily trend makes one decision per coin per day. Results are after costs, with the drawdown halt off. The daily trend figures come from a prototype outside the engine.

The 1-hour breakout shows why the unseen data matters. A 25% gain, ahead of 29 of 30 random-entry runs, looks like a discovery. It was the best of 16 variants tried, and on fresh data it lost money.

### A profitable strategy that still failed

Daily trend made money on ten coins it was not built on, and its timing beat 198 of 200 randomised runs. The criteria also asked for at least four winning years out of six and a drawdown no worse than 40%. It had three, and fell 46.86%.

<p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/daily-trend-years-dark.svg"><img src="docs/assets/daily-trend-years-light.svg" width="100%" alt="Daily trend on ten unseen coins, return by year: 2021 +64.4%, 2022 -11.3%, 2023 -3.5%, 2024 +43.4%, 2025 -21.4%, 2026 +33.8%"></picture></p>

The bar was set before the data was downloaded, so it stays where it was.

### Where the money went

The regime playbook was slightly profitable before costs. Over two years and 1,312 trades from a 10,000 USDT start, costs came to more than three times what the rules earned.

<p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/costs-dark.svg"><img src="docs/assets/costs-light.svg" width="100%" alt="Two-year backtest in USDT: rules before costs about +1,900, exchange fees -4,031, spread and slippage about -2,374, funding -58, result -4,547"></picture></p>

Every run, setting and caveat: [docs/results.md](docs/results.md).

## How it avoids fooling itself

- **No peeking ahead.** A test recomputes every feature on cut-off history and fails if any value changes.
- **Pessimistic fills.** Orders fill at the next 1-minute open at the earliest. If a bar touches both stop and target, the stop counts.
- **Real costs.** Fees, spread, slippage, volume impact and funding are all charged, then stress-tested at double.
- **Random opponents.** Each strategy competes with random entries that use the same exits and risk limits.
- **Tries are counted.** Reports state how many variants were tried before the one you are looking at.
- **One engine.** Backtests and paper trading run the same strategy, risk and portfolio code.

The full rules, with the criteria and results of each test, are in the [research protocol](docs/research-protocol.md).

## Now: paper trading

All the stored history, from 2021 to November 2026, has now been examined. The only clean test left is new data, so ten configurations are set up to paper trade side by side on live Kraken prices with simulated fills. None of them has a proven edge. `regimebot dashboard` shows them all in the browser, with live candles and the reason for every order.

A few months of paper results will not prove an edge either. Setup and kill switch: [docs/operations.md](docs/operations.md).

## Run it

Needs Python 3.11 or newer. This downloads three months of public Binance data and backtests two of them.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/regimebot db upgrade
.venv/bin/regimebot data download --start 2025-08-31 --end 2025-12-01
.venv/bin/regimebot backtest run --start 2025-10-01 --end 2025-12-01
.venv/bin/regimebot report 1    # use the run id printed by the backtest
```

The report is written to `reports/run_1/report.html`. Binance blocks some countries; there the download fails with HTTP 451 or 403. For that, the full two-year run and Intel Macs, see [docs/usage.md](docs/usage.md).

## Find your way around

| Read | For |
|---|---|
| [Results](docs/results.md) | Every number, with run ids |
| [Research protocol](docs/research-protocol.md) | The test rules and the dated criteria |
| [Usage](docs/usage.md) | Install, commands, configuration, Docker |
| [Architecture](docs/architecture.md) | How the engine fits together |
| [Decision records](docs/adr/) | Why it is built this way, including [why it cannot trade](docs/adr/0003-no-live-orders-in-v1.md) |
| [Operations](docs/operations.md) | Paper trading runbook |
| [Scope](docs/scope.md) | What is missing, and what is still open |

## Risk

This is research, not financial advice. Crypto trading can lose everything you put in, and leverage makes that faster. A backtest is one simulation on one stretch of history, and paper trading leaves out outages, queue position and rejected orders.

## Licence

No licence has been chosen, so all rights are reserved: you may read the code, but not copy, modify or redistribute it. Report vulnerabilities through [SECURITY.md](SECURITY.md).

Built by Agris Meisters at [Meijar](https://meijar.tech), Riga.
