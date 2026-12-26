import sqlite3
import statistics
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import trend_24_hours as study
from trend_24_hours import COINS, FUTURES, SPOT, START, Market, Replay, Venue


def market_of(btc: list[float], funding: float = 0.0, days_before_start: int = 0) -> Market:
    days = pd.date_range(START - pd.Timedelta(days=days_before_start), periods=len(btc))
    usd = pd.DataFrame({"BTC": btc, "ETH": 100.0, "SOL": 10.0}, index=days)
    paid = pd.DataFrame(0.0, index=days, columns=list(COINS))
    paid.loc[days[1], "BTC"] = funding
    return Market(usd, paid, np.full(len(btc), 1.25), np.zeros(len(btc)))


def btc_only(*weights: float) -> np.ndarray:
    return np.array([[w, 0.0, 0.0] for w in weights])


def random_walk(index: pd.DatetimeIndex, step: float) -> pd.DataFrame:
    steps = np.random.default_rng(1).normal(0, step, (len(index), len(COINS)))
    return pd.DataFrame(100 * np.exp(steps.cumsum(axis=0)), index=index, columns=list(COINS))


def one_coin(prices: np.ndarray) -> pd.DataFrame:
    falling = 100 * 0.99 ** np.arange(len(prices))
    index = pd.date_range("2024-01-01", periods=len(prices))
    return pd.DataFrame({"BTC": prices, "ETH": falling, "SOL": falling}, index=index)


def climbing(days: int, small: float, large: float) -> np.ndarray:
    return 100 * np.cumprod(np.where(np.arange(days) % 2, 1 + large, 1 + small))


def write_ecb(folder: Path, dates: list[str], fx: list[float], deposit: list[float]) -> None:
    (folder / "ecb").mkdir()
    for name, values in (("fx", fx), ("dfr", deposit)):
        rows = pd.DataFrame({"TIME_PERIOD": dates, "OBS_VALUE": values})
        rows.to_csv(folder / "ecb" / f"{name}.csv", index=False)


def test_the_history_is_read_at_full_hours_per_coin(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "regimebot.db")
    db.execute("CREATE TABLE candles (symbol, timeframe, ts, close)")
    db.execute("CREATE TABLE funding_rates (symbol, ts, rate)")
    for number, coin in enumerate(COINS, start=1):
        symbol = f"{coin}/USDT:USDT"
        for timeframe, ts, close in (
            ("1m", "2024-01-01 05:00:00.000000", number),
            ("1m", "2024-01-01 05:01:00.000000", 98),
            ("15m", "2024-01-01 05:00:00.000000", 99),
        ):
            db.execute("INSERT INTO candles VALUES (?, ?, ?, ?)", (symbol, timeframe, ts, close))
        funded = (symbol, "2024-01-01 08:00:00.004000", number / 1000)
        db.execute("INSERT INTO funding_rates VALUES (?, ?, ?)", funded)
    db.commit()
    db.close()
    closes, funding = study.closes_and_funding(tmp_path)
    assert closes.index.tolist() == [pd.Timestamp("2024-01-01 05:00")]
    assert closes.iloc[0].to_dict() == {"BTC": 1, "ETH": 2, "SOL": 3}
    assert funding.index.tolist() == [pd.Timestamp("2024-01-01 08:00")]
    assert funding.iloc[0].to_dict() == {"BTC": 0.001, "ETH": 0.002, "SOL": 0.003}


def test_a_decision_uses_its_own_hour_and_the_exchange_rate_of_the_day_before(
    tmp_path: Path,
) -> None:
    write_ecb(
        tmp_path, ["2024-01-01", "2024-01-02", "2024-01-03"], [1.1, 1.2, 1.3], [4.0, 1.0, -0.5]
    )
    hours = pd.date_range("2024-01-02", "2024-01-03 23:00", freq="h")
    closes = pd.DataFrame({coin: np.arange(48.0) for coin in COINS}, index=hours)
    rates = np.array([1, 2, 4, 8, 16, 32]) / 10_000
    funding = pd.DataFrame({coin: rates for coin in COINS}, index=hours[::8])
    market = study.market_at(12, closes, funding, tmp_path)
    assert market.usd["BTC"].tolist() == [12.0, 36.0]
    assert market.eur_usd.tolist() == [1.1, 1.2]
    assert market.cash_rate.tolist() == [0.01, 0.0]
    since_the_last_decision = (4 + 8 + 16) / 10_000
    assert market.funding["BTC"].tolist() == pytest.approx([0.0, since_the_last_decision])


def test_trend_weights_aim_at_a_third_of_15_percent_volatility_a_coin() -> None:
    rising = study.trend_weights(one_coin(climbing(120, 0.01, 0.03)))[-1]
    volatility = 0.01 * (30 / 29) ** 0.5 * 365**0.5
    assert rising.tolist() == pytest.approx([0.15 / 3 / volatility, 0, 0])
    calm = study.trend_weights(one_coin(climbing(120, 0.001, 0.002)))[-1]
    assert calm.tolist() == [0.75, 0, 0]
    all_calm = one_coin(climbing(120, 0.001, 0.002))
    all_calm["ETH"] = all_calm["SOL"] = all_calm["BTC"]
    assert study.trend_weights(all_calm)[-1].tolist() == pytest.approx([1 / 3] * 3)


def test_the_trend_signal_is_the_mean_of_three_averages() -> None:
    dip_then_recovery = np.r_[np.full(60, 200.0), np.full(30, 100.0), climbing(30, 0.01, 0.03)]
    prices = one_coin(dip_then_recovery)
    now = prices["BTC"].iloc[-1]
    above = [now > prices["BTC"].tail(n).mean() for n in (20, 50, 100)]
    assert above == [True, True, True]
    shallow = one_coin(np.r_[np.full(60, 400.0), np.full(30, 100.0), climbing(30, 0.01, 0.03)])
    assert [shallow["BTC"].iloc[-1] > shallow["BTC"].tail(n).mean() for n in (20, 50, 100)] == [
        True,
        True,
        False,
    ]
    full, third = (study.trend_weights(p)[-1, 0] for p in (prices, shallow))
    assert third == pytest.approx(full / 3)


def test_the_trend_averages_cover_20_50_and_100_days() -> None:
    closes, dip = np.full(230, 100.0), 110
    closes[dip] = 50.0
    weight = study.trend_weights(one_coin(closes))[:, 0]
    assert weight[dip + 20] / weight[dip + 19] == pytest.approx(2 / 3)
    assert weight[[dip + 49, dip + 50]].tolist() == pytest.approx([0.75 * 2 / 3, 0.75 / 3])
    assert weight[[dip + 99, dip + 100]].tolist() == pytest.approx([0.75 / 3, 0])


def test_the_breakout_uses_nine_speeds() -> None:
    signal = study.breakout_signal(one_coin(climbing(400, 0.01, 0.03)))["BTC"].to_numpy()
    days_until_each_speed_enters = np.flatnonzero(np.diff(signal)) + 2
    assert days_until_each_speed_enters.tolist() == [5, 10, 20, 30, 60, 90, 150, 250, 360]


def test_breakout_enters_at_a_new_high_and_leaves_at_a_stop_that_only_rises() -> None:
    closes = np.array([1, 2, 3, 9, 8, 7.5, 8.3, 8.2])
    assert study.breakout_state(closes, 3).tolist() == [0, 0, 1, 1, 1, 1, 1, 0]


def test_breakout_weights_aim_at_a_third_of_25_percent_volatility_a_coin() -> None:
    prices = one_coin(climbing(400, 0.01, 0.03))
    signal = study.breakout_signal(prices)
    assert signal.iloc[-1].tolist() == [1, 0, 0]
    assert signal["BTC"].iloc[200] == pytest.approx(7 / 9)
    volatility = 0.01 * (90 / 89) ** 0.5 * 365**0.5
    weights = study.breakout_weights(prices, signal)[-1]
    assert weights.tolist() == pytest.approx([0.25 / 3 / volatility, 0, 0])
    calm = one_coin(climbing(400, 0.001, 0.002))
    assert study.breakout_weights(calm, signal)[-1].tolist() == pytest.approx([2 / 3, 0, 0])


@pytest.mark.parametrize("rule", ["trend", "breakout"])
def test_a_weight_never_depends_on_later_prices(rule: str) -> None:
    def weights(prices: pd.DataFrame) -> np.ndarray:
        if rule == "trend":
            return study.trend_weights(prices)
        return study.breakout_weights(prices, study.breakout_signal(prices))

    prices, today = random_walk(pd.date_range("2024-01-01", periods=420), 0.03), 400
    changed = prices.copy()
    changed.iloc[today + 1 :] *= 3
    before = weights(prices)
    assert before[: today + 1].any()
    np.testing.assert_array_equal(before[: today + 1], weights(changed)[: today + 1])


def test_futures_replay_books_price_moves_funding_and_costs_in_euro() -> None:
    market = market_of([50_000.0, 55_000.0, 55_000.0], funding=0.001)
    run = study.replay(market, btc_only(0.5, 0.5, 0.0), FUTURES)
    held = 0.0012
    opened = 100 - held * 40_000 * 8e-4
    moved = opened + held * (5_000 - 55_000 * 0.001) / 1.25
    closed = moved - held * 44_000 * 8e-4
    assert run.held[:, 0].tolist() == pytest.approx([held, held, 0.0])
    assert run.balances.tolist() == pytest.approx([opened, moved, closed])


def test_spot_replay_pays_for_the_coins_and_skips_orders_under_the_minimum() -> None:
    market = market_of([50_000.0, 55_000.0, 55_000.0], funding=0.5)
    run = study.replay(market, btc_only(0.5, 0.5, 0.0), SPOT)
    bought = 100 * 0.5 / 40_000
    opened = 100 - 50 * 23e-4
    moved = opened + bought * 4_000
    closed = moved - bought * 44_000 * 23e-4
    assert run.held[:, 0].tolist() == pytest.approx([bought, bought, 0.0])
    assert run.balances.tolist() == pytest.approx([opened, moved, closed])
    too_small = study.replay(market, btc_only(0.03, 0.03, 0.03), SPOT)
    assert too_small.balances.tolist() == [100.0] * 3


def test_spot_never_spends_more_than_the_wallet_holds() -> None:
    run = study.replay(market_of([50_000.0] * 2), btc_only(1.0, 1.0), SPOT)
    assert run.held[0, 0] == pytest.approx(100 / (40_000 * 1.0023))


@pytest.mark.parametrize(("second", "resized"), [(0.506, False), (0.514, True)])
def test_trend_resizes_when_the_target_is_off_by_one_percent_of_the_wallet(
    second: float, resized: bool
) -> None:
    run = study.replay(market_of([500.0] * 2), btc_only(0.5, second), SPOT)
    assert (run.held[1, 0] != run.held[0, 0]) == resized


@pytest.mark.parametrize(
    ("second", "signal", "resized"), [(0.6, 1.0, False), (0.65, 1.0, True), (0.6, 0.5, True)]
)
def test_breakout_resizes_when_the_signal_changes_or_the_target_is_20_percent_off(
    second: float, signal: float, resized: bool
) -> None:
    signals = btc_only(1.0, signal)
    run = study.replay(
        market_of([50_000.0] * 2), btc_only(0.5, second), SPOT, resize_on_change_of=signals
    )
    assert (run.held[1, 0] != run.held[0, 0]) == resized


def test_halts_are_counted_on_every_hour_between_two_decisions() -> None:
    market = market_of([1.0, 1.0, 50_000.0, 50_000.0], days_before_start=2)
    market.eur_usd[:] = [9.0, 9.0, 1.25, 2.0]
    run = Replay(pd.Series([100.0, 100.0], index=market.usd.index[2:]), btc_only(0.001, 0.001))
    hours = pd.date_range(START - pd.Timedelta(days=2), periods=5 * 24, freq="h")
    closes = pd.DataFrame({"BTC": 50_000.0, "ETH": 100.0, "SOL": 10.0}, index=hours)
    first_decision, second_decision = START + pd.Timedelta(hours=7), START + pd.Timedelta(hours=31)
    closes.loc[first_decision - pd.Timedelta(hours=1), "BTC"] = 1.0
    closes.loc[first_decision + pd.Timedelta(hours=5), "BTC"] = 35_000.0
    closes.loc[second_decision - pd.Timedelta(hours=1), "BTC"] = 48_000.0
    closes.loc[second_decision + pd.Timedelta(hours=1), "BTC"] = 48_000.0
    closes.loc[second_decision + pd.Timedelta(hours=24), "BTC"] = 1.0
    hourly = study.hourly_balances(run, market, closes, 7)
    assert (hourly.index[0], len(hourly)) == (first_decision, 48)
    assert hourly.iloc[[0, 5, 6, 23, 24, 25]].tolist() == pytest.approx(
        [100.0, 88.0, 100.0, 98.4, 100.0, 99.0]
    )
    assert study.halts(run, market, closes, 7) == {
        "hourly_drawdown": pytest.approx(0.12),
        "days_halted": 2,
    }


def test_measures_of_a_short_history() -> None:
    days = pd.DatetimeIndex(["2025-03-30", "2025-03-31", "2025-04-01"])
    run = Replay(pd.Series([110.0, 99.0, 121.0], index=days), btc_only(0, 0, 0))
    daily = [0.1, -0.1, 121 / 99 - 1]
    assert study.measures(run) == {
        "year": pytest.approx(1.21 ** (365 / 3) - 1),
        "sharpe": pytest.approx(statistics.mean(daily) / statistics.stdev(daily) * 365**0.5),
        "drawdown": pytest.approx(0.1),
        "recent": pytest.approx(121 / 99 - 1),
    }


def test_each_candidate_is_replayed_with_its_own_signal_and_costs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hours = pd.date_range(START - pd.Timedelta(days=380), START + pd.Timedelta(days=200), freq="h")
    closes = random_walk(hours, 0.006)
    funding = pd.DataFrame(1e-4, index=hours[::8], columns=list(COINS))
    days = pd.date_range(hours[0] - pd.Timedelta(days=1), hours[-1])
    euro = 1.1 + 0.3 * np.sin(np.arange(len(days)) / 15)
    write_ecb(tmp_path, list(days.strftime("%Y-%m-%d")), list(euro), [2.0] * len(days))
    monkeypatch.setattr(study, "RECENT", START + pd.Timedelta(days=100))
    result = study.one_hour(7, closes, funding, tmp_path)

    market = study.market_at(7, closes, funding, tmp_path)
    dollar, in_euro = study.trend_weights(market.usd), study.trend_weights(market.eur)
    signal = study.breakout_signal(market.usd)
    breakout, changes = study.breakout_weights(market.usd, signal), signal.to_numpy()
    runs = {
        "futures": study.replay(market, dollar, Venue(8e-4, spot=False)),
        "futures_2x": study.replay(market, dollar, Venue(16e-4, spot=False)),
        "spot": study.replay(market, in_euro, Venue(23e-4, spot=True)),
        "spot_2x": study.replay(market, in_euro, Venue(46e-4, spot=True)),
        "spot_usd": study.replay(market, dollar, Venue(23e-4, spot=True)),
        "spot_usd_2x": study.replay(market, dollar, Venue(46e-4, spot=True)),
        "breakout": study.replay(market, breakout, FUTURES, resize_on_change_of=changes),
    }
    big = study.replay(market, breakout, FUTURES, wallet=1e4, resize_on_change_of=changes)
    expected = {name: study.measures(run) for name, run in runs.items()}
    for name in ("futures", "spot", "spot_usd", "breakout"):
        expected[name] |= study.halts(runs[name], market, closes, 7)
    expected["breakout_10k"] = study.measures(big, 1e4)
    assert len({run["year"] for run in expected.values()}) == len(expected)
    assert result == expected | {"hour": 7, "cash": pytest.approx((1 + 0.02 / 365) ** 365 - 1)}


def test_shifted_runs_are_beaten_only_by_weights_that_met_the_rise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(study, "SHIFTS", 20)
    rise = np.r_[np.full(60, 50_000.0), np.linspace(50_000, 90_000, 40), np.full(60, 90_000.0)]
    market = market_of(list(rise))
    during = np.zeros((160, 3))
    during[60:100, 0] = 0.5
    assert study.shifted_runs_beaten(market, during, 0, 160) == 20
    market.usd["BTC"] = rise[::-1]
    assert study.shifted_runs_beaten(market, during, 0, 160) == 0


CASH = 0.02
EVERY_RUN = ("futures", "spot", "spot_usd", "breakout")


def hours_that_just_pass() -> list[dict]:
    hours = []
    for hour in range(24):
        scored = {
            "year": 0.021 if hour < 20 else CASH,
            "sharpe": 0.5,
            "drawdown": 0.20 if hour == 0 else 0.01,
            "recent": 0.01 if hour < 16 else 0.0,
            "hourly_drawdown": 0.10 if hour < 5 else 0.099,
            "days_halted": 3,
        }
        hours.append(
            {"hour": hour, "cash": CASH}
            | {run: dict(scored) for run in EVERY_RUN}
            | {f"{run}_2x": {"year": 0.021} for run in EVERY_RUN[:3]}
            | {"breakout_10k": {"year": 0.0409}, "beaten": 190}
        )
        hours[-1]["breakout"]["sharpe"] = 0.61
    return hours


def failed(hours: list[dict]) -> set[tuple[str, str]]:
    marks = study.verdicts(hours)
    assert tuple(marks) == EVERY_RUN
    return {(run, mark) for run in marks for mark, (_, ok) in marks[run].items() if not ok}


def test_every_pass_mark_accepts_its_limit() -> None:
    assert failed(hours_that_just_pass()) == set()


@pytest.mark.parametrize("run", EVERY_RUN)
@pytest.mark.parametrize(
    ("measure", "hour", "value", "mark"),
    [
        ("year", 19, CASH, "hours above cash"),
        ("drawdown", 5, 0.201, "deepest drawdown"),
        ("recent", 15, 0.0, "hours above zero since 2025-04"),
    ],
)
def test_one_hour_past_a_common_mark_fails_that_run_only(
    run: str, measure: str, hour: int, value: float, mark: str
) -> None:
    hours = hours_that_just_pass()
    hours[hour][run][measure] = value
    assert failed(hours) == {(run, mark)}


@pytest.mark.parametrize(
    ("run", "measure", "value", "expected"),
    [
        ("futures_2x", "year", CASH, ("futures", "median year at doubled costs")),
        ("spot_2x", "year", CASH, ("spot", "median year at doubled costs")),
        ("spot_usd_2x", "year", CASH, ("spot_usd", "median year at doubled costs")),
        ("futures", "sharpe", 0.49, ("futures", "median Sharpe")),
        ("breakout", "sharpe", 0.59, ("breakout", "Sharpe above candidate 1")),
        ("breakout_10k", "year", 0.0411, ("breakout", "gap to 10,000 EUR")),
    ],
)
def test_a_median_past_its_mark_fails(
    run: str, measure: str, value: float, expected: tuple[str, str]
) -> None:
    hours = hours_that_just_pass()
    for hour in hours:
        hour[run][measure] = value
    assert failed(hours) == {expected}


def test_too_few_beaten_shifted_runs_fail_the_futures_rule() -> None:
    hours = hours_that_just_pass()
    hours[0]["beaten"] = 189
    assert failed(hours) == {("futures", "shifted runs beaten")}


def test_the_report_names_the_failure_and_counts_halts_on_hourly_marks() -> None:
    hours = hours_that_just_pass()
    hours[5]["spot"]["drawdown"] = 0.25
    lines = study.report(hours)
    assert lines[0] == "cash +2.00% a year"
    assert lines[6].startswith(
        "05:00  futures +2.1% dd 1.0% since 2025-04 +1.0%  |  spot +2.1% dd 25"
    )
    assert "futures: PASS, median +2.1% a year" in lines
    spot = lines[lines.index("spot: FAIL, median +2.1% a year") :]
    assert spot[2] == "  FAIL  deepest drawdown: 25.0%"
    assert lines.count("  not scored  decision hours that reach the 10% halt: 5 of 24") == 4
    assert lines.count("  not scored  median days that reach the 1.5% daily halt: 3") == 4
