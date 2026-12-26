# Usage

Install, commands and configuration in full. The short version is in the [README](../README.md).

## Requirements

- Python 3.11 or newer (developed on 3.12). The CLI imports on any platform, but paper trading's run lock needs `fcntl`, so `paper run` works on macOS and Linux only.
- Network access to Binance USDT-margined perpetuals public endpoints for `data download` and paper trading. No account or API key.
- About 500 MB of disk for the default database (two years of 1-minute candles for three symbols, plus the 31-day feature warm-up). Each stored two-year backtest adds roughly 80 MB (the regimes table); the database was about 780 MB after three stored runs, and the full default history download takes roughly 28 minutes and leaves a database of about 800 MB.
- The exchange's public API is geo-blocked in some countries. There the download fails with an HTTP 451 or 403. The exchange adapter is a single class (`regimebot/data/`), so it can be replaced with one for another venue.

## Quick start

All commands run from the repository root.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

On an Intel Mac the newest `ccxt` needs a `cryptography` version with no prebuilt wheel. Let pip choose a compatible `ccxt` instead:

```bash
.venv/bin/pip install --only-binary=cryptography -e ".[dev]"
```

Development used `ccxt` 4.5.64; `requirements.lock` records the exact environment.

Then:

```bash
.venv/bin/regimebot db upgrade          # create or migrate the database
.venv/bin/regimebot data download       # 2024-01-01 .. 2026-01-01, slow (resumable, safe to re-run)
.venv/bin/regimebot data check          # validate stored candles
.venv/bin/regimebot backtest run        # prints headline numbers and "run <id>"
.venv/bin/regimebot report 1            # HTML report in reports/run_1/ (use the printed run id)
```

A shorter first run (a few minutes instead of 28): download three months, starting 31 days before the backtest start so the features are warm, and backtest the same months. `--start` is used as given, so subtract the warm-up yourself:

```bash
.venv/bin/regimebot data download --start 2025-08-31 --end 2025-12-01
.venv/bin/regimebot backtest run --start 2025-10-01 --end 2025-12-01
```

To use one symbol, edit `exchange.symbols` in `config/default.yaml` first (`data download` reads the file; `--set` applies to `backtest` commands only).

After pulling new code, run `regimebot db upgrade` again: migration 0002 adds the bid and ask columns to fills.

Optionally activate the venv (`source .venv/bin/activate`) and drop the `.venv/bin/` prefix.

## Commands

| Command | What it does |
|---|---|
| `regimebot version` | Print the installed version. |
| `regimebot db upgrade` | Apply all migrations to the configured database. |
| `regimebot data download [--start ISO] [--end ISO]` | Download 1-minute candles and funding rates for all configured symbols. Default range: `backtest.start` minus the feature warm-up (31 days: 2023-11-30 for the default 2024-01-01 start) to `backtest.end`. Re-running resumes, and it also fills interior funding holes. Funding is only checked and filled inside the requested range, so include the period you need (for example `--end`). |
| `regimebot dashboard [--port 8765] [--no-open]` | Show every paper session in the browser: live candles, trades, balance, costs and the reason for each order. View only, and reachable from this computer alone. Ctrl-C stops the page, not the sessions. |
| `regimebot data check` | Validate stored candles per symbol over the warm-up plus backtest range (duplicates, bad OHLC, gaps, short history), and funding coverage (largest gap, and any stretch over 17 hours without a funding stamp fails). Exit code 1 if any symbol fails. |
| `regimebot regimes study` | Print and save how regimes relate to forward returns, per symbol, to files like `reports/regime_study_BTC_USDT_USDT.csv`. |
| `regimebot backtest run [--start ISO] [--end ISO] [--note TEXT] [--set key=value ...]` | Backtest on stored candles, store the run, print headline numbers and the run id. Warns when funding is missing in the range (`funding_missing` risk event; funding is not charged there). |
| `regimebot backtest walk-forward [--start] [--end] [--set ...]` | Fit the config's grid on each 365-day train span, test on the next 90 days. Slow (about 40 backtests). Uses the config's risk limits (use `--set risk.max_drawdown=1.0` for full windows) and prints how many test windows halted. Writes `reports/walk_forward_windows.csv` and `reports/walk_forward_oos_trades.csv`. |
| `regimebot backtest robustness [--param PATH ...] [--start] [--end] [--set ...]` | Perturb parameters by +/-20% (default: four parameters), run costs at x0.5, x1 and x2, compare effective gross leverage 1.0 vs 1.5 (the group cap is raised with the gross cap; output shows max gross seen and how many approvals each cap limited). Writes `reports/sensitivity.csv`, `cost_stress.csv`, `leverage_compare.csv`. |
| `regimebot report RUN_ID [--variants-tried N] [--random-seeds N]` | Rebuild the HTML report for a stored run into `reports/run_<id>/`. Recomputes baselines (random entry takes a minute or two; `--random-seeds 0` skips it, default 3, at most 50). Works for paper runs too: banner, buy and hold as the only baseline, and an Execution quality section. |
| `regimebot paper run [--resume RUN_ID\|latest]` | Paper trade until Ctrl-C or SIGTERM. `--resume latest` resumes the most recent open run or starts a new one. See [docs/operations.md](operations.md). |
| `regimebot paper end RUN_ID [--force]` | End a stopped paper run for good (it cannot be resumed). Refuses while the run is running, or while it holds open positions unless `--force`. |
| `regimebot paper status [--max-age SECONDS]` | Show the latest paper run: liveness, equity, positions, regimes, halt, risk events, rejected polled bars. Exits 1 when an open run that was not stopped cleanly has not polled within `--max-age` (for uptime checks). |
| `regimebot paper clear-halt RUN_ID` | Clear a stopped paper run's recorded halts. Refuses while the kill file exists or the run is running. |
| `regimebot kill` / `regimebot unkill` | Create or remove the kill file (`data/KILL`). A running paper session flattens at its next poll. |

`--set` overrides any config value by dotted path with a YAML value and can be repeated, for example `--set risk.max_drawdown=1.0`. It applies to the `backtest` commands only. `paper run` reads the config file as is.

Walk-forward and robustness runs print a reminder that their numbers are historical simulations, not evidence of future performance.

## Configuration

Everything is in [`config/default.yaml`](../config/default.yaml), validated by Pydantic at load time (invalid values fail with a clear message). Edit the file or override with `--set`. Environment variables:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Replaces `database_url`. Default is `sqlite:///data/regimebot.db`. Use `postgresql+psycopg://...` for Postgres (install the `postgres` extra). |
| `ALERT_WEBHOOK_URL` | Optional http(s) URL that receives a JSON POST for each alert. |
| `POSTGRES_PASSWORD` | Used only by `docker-compose.yml`. |

Copy `.env.example` to `.env` if you want a template; the program does not read `.env` itself, so export the variables in your shell or let Compose read them.

| Section | Controls |
|---|---|
| `extends` | Another config file, relative to this one. This file then lists only the keys it changes. |
| `exchange` | Venue (`binanceusdm`), symbols (BTC, ETH, SOL perpetuals), 1m base frame, 15m decision frame. `qty_steps`: the venue's smallest order step per symbol. A small wallet needs it, because rounding is then a large part of each order. Empty means any size fills. |
| `costs` | Taker 5 bps, maker 2 bps, half spread 1 bp, slippage 2 bps, impact 1 bp per 1% of bar volume, entry participation cap 5%. |
| `features`, `regime` | Window lengths and thresholds for the causal features and the regime classifier. |
| `playbook` | Per regime: which strategies may trade (in priority order), size multiplier, whether entries are allowed, whether to force-close. |
| `strategies` | Per strategy: targets, minimum reward-to-risk, stop rules, hold limits, trailing stops. |
| `risk` | 0.5% risk per trade, minimum entry notional `min_notional` (10 USDT), 1.5x gross leverage cap, 75% per-asset and 100% per-group exposure (all three symbols are one group, so the effective gross cap is 1.0x), daily 1.5% / weekly 4% / max drawdown 10% limits, loss-streak rules. |
| `backtest`, `walk_forward` | Period (2024-01-01 to 2026-01-01), start equity 10,000 USDT, walk-forward windows and grid. |
| `paper` | Poll interval 10 s, stale after 180 s, 3400 warm-up decision bars (must cover the features' warm-up of 2,976). |

## Tests and linters

```bash
.venv/bin/pytest
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy regimebot
```

CI (`.github/workflows/ci.yml`) installs with `requirements.lock` as a constraint and runs the same four checks on every pull request. The checks run on Python 3.11 and 3.12. A second job runs the database tests (`pytest -m db`) against Postgres 16; it runs green in GitHub Actions on every push and pull request. A third job builds the Docker image and runs `version` and `db upgrade` in it. mypy runs in strict mode. Actions are pinned by commit SHA and Dependabot is enabled for pip and GitHub Actions. Tests use synthetic data and fake exchanges; they need no network.

## Docker

`Dockerfile` and `docker-compose.yml` (Postgres 16 plus the app) are provided. CI builds the image and runs `version` and `db upgrade` in it, but Docker has still not been run on the author's own machine, so the Compose file and the paper-trading container have not been exercised there. The image installs with `requirements.lock` as a constraint, has a `.dockerignore`, and records `GIT_SHA` (a build argument) as the run's git sha. Runs made from a dirty working tree are stamped `<sha>-dirty`. See [ADR 0002](adr/0002-sqlite-default-postgres-optional.md) and the Compose note in [docs/operations.md](operations.md).
