"""Replay three long-or-cash daily rules with a 100 EUR wallet at every hour of the day.

The rules and the pass marks are in docs/research-protocol.md, "Daily trend with 100 EUR at every
hour of the day". Needs the stored Binance history (data/regimebot.db) and two ECB series saved as
data/ecb/fx.csv and data/ecb/dfr.csv:
https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?startPeriod=2020-09-01&format=csvdata
https://data-api.ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV?startPeriod=2020-09-01&format=csvdata

Usage: python research/trend_24_hours.py [--data DIR]
"""

from __future__ import annotations

import argparse
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd

COINS = ("BTC", "ETH", "SOL")
START, END = pd.Timestamp("2022-01-01"), pd.Timestamp("2026-11-21")
RECENT = pd.Timestamp("2025-04-01")
STEPS = np.array([1e-4, 1e-3, 1e-2])
TREND_DAYS = (20, 50, 100)
BREAKOUT_DAYS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
YEAR = 365
SHIFTS = 200
MIN_SHIFT = 30
PERMANENT_HALT, DAILY_HALT = 0.10, 0.015


@dataclass(frozen=True)
class Venue:
    cost: float
    spot: bool


@dataclass(frozen=True)
class Market:
    usd: pd.DataFrame
    funding: pd.DataFrame
    eur_usd: np.ndarray
    cash_rate: np.ndarray

    @property
    def eur(self) -> pd.DataFrame:
        return self.usd.div(self.eur_usd, axis=0)


@dataclass(frozen=True)
class Replay:
    balances: pd.Series
    held: np.ndarray


FUTURES, SPOT = Venue(8e-4, spot=False), Venue(23e-4, spot=True)


def closes_and_funding(data: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    db = sqlite3.connect(f"file:{data}/regimebot.db?mode=ro", uri=True)
    closes, funding = {}, {}
    for coin in COINS:
        symbol = f"{coin}/USDT:USDT"
        rows = db.execute(
            "SELECT ts, close FROM candles WHERE symbol = ? AND timeframe = '1m' "
            "AND substr(ts, 15, 2) = '00'",
            (symbol,),
        ).fetchall()
        closes[coin] = pd.Series({pd.Timestamp(ts): close for ts, close in rows})
        rows = db.execute("SELECT ts, rate FROM funding_rates WHERE symbol = ?", (symbol,))
        funding[coin] = pd.Series({pd.Timestamp(ts).round("min"): rate for ts, rate in rows})
    return pd.DataFrame(closes).sort_index(), pd.DataFrame(funding).sort_index().fillna(0.0)


def ecb(path: Path, days: pd.DatetimeIndex) -> np.ndarray:
    rows = pd.read_csv(path)
    series = pd.Series(rows.OBS_VALUE.to_numpy(), index=pd.to_datetime(rows.TIME_PERIOD))
    return series.reindex(days, method="ffill").to_numpy()


def market_at(hour: int, closes: pd.DataFrame, funding: pd.DataFrame, data: Path) -> Market:
    usd = closes[closes.index.hour == hour]
    paid = funding.cumsum().reindex(usd.index, method="ffill").diff().fillna(0.0)
    days = usd.index.normalize()
    cash = np.clip(ecb(data / "ecb" / "dfr.csv", days), 0, 2.75) / 100
    last_published = days - pd.Timedelta(days=1)
    eur_usd = ecb(data / "ecb" / "fx.csv", last_published)
    return Market(usd.set_axis(days), paid.set_axis(days), eur_usd, cash)


def volatility(price: pd.DataFrame, days: int) -> pd.DataFrame:
    return price.pct_change().rolling(days).std() * np.sqrt(YEAR)


def trend_weights(price: pd.DataFrame) -> np.ndarray:
    signs = [np.sign(price - price.rolling(n).mean()) for n in TREND_DAYS]
    signal = (sum(signs) / len(signs)).clip(lower=0)
    weights = signal * (0.15 / len(COINS) / volatility(price, 30)).clip(upper=0.75)
    return capped(weights)


def capped(weights: pd.DataFrame) -> np.ndarray:
    weights = weights.fillna(0.0)
    return weights.div(weights.sum(axis=1).clip(lower=1.0), axis=0).to_numpy()


def breakout_state(close: np.ndarray, days: int) -> np.ndarray:
    window = pd.Series(close).rolling(days)
    high, middle = window.max().to_numpy(), ((window.max() + window.min()) / 2).to_numpy()
    state, held, stop = np.zeros(len(close)), False, np.nan
    for t in range(days - 1, len(close)):
        if held:
            held = close[t] > stop
            stop = max(stop, middle[t])
        if not held and close[t] >= high[t]:
            held, stop = True, middle[t]
        state[t] = held
    return state


def breakout_signal(usd: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        {
            coin: np.mean([breakout_state(usd[coin].to_numpy(), n) for n in BREAKOUT_DAYS], axis=0)
            for coin in usd
        },
        index=usd.index,
    )


def breakout_weights(usd: pd.DataFrame, signal: pd.DataFrame) -> np.ndarray:
    return capped(signal * (0.25 / volatility(usd, 90)).clip(upper=2.0) / len(COINS))


def replay(
    market: Market,
    weights: np.ndarray,
    venue: Venue,
    wallet: float = 100.0,
    resize_on_change_of: np.ndarray | None = None,
) -> Replay:
    days = market.usd.index
    price = market.eur.to_numpy()
    signal = resize_on_change_of
    usd, funding = market.usd.to_numpy(), market.funding.to_numpy()
    first, last = days.searchsorted(START), days.searchsorted(END, side="right")
    held, money, balances, books = np.zeros(len(COINS)), wallet, [], []
    for t in range(first, last):
        if t > first and not venue.spot:
            moved = usd[t] - usd[t - 1] - usd[t] * funding[t]
            money += float(held @ moved) / market.eur_usd[t]
        balance = money + (float(held @ price[t]) if venue.spot else 0.0)
        for k in range(len(COINS)):
            target = weights[t, k] * balance / price[t, k]
            gap = target - held[k]
            closes = target == 0 and held[k] > 0
            if signal is None:
                wanted = abs(gap) * price[t, k] >= 0.01 * balance
            else:
                changed = signal[t, k] != signal[t - 1, k] or held[k] == 0
                wanted = gap != 0 and (changed or abs(gap) > 0.2 * target)
            if not (closes or wanted):
                continue
            size = order_size(abs(gap), STEPS[k], venue)
            if closes:
                size = held[k]
            elif venue.spot and gap > 0:
                size = min(size, money / (price[t, k] * (1 + venue.cost)))
                size = size if size >= STEPS[k] else 0.0
            value = size * price[t, k]
            money -= value * venue.cost + (np.sign(gap) * value if venue.spot else 0.0)
            held[k] = 0.0 if closes else held[k] + np.sign(gap) * size
        balances.append(money + (float(held @ price[t]) if venue.spot else 0.0))
        books.append(held.copy())
    return Replay(pd.Series(balances, index=days[first:last]), np.array(books))


def hourly_balances(run: Replay, market: Market, closes: pd.DataFrame, hour: int) -> pd.Series:
    decided = run.balances.index + pd.Timedelta(hours=hour)
    end = decided[-1] + pd.Timedelta(days=1)
    prices = closes[(closes.index >= decided[0]) & (closes.index < end)]
    since = decided.searchsorted(prices.index, side="right") - 1
    first = market.usd.index.searchsorted(run.balances.index[0])
    at_decision = market.usd.to_numpy()[first + since]
    moved = ((prices.to_numpy() - at_decision) * run.held[since]).sum(axis=1)
    return pd.Series(
        run.balances.to_numpy()[since] + moved / market.eur_usd[first + since], index=prices.index
    )


def days_halted(hourly: pd.Series) -> int:
    day = hourly.groupby(hourly.index.normalize())
    return int((day.min() / day.first() - 1 <= -DAILY_HALT).sum())


def order_size(size: float, step: float, venue: Venue) -> float:
    if venue.spot:
        return size if size >= step else 0.0
    return float(np.floor(size / step + 1e-9) * step)


def yearly(balances: pd.Series, wallet: float) -> float:
    return float((balances.iloc[-1] / wallet) ** (YEAR / len(balances)) - 1)


def sharpe(balances: pd.Series, wallet: float) -> float:
    daily = np.diff(np.r_[wallet, balances]) / np.r_[wallet, balances.iloc[:-1]]
    return float(daily.mean() / daily.std(ddof=1) * np.sqrt(YEAR))


def drawdown(balances: pd.Series, wallet: float) -> float:
    path = np.r_[wallet, balances]
    return float((1 - path / np.maximum.accumulate(path)).max())


def measures(run: Replay, wallet: float = 100.0) -> dict[str, float]:
    balances = run.balances
    before = balances[balances.index < RECENT].iloc[-1]
    return {
        "year": yearly(balances, wallet),
        "sharpe": sharpe(balances, wallet),
        "drawdown": drawdown(balances, wallet),
        "recent": float(balances.iloc[-1] / before - 1),
    }


def halts(run: Replay, market: Market, closes: pd.DataFrame, hour: int) -> dict[str, float]:
    hourly = hourly_balances(run, market, closes, hour)
    return {"hourly_drawdown": drawdown(hourly, 100.0), "days_halted": days_halted(hourly)}


def doubled(venue: Venue) -> Venue:
    return Venue(2 * venue.cost, venue.spot)


def one_hour(hour: int, closes: pd.DataFrame, funding: pd.DataFrame, data: Path) -> dict:
    market = market_at(hour, closes, funding, data)
    first, last = (
        market.usd.index.searchsorted(START),
        market.usd.index.searchsorted(END, side="right"),
    )
    trend, trend_eur = trend_weights(market.usd), trend_weights(market.eur)
    signal = breakout_signal(market.usd)
    breakout = breakout_weights(market.usd, signal)
    changes = signal.to_numpy()
    cash = float(np.prod(1 + market.cash_rate[first:last] / YEAR) ** (YEAR / (last - first)) - 1)
    runs = {
        "futures": replay(market, trend, FUTURES),
        "spot": replay(market, trend_eur, SPOT),
        "spot_usd": replay(market, trend, SPOT),
        "breakout": replay(market, breakout, FUTURES, resize_on_change_of=changes),
    }
    result = {
        "hour": hour,
        "cash": cash,
        "futures_2x": measures(replay(market, trend, doubled(FUTURES))),
        "spot_2x": measures(replay(market, trend_eur, doubled(SPOT))),
        "spot_usd_2x": measures(replay(market, trend, doubled(SPOT))),
        "breakout_10k": measures(replay(market, breakout, FUTURES, 1e4, changes), 1e4),
    } | {name: measures(run) | halts(run, market, closes, hour) for name, run in runs.items()}
    if hour == 0:
        result["beaten"] = shifted_runs_beaten(market, trend, first, last)
    return result


def shifted_runs_beaten(market: Market, weights: np.ndarray, first: int, last: int) -> int:
    real = replay(market, weights, FUTURES).balances.iloc[-1]
    offsets = np.random.default_rng(0).integers(MIN_SHIFT, last - first - MIN_SHIFT, SHIFTS)
    beaten = 0
    for offset in offsets:
        moved = weights.copy()
        moved[first:last] = np.roll(weights[first:last], offset, axis=0)
        beaten += bool(real > replay(market, moved, FUTURES).balances.iloc[-1])
    return beaten


def verdicts(hours: list[dict]) -> dict[str, dict[str, tuple[str, bool]]]:
    cash = hours[0]["cash"]

    def values(run: str, measure: str) -> np.ndarray:
        return np.array([hour[run][measure] for hour in hours])

    def common(run: str) -> dict[str, tuple[str, bool]]:
        above_cash = int((values(run, "year") > cash).sum())
        deepest = values(run, "drawdown").max()
        recent = int((values(run, "recent") > 0).sum())
        return {
            "hours above cash": (f"{above_cash} of 24", above_cash >= 20),
            "deepest drawdown": (f"{deepest:.1%}", bool(deepest <= 0.20)),
            "hours above zero since 2025-04": (f"{recent} of 24", recent >= 16),
        }

    def doubled_costs(run: str) -> dict[str, tuple[str, bool]]:
        median = float(np.median(values(run, "year")))
        return {"median year at doubled costs": (f"{median:+.1%}", median > cash)}

    futures_sharpe = float(np.median(values("futures", "sharpe")))
    lead = float(np.median(values("breakout", "sharpe"))) - futures_sharpe
    size_gap = abs(
        float(np.median(values("breakout", "year")) - np.median(values("breakout_10k", "year")))
    )
    beaten = hours[0]["beaten"]
    return {
        "futures": common("futures")
        | doubled_costs("futures_2x")
        | {
            "median Sharpe": (f"{futures_sharpe:.2f}", futures_sharpe >= 0.5),
            "shifted runs beaten": (f"{beaten} of {SHIFTS}", beaten >= 190),
        },
        "spot": common("spot") | doubled_costs("spot_2x"),
        "spot_usd": common("spot_usd") | doubled_costs("spot_usd_2x"),
        "breakout": common("breakout")
        | {
            "Sharpe above candidate 1": (f"{lead:+.2f}", lead >= 0.1),
            "gap to 10,000 EUR": (f"{size_gap:.1%}", size_gap <= 0.02),
        },
    }


def report(hours: list[dict]) -> list[str]:
    marks = verdicts(hours)
    lines = [f"cash {hours[0]['cash']:+.2%} a year"]
    for hour in hours:
        cells = [
            f"{run} {m['year']:+.1%} dd {m['drawdown']:.1%} since 2025-04 {m['recent']:+.1%}"
            for run in marks
            for m in (hour[run],)
        ]
        lines.append(f"{hour['hour']:02d}:00  " + "  |  ".join(cells))
    for run, results in marks.items():
        halted = sum(hour[run]["hourly_drawdown"] >= PERMANENT_HALT for hour in hours)
        days = np.median([hour[run]["days_halted"] for hour in hours])
        year = np.median([hour[run]["year"] for hour in hours])
        passed = all(ok for _, ok in results.values())
        lines += [
            "",
            f"{run}: {'PASS' if passed else 'FAIL'}, median {year:+.1%} a year",
            *(f"  {'pass' if ok else 'FAIL'}  {name}: {v}" for name, (v, ok) in results.items()),
            f"  not scored  decision hours that reach the 10% halt: {halted} of 24",
            f"  not scored  median days that reach the 1.5% daily halt: {days:.0f}",
        ]
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    data = parser.parse_args().data
    closes, funding = closes_and_funding(data)
    with ProcessPoolExecutor(4) as pool:
        run = partial(one_hour, closes=closes, funding=funding, data=data)
        hours = list(pool.map(run, range(24)))
    print("\n".join(report(hours)))


if __name__ == "__main__":
    main()
