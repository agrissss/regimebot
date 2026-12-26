from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import trend_24_hours as study
from trend_24_hours import COINS, FUTURES, START, Market, Replay, Venue

DAYS = pd.date_range(START, periods=3)


def flat_market(btc: list[float], funding: float = 0.0) -> Market:
    usd = pd.DataFrame({"BTC": btc, "ETH": 100.0, "SOL": 10.0}, index=DAYS)
    paid = pd.DataFrame(0.0, index=DAYS, columns=list(COINS))
    paid.loc[DAYS[1], "BTC"] = funding
    return Market(usd, paid, np.array([1.25, 1.25, 1.25]), np.zeros(3))


def btc_only(*weights: float) -> np.ndarray:
    return np.array([[w, 0.0, 0.0] for w in weights])


def random_walk(days: int) -> pd.DataFrame:
    steps = np.random.default_rng(1).normal(0, 0.03, (days, len(COINS)))
    index = pd.date_range("2024-01-01", periods=days)
    return pd.DataFrame(100 * np.exp(steps.cumsum(axis=0)), index=index, columns=list(COINS))


def test_futures_replay_books_price_moves_funding_and_costs_in_euro() -> None:
    market = flat_market([50_000.0, 55_000.0, 55_000.0], funding=0.001)
    run = study.replay(market, btc_only(0.5, 0.5, 0.0), FUTURES)
    held = 0.0012
    opened = 100 - held * 40_000 * 8e-4
    moved = opened + held * (5_000 - 55_000 * 0.001) / 1.25
    closed = moved - held * 44_000 * 8e-4
    assert run.held[:, 0].tolist() == pytest.approx([held, held, 0.0])
    assert run.balances.tolist() == pytest.approx([opened, moved, closed])


def test_spot_replay_pays_for_the_coins_and_skips_orders_under_the_minimum() -> None:
    market = flat_market([50_000.0, 55_000.0, 55_000.0], funding=0.5)
    run = study.replay(market, btc_only(0.5, 0.5, 0.0), study.SPOT)
    bought = 100 * 0.5 / 40_000
    opened = 100 - 50 * 23e-4
    moved = opened + bought * 4_000
    assert run.held[:, 0].tolist() == pytest.approx([bought, bought, 0.0])
    assert run.balances.tolist() == pytest.approx([opened, moved, moved - bought * 44_000 * 23e-4])
    too_small = study.replay(market, btc_only(0.03, 0.03, 0.03), study.SPOT)
    assert too_small.balances.tolist() == [100.0] * 3


@pytest.mark.parametrize("rule", ["trend", "breakout"])
def test_a_weight_never_depends_on_later_prices(rule: str) -> None:
    def weights(prices: pd.DataFrame) -> np.ndarray:
        if rule == "trend":
            return study.trend_weights(prices)
        return study.breakout_weights(prices, study.breakout_signal(prices))

    prices, today = random_walk(420), 400
    changed = prices.copy()
    changed.iloc[today + 1 :] *= 3
    before = weights(prices)
    assert before[: today + 1].any()
    np.testing.assert_array_equal(before[: today + 1], weights(changed)[: today + 1])


def test_a_decision_uses_the_exchange_rate_published_the_day_before(tmp_path: Path) -> None:
    (tmp_path / "ecb").mkdir()
    dates = [f"2024-01-0{day}" for day in (1, 2, 3)]
    for name, values in (("fx", [1.1, 1.2, 1.3]), ("dfr", [4.0, 1.0, -0.5])):
        rows = pd.DataFrame({"TIME_PERIOD": dates, "OBS_VALUE": values})
        rows.to_csv(tmp_path / "ecb" / f"{name}.csv", index=False)
    hours = pd.date_range("2024-01-02", "2024-01-03 23:00", freq="h")
    closes = pd.DataFrame(100.0, index=hours, columns=list(COINS))
    funding = pd.DataFrame(0.001, index=hours[::8], columns=list(COINS))
    market = study.market_at(12, closes, funding, tmp_path)
    assert market.eur_usd.tolist() == [1.1, 1.2]
    assert market.cash_rate.tolist() == [0.01, 0.0]
    assert market.funding["BTC"].tolist() == pytest.approx([0.0, 0.003])


def test_halts_are_counted_on_every_hour_between_two_decisions() -> None:
    market = flat_market([50_000.0, 50_000.0, 50_000.0])
    balances = pd.Series([100.0, 100.0], index=DAYS[:2])
    run = Replay(balances, btc_only(0.001, 0.001))
    hours = pd.date_range(DAYS[0], periods=48, freq="h")
    closes = pd.DataFrame({"BTC": 50_000.0, "ETH": 100.0, "SOL": 10.0}, index=hours)
    closes.loc[hours[5], "BTC"] = 35_000.0
    closes.loc[hours[30], "BTC"] = 48_000.0
    hourly = study.hourly_balances(run, market, closes, 0)
    assert hourly.iloc[[0, 5, 6, 30]].tolist() == pytest.approx([100.0, 88.0, 100.0, 98.4])
    assert study.halts(run, market, closes, 0) == {
        "hourly_drawdown": pytest.approx(0.12),
        "days_halted": 2,
    }


def test_doubling_the_costs_keeps_the_kind_of_market() -> None:
    assert study.doubled(study.SPOT) == Venue(46e-4, spot=True)
