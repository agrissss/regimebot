import http.client
import json
import math
import shutil
import socket
import subprocess
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args

import ccxt
import pandas as pd
import pytest
import structlog
import yaml
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

from regimebot import cli
from regimebot.config import AppConfig, Timeframe, load_config
from regimebot.dashboard import explain
from regimebot.dashboard.bots import EUR_USD, Bot, chart, detail, find_bots, orders, summary
from regimebot.dashboard.market import CHART_BARS, Market
from regimebot.dashboard.server import STATIC, STATIC_DIR, make_server
from regimebot.data.exchange import CcxtExchange
from regimebot.db import repo
from regimebot.db.session import make_engine, session_scope, upgrade_to_head
from regimebot.engine.portfolio import Position
from regimebot.risk.manager import HALT_SEVERITY
from regimebot.types import (
    Bar,
    ExitReason,
    Fill,
    Mode,
    OrderSide,
    Regime,
    RiskDecision,
    RiskEvent,
    Side,
    Signal,
    Trade,
)

CONFIGS = Path(__file__).resolve().parents[1] / "config"
BTC, ETH = "BTC/USD:USD", "ETH/USD:USD"
DAY = timedelta(days=1)
D0 = datetime(2026, 3, 2, tzinfo=UTC)
NOW = D0 + 3 * DAY + timedelta(hours=6)
START = 10_000.0


def fill(symbol: str, ts: datetime, side: OrderSide, qty: float, price: float, ref: float) -> Fill:
    fee = qty * price * 0.0005
    return Fill(symbol, ts, side, qty, price, ref, fee, 0.0, "taker", price, price)


def target_position(symbol: str, side: Side, qty: float, entry: float, ts: datetime) -> Position:
    nan = math.nan
    return Position(
        symbol=symbol, strategy="daily_trend", side=side, regime=None, qty=qty, entry_price=entry,
        entry_ts=ts, stop=nan, initial_stop=nan, target=nan, atr_at_entry=nan, max_hold_bars=0,
        trail_atr_mult=None, best_price=entry, funding=1.5,
    )  # fmt: skip


def write_config(folder: Path, name: str, source: str, **changes: Any) -> AppConfig:
    raw = load_config(CONFIGS / source).model_dump(mode="json")
    raw["database_url"] = f"sqlite:///{folder}/{name}.db"
    for section, values in changes.items():
        raw[section] |= values
    path = folder / f"{name}.yaml"
    path.write_text(yaml.safe_dump(raw))
    return load_config(path)


FILLS = [
    fill(BTC, D0 + timedelta(seconds=20), OrderSide.BUY, 0.010, 50_010.0, 50_000.0),
    fill(BTC, D0 + timedelta(minutes=1, seconds=20), OrderSide.BUY, 0.010, 50_030.0, 50_000.0),
    fill(BTC, D0 + 2 * DAY + timedelta(seconds=20), OrderSide.SELL, 0.030, 51_980.0, 52_000.0),
    fill(ETH, D0 + DAY + timedelta(seconds=20), OrderSide.SELL, 0.5, 1_999.0, 2_000.0),
]
CLOSED = Trade(
    BTC, "daily_trend", Side.LONG, None, 0.02, FILLS[0].ts, FILLS[2].ts, 50_020.0, 51_980.0,
    math.nan, math.nan, 39.2, 1.02, 0.4, 37.78, ExitReason.SIGNAL, math.nan, 2,
)  # fmt: skip
SHORTS = [
    target_position(BTC, Side.SHORT, 0.010, 51_980.0, FILLS[2].ts),
    target_position(ETH, Side.SHORT, 0.5, 1_999.0, FILLS[3].ts),
]
MARKS = {BTC: 51_000.0, ETH: 2_050.0}
CASH = START + 39.2 - 0.4 - 2 * 1.5 - sum(f.fee for f in FILLS)
EQUITY = CASH + 0.010 * 980.0 - 0.5 * 51.0


def record(
    folder: Path,
    name: str,
    source: str,
    fills: Sequence[Fill] = (),
    trades: Sequence[Trade] = (),
    positions: Sequence[Position] = (),
    halts: Sequence[str] = (),
    cash: float = START,
) -> Engine:
    last_heard_of = NOW - timedelta(seconds=5)
    cfg = write_config(folder, name, source)
    upgrade_to_head(cfg.database_url)
    engine = make_engine(cfg.database_url)
    with session_scope(engine) as session:
        run = repo.create_run(session, Mode.PAPER, cfg)
        repo.save_fills(session, run, list(fills))
        repo.save_trades(session, run, list(trades))
        for p in positions:
            repo.save_open_position(session, run, p.symbol, p.to_state())
        state = {"cash": cash, "last_prices": MARKS, "stopped_at": None}
        repo.save_open_position(session, run, "__portfolio__", state)
        repo.save_open_position(session, run, "__risk__", {"halts": list(halts)})
        session.execute(
            text("UPDATE open_positions SET updated_at = :ts"),
            {"ts": last_heard_of.strftime("%Y-%m-%d %H:%M:%S.%f")},
        )
    return engine


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    engine = record(
        tmp_path, "trend_live", "kraken_trend_ls_fill.yaml", FILLS, [CLOSED], SHORTS, cash=CASH
    )
    with session_scope(engine) as session:
        repo.save_equity(session, 1, [(D0 + k * DAY, START + k, 0.1, 0.0) for k in range(1, 4)])
    write_config(tmp_path, "never_started", "kraken_trend_fast.yaml")
    return tmp_path


@pytest.fixture
def bot(folder: Path) -> Bot:
    return find_bots(folder)["trend_live"]


def daily(closes: list[float], last: datetime = D0 + 3 * DAY) -> pd.DataFrame:
    index = pd.DatetimeIndex([last - (len(closes) - 1 - i) * DAY for i in range(len(closes))])
    return pd.DataFrame({"close": closes}, index=index)


RISING = {s: daily([100.0 + i for i in range(150)]) for s in (BTC, ETH)}


def test_only_configs_with_a_paper_run_are_bots_and_no_database_is_created(folder: Path) -> None:
    with structlog.testing.capture_logs() as logs:
        assert list(find_bots(folder)) == ["trend_live"]
    assert not (folder / "never_started.db").exists()
    assert logs == []


def test_an_unreadable_database_is_left_out_with_a_warning(folder: Path) -> None:
    (folder / "never_started.db").write_bytes(b"not a database" * 100)
    with structlog.testing.capture_logs() as logs:
        assert list(find_bots(folder)) == ["trend_live"]
    assert [(e["event"], e["bot"]) for e in logs] == [("dashboard_bot_unreadable", "never_started")]


def test_the_dashboard_cannot_write_to_a_session_database(bot: Bot) -> None:
    with pytest.raises(OperationalError, match="readonly"), bot.engine.begin() as conn:
        conn.execute(text("DELETE FROM fills"))
    with bot.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM fills")).scalar() == len(FILLS)


def test_a_read_only_engine_does_not_create_a_missing_database(tmp_path: Path) -> None:
    missing = tmp_path / "new" / "missing.db"
    with pytest.raises(OperationalError, match="unable to open"):
        make_engine(f"sqlite:///{missing}", read_only=True).connect()
    assert not missing.parent.exists()
    missing.parent.mkdir()
    with pytest.raises(OperationalError, match="unable to open"):
        make_engine(f"sqlite:///{missing}", read_only=True).connect()
    assert not missing.exists()


def test_a_100_euro_wallet_is_shown_in_euros_and_a_big_one_in_dollars(bot: Bot) -> None:
    assert summary(bot, NOW)["eur_usd"] is None
    small = [load_config(path) for path in CONFIGS.glob("wallet100_*.yaml")]
    assert [cfg.backtest.initial_equity for cfg in small] == pytest.approx([100 * EUR_USD] * 8)


def test_a_small_wallet_carries_its_exchange_rate(tmp_path: Path) -> None:
    record(tmp_path, "small", "wallet100_trend.yaml", cash=106.95)
    row = summary(find_bots(tmp_path)["small"], NOW)
    assert (row["start"], row["eur_usd"]) == (106.95, EUR_USD)


def test_balance_is_cash_plus_open_positions_at_the_sessions_marks(bot: Bot) -> None:
    s = summary(bot, NOW)
    assert s["equity"] == pytest.approx(EQUITY)
    assert s["result"] == pytest.approx(EQUITY - START)
    assert [(p["coin"], p["side"], round(p["profit"], 2)) for p in s["positions"]] == [
        ("BTC", "short", 9.8),
        ("ETH", "short", -25.5),
    ]
    assert s["positions"][0]["stop"] is None
    assert s["valued"] == "Balance updated every hour and after each trade"


def test_profit_before_costs_less_every_cost_is_the_result(bot: Bot) -> None:
    c = detail(bot, RISING, NOW)["costs"]
    assert c["fees"] == pytest.approx(sum(f.fee for f in FILLS))
    assert c["slippage"] == pytest.approx(0.01 * 10 + 0.01 * 30 + 0.03 * 20 + 0.5 * 1)
    assert c["funding"] == pytest.approx(0.4 + 2 * 1.5)
    assert c["before_costs"] - c["fees"] - c["slippage"] - c["funding"] == pytest.approx(
        EQUITY - START
    )


@pytest.mark.parametrize(
    ("age", "stopped", "state"),
    [(5, None, "running"), (3600, None, "not_responding"), (3600, NOW.isoformat(), "stopped")],
)
def test_a_session_that_stopped_or_crashed_is_shown_as_such(
    folder: Path, bot: Bot, age: int, stopped: str | None, state: str
) -> None:
    with session_scope(make_engine(f"sqlite:///{folder}/trend_live.db")) as session:
        saved = {"cash": CASH, "last_prices": MARKS, "stopped_at": stopped}
        repo.save_open_position(session, 1, "__portfolio__", saved)
        session.execute(
            text("UPDATE open_positions SET updated_at = :ts"),
            {"ts": (NOW - timedelta(seconds=age)).strftime("%Y-%m-%d %H:%M:%S.%f")},
        )
    assert summary(bot, NOW)["state"] == state


@pytest.mark.parametrize(
    ("kind", "label"),
    [
        ("daily_loss", "Paused by its safety limit"),
        ("max_drawdown", "Stopped by its safety limit"),
        ("manual_kill", "Emergency stop"),
    ],
)
def test_a_halt_is_shown_beside_the_run_state(tmp_path: Path, kind: str, label: str) -> None:
    record(tmp_path, "halted", "kraken.yaml", halts=[kind])
    s = summary(find_bots(tmp_path)["halted"], NOW)
    assert (s["state"], s["halt"]["label"]) == ("running", label)
    late = summary(find_bots(tmp_path)["halted"], NOW + DAY)
    assert (late["state"], late["halt"]["label"]) == ("not_responding", label)
    assert late["valued"] == "The last balance it saved"


def test_every_halt_and_check_interval_has_words() -> None:
    assert set(HALT_SEVERITY) == set(explain.HALTS) <= set(explain.EVENTS)
    assert set(get_args(Timeframe)) == set(explain.EVERY)


def btc(k: float, side: OrderSide, qty: float, price: float = 50_000.0) -> Fill:
    return fill(BTC, D0 + k * DAY + timedelta(seconds=20), side, qty, price, price)


def test_an_order_is_named_by_what_it_did_to_the_position(tmp_path: Path) -> None:
    buy, sell = OrderSide.BUY, OrderSide.SELL
    fills = [btc(0, buy, 0.02), btc(1, buy, 0.01), btc(2, sell, 0.02), btc(3, sell, 0.01)]
    record(tmp_path, "one", "kraken.yaml", fills)
    items = detail(find_bots(tmp_path)["one"], {}, NOW)["activity"]
    assert [i["title"] for i in reversed(items)] == [
        "Bought BTC",
        "Added to BTC",
        "Trimmed BTC",
        "Closed BTC",
    ]


def test_slices_belong_to_one_order_until_the_fill_window_ends() -> None:
    cfg = load_config(CONFIGS / "kraken_trend_ls_fill.yaml")
    window = cfg.strategies.daily_trend.fill_minutes
    slices = [
        fill(BTC, D0 + timedelta(minutes=m), OrderSide.BUY, 0.01, 50_000.0, 50_000.0)
        for m in (0, window - 1, window)
    ]
    assert [(o.qty, len(o.stamps)) for o in orders(slices, cfg)] == [(0.02, 2), (0.01, 1)]


def test_a_resize_on_an_unchanged_trend_claims_no_cause(tmp_path: Path) -> None:
    fills = [btc(1, OrderSide.BUY, 0.02), btc(2, OrderSide.BUY, 0.01)]
    record(tmp_path, "one", "kraken.yaml", fills)
    added, bought = detail(find_bots(tmp_path)["one"], RISING, NOW)["activity"]
    assert added["why"] == "The trend is unchanged. It adjusted the size."
    assert bought["why"] == "3 of 3 trend checks point up."


def test_the_hold_bot_explains_itself_without_a_trend(tmp_path: Path) -> None:
    record(tmp_path, "one", "kraken_hold.yaml", [btc(1, OrderSide.BUY, 0.02)])
    d = detail(find_bots(tmp_path)["one"], RISING, NOW)
    assert d["activity"][0]["why"].startswith("Its daily size check")
    assert {o["text"] for o in d["outlook"]} == {"It wants to hold this whatever the price does."}


def test_missing_prices_are_not_shown_as_a_bot_with_no_records(bot: Bot) -> None:
    outlook = detail(bot, {BTC: RISING[BTC]}, NOW)["outlook"]
    assert [o["text"] for o in outlook[:2]] == [
        "3 of 3 trend checks point up.",
        "Prices for the trend check are not available right now.",
    ]


def playbook_position() -> Position:
    return Position(
        symbol=BTC, strategy="breakout", side=Side.LONG, regime=Regime.COMPRESSION, qty=0.01,
        entry_price=50_000.0, entry_ts=btc(2, OrderSide.BUY, 0.01).ts, stop=49_000.0,
        initial_stop=48_500.0, target=53_000.0, atr_at_entry=500.0, max_hold_bars=48,
        trail_atr_mult=None, best_price=50_000.0,
    )  # fmt: skip


def test_a_playbook_bot_names_its_setup_its_exit_and_its_price_lines(tmp_path: Path) -> None:
    opened, closed = btc(0, OrderSide.BUY, 0.01), btc(1, OrderSide.SELL, 0.01, 49_000.0)
    stopped = Trade(
        BTC, "breakout", Side.LONG, Regime.TREND_UP, 0.01, opened.ts, closed.ts, 50_000.0,
        49_000.0, 49_000.0, 53_000.0, -10.0, 0.5, 0.0, -10.5, ExitReason.STOP, -1.05, 9,
    )  # fmt: skip
    fills = [opened, closed, btc(2, OrderSide.BUY, 0.01)]
    engine = record(
        tmp_path, "one", "kraken_playbook_15m.yaml", fills, [stopped], [playbook_position()]
    )
    with session_scope(engine) as session:
        repo.save_regimes(
            session, 1, [(BTC, NOW, Regime.LIQUIDITY_STRESS, {}), (ETH, NOW, Regime.RANGE, {})]
        )
    bot = find_bots(tmp_path)["one"]
    d = detail(bot, {}, NOW)
    assert [i["why"] for i in d["activity"]] == [
        "It saw a breakout while the market was unusually quiet.",
        "The price reached its safety stop.",
        "It saw a breakout while the market was rising steadily.",
    ]
    assert d["valued"] == "Balance updated every 15 minutes and after each trade"
    assert [o["text"] for o in d["outlook"]] == [
        "The market is hard to trade: few buyers and sellers. It does not trade in this.",
        "The market is moving sideways.",
        "Nothing recorded yet.",
    ]
    lines = chart(bot, bars(4, DAY, D0 + 4 * DAY), BTC, "1d")["lines"]
    assert [(line["title"], line["price"]) for line in lines] == [
        ("Entry", 50_000.0),
        ("Stop", 49_000.0),
        ("Target", 53_000.0),
    ]


def test_skipped_and_unfinished_orders_name_their_coin(folder: Path, bot: Bot) -> None:
    def gave_up(rule: str, symbol: str) -> RiskDecision:
        return RiskDecision(False, 0.0, rule, f"{symbol}: 0.01 of target 0.03 left")

    rows = [
        (None, D0 + timedelta(minutes=30), gave_up("no_liquidity", BTC)),
        (None, D0 + timedelta(minutes=30), gave_up("no_liquidity", ETH)),
        (None, D0 + 2 * DAY, gave_up("expired", ETH)),
        (None, D0 + 2 * DAY, gave_up("expired", BTC)),
        (None, D0 + DAY + timedelta(minutes=5), gave_up("kill_switch", ETH)),
        (None, D0 + 2 * DAY + timedelta(seconds=10), gave_up("cancelled", BTC)),
    ]
    with session_scope(make_engine(f"sqlite:///{folder}/trend_live.db")) as session:
        repo.save_risk_decisions(session, 1, rows)
    items = [i for i in detail(bot, RISING, NOW)["activity"] if "order" in i["title"]]
    assert {(i["title"], i["why"]) for i in items} == {
        ("Did not finish an order: BTC", "Too little was being traded to fill all of it in time."),
        ("Skipped an order: ETH", "Too little was being traded to fill the order."),
        ("Did not finish an order: ETH", "It had not filled completely before the next check."),
        ("Skipped an order: BTC", "The signal was too old by the time it could trade."),
        ("Did not finish an order: ETH", "A safety limit or the emergency stop ended it early."),
        (
            "Skipped an order: BTC",
            "The bot stopped or closed everything before the order could trade.",
        ),
    }


def test_a_skipped_playbook_signal_names_its_coin(tmp_path: Path) -> None:
    engine = record(tmp_path, "one", "kraken_playbook_15m.yaml")
    signal = Signal("trend", ETH, D0, Side.LONG, 100.0, 95.0, 115.0, 2.0, Regime.TREND_UP, 48, None)
    with session_scope(engine) as session:
        (signal_id,) = repo.save_signals(session, 1, [signal])
        held = RiskDecision(False, 0.0, "position_exists", f"{ETH} is already open or pending")
        repo.save_risk_decisions(session, 1, [(signal_id, D0, held)])
    (item,) = detail(find_bots(tmp_path)["one"], {}, NOW)["activity"]
    assert (item["title"], item["why"]) == ("Skipped an order: ETH", "It already held that coin.")


def test_a_skipped_check_names_every_coin_it_missed(folder: Path, bot: Bot) -> None:
    missed = [RiskEvent(D0, "stale_data", f"{s}: no bar", "skip_symbol") for s in (BTC, ETH)]
    with session_scope(make_engine(f"sqlite:///{folder}/trend_live.db")) as session:
        repo.save_risk_events(session, 1, missed)
    titles = [i["title"] for i in detail(bot, RISING, NOW)["activity"]]
    assert titles.count("Skipped a check: BTC, ETH") == 1


@pytest.mark.parametrize(
    ("config", "words"),
    [
        ("kraken", "Checks whether the price is above its average over 20, 50 and 100 days. Buys "
         "when most checks point up, bets on a fall when most point down. Decides once a day."),
        ("kraken_trend_longflat", "Checks whether the price is above its average over 20, 50 and "
         "100 days. Buys when most checks point up, holds nothing when most point down. Decides "
         "once a day."),
        ("kraken_hold", "Always holds every coin, and holds less of a coin when its price swings "
         "more."),
        ("kraken_breakout_1h", "Looks for a breakout. Every trade has a safety stop and a profit "
         "target."),
    ],
)  # fmt: skip
def test_about_says_how_a_bot_decides(config: str, words: str) -> None:
    assert explain.about(load_config(CONFIGS / f"{config}.yaml")) == words


@pytest.mark.parametrize("rule", ["hold", "trend"])
def test_a_small_wallet_says_that_it_leaves_out_coins_it_cannot_afford(rule: str) -> None:
    big = {"hold": "kraken_hold", "trend": "kraken"}[rule]
    small_words = explain.about(load_config(CONFIGS / f"wallet100_{rule}.yaml"))
    big_words = explain.about(load_config(CONFIGS / f"{big}.yaml"))
    assert small_words == (
        big_words.replace("every coin", "every coin it can afford")
        + " Leaves out a coin when its share is below the exchange's smallest order."
    )


def test_activity_names_each_order_once_newest_first_with_its_reason(bot: Bot) -> None:
    items = detail(bot, RISING, NOW)["activity"]
    assert [i["title"] for i in items] == [
        "Switched BTC from up to down",
        "Bet against ETH",
        "Bought BTC",
    ]
    assert items[2]["detail"] == "0.02 BTC at $50,020"
    assert items[0]["profit"] == pytest.approx(37.78)
    assert "3 of 3 trend checks point up" in items[2]["why"]


def test_without_daily_candles_the_figures_still_load(bot: Bot) -> None:
    d = detail(bot, {}, NOW)
    assert d["activity"][0]["why"] == "Its daily trend check."
    assert json.dumps(d, allow_nan=False)


def test_the_balance_line_ends_at_the_balance_now(bot: Bot) -> None:
    curve = detail(bot, RISING, NOW)["curve"]
    assert [round(v, 2) for _, v in curve] == [10_001, 10_002, 10_003, round(EQUITY, 2)]
    assert [t for t, _ in curve] == sorted({t for t, _ in curve})


def bars(n: int, width: timedelta, last_close: datetime) -> list[Bar]:
    return [
        Bar(BTC, last_close - (n - 1 - i) * width, 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 5.0)
        for i in range(n)
    ]


def test_trades_are_marked_on_the_candle_they_happened_in(bot: Bot) -> None:
    view = chart(bot, bars(4, DAY, D0 + 4 * DAY), BTC, "1d")
    assert [c["time"] for c in view["candles"]] == [
        int((D0 + k * DAY).timestamp()) for k in range(4)
    ]
    assert [(m["time"], m["side"]) for m in view["markers"]] == [
        (int(D0.timestamp()), "buy"),
        (int((D0 + 2 * DAY).timestamp()), "sell"),
    ]
    assert [line["title"] for line in view["lines"]] == ["Entry"]
    assert view["live_product"] == "PF_XBTUSD"
    assert json.dumps(view, allow_nan=False)


def test_a_trade_older_than_the_chart_is_not_marked(bot: Bot) -> None:
    view = chart(bot, bars(2, DAY, D0 + 4 * DAY), BTC, "1d")
    assert [m["side"] for m in view["markers"]] == ["sell"]


def test_titles_tell_the_sessions_apart() -> None:
    names = [
        "kraken", "kraken_trend_longflat", "kraken_playbook_15m", "kraken_breakout_1h",
        "kraken_trend_ls_fill", "kraken_trend_fast", "kraken_trend_slow", "kraken_donchian",
        "kraken_momentum", "kraken_hold",
    ]  # fmt: skip
    small = [path.stem for path in CONFIGS.glob("wallet100_*.yaml")]
    titles = {n: explain.title(load_config(CONFIGS / f"{n}.yaml")) for n in [*names, *small]}
    assert (len(names), len(small)) == (10, 8)
    assert len({titles[n] for n in names}) == len(names)
    assert len({titles[n] for n in small}) == len(small)
    assert titles["kraken"] == titles["wallet100_trend"] == "Trend"
    assert titles["wallet100_trend_longflat"] == "Trend, buy only"
    assert titles["wallet100_candidate"] == "Trend, buy only, larger trades"


def test_events_are_put_in_plain_words() -> None:
    loss = RiskEvent(D0, "daily_loss", "equity 9720.00 <= 9760.74", "halt")
    assert explain.event_text(loss) == (
        "Safety limit reached",
        "It lost more than allowed in one day. It closes everything and waits until the next day.",
    )
    unknown = RiskEvent(D0, "brand_new_kind", "some detail", "none")
    assert explain.event_text(unknown) == ("Brand new kind", "some detail")


def test_a_stop_and_a_rejected_order_say_what_happened() -> None:
    assert explain.exit_reason(ExitReason.STOP) == "The price reached its safety stop."
    trailed = "The price turned back and reached the stop that follows it."
    assert explain.exit_reason(ExitReason.TRAIL) == trailed
    small = RiskDecision(False, 0.0, "too_small", "BTC/USD:USD: order notional 5.70 < 10.0")
    assert explain.rejection(small) == "The order would have been below the smallest size allowed."
    assert explain.market_words(Regime.COMPRESSION) == "unusually quiet"


class ChartClient:
    timeout = 0

    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def fetch_ohlcv(self, symbol: str, timeframe: str, since: int, limit: int) -> list[list[float]]:
        self.calls += 1
        if self.fail:
            raise ccxt.NetworkError("down")
        hour, last = 3_600_000, int(NOW.timestamp() * 1000)
        first = last - (last - since) // hour * hour
        return [[t, 10.0, 12.0, 9.0, 11.0, 3.0] for t in range(first, last + 1, hour)][:limit]


def market(client: ChartClient, clock: Callable[[], float] = lambda: 0.0) -> Market:
    return Market(
        lambda _: CcxtExchange("fake", client, sleep=lambda _: None, max_retries=0),
        now=lambda: NOW + timedelta(minutes=10),
        clock=clock,
    )


def test_the_chart_includes_the_candle_still_forming() -> None:
    got = market(ChartClient()).candles("fake", BTC, "1h")
    assert [b.ts for b in got[-3:]] == [NOW + timedelta(hours=h) for h in (-1, 0, 1)]
    assert len(got) >= CHART_BARS


def test_candles_are_cached_for_a_few_seconds() -> None:
    client = ChartClient()
    m = market(client, clock=iter([0.0, 1.0, 100.0]).__next__)
    for _ in range(3):
        m.candles("fake", BTC, "1h")
    assert client.calls == 2


def test_an_exchange_that_is_down_is_not_asked_again_at_once() -> None:
    client = ChartClient(fail=True)
    seconds_to_give_up, waited = 11.0, [0.0]
    m = market(client, clock=lambda: waited[0] + client.calls * seconds_to_give_up)
    for seconds, calls in ((0.0, 1), (10.0, 1), (100.0, 2)):
        waited[0] = seconds
        with pytest.raises(ccxt.NetworkError):
            m.candles("fake", BTC, "1h")
        assert client.calls == calls


@pytest.fixture
def serve(folder: Path) -> Iterator[Any]:
    servers = []

    def start(client: ChartClient) -> Any:
        server = make_server(0, find_bots(folder), market(client), now=lambda: NOW)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        port = server.server_address[1]

        def get(path: str, host: str | None = None, method: str = "GET") -> tuple[int, Any, str]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request(method, path, headers={"Host": host or f"localhost:{port}"})
            reply = conn.getresponse()
            body = reply.read().decode()
            conn.close()
            return reply.status, reply.headers, body

        return get

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_page_and_its_data_are_served_with_a_strict_policy(serve: Any) -> None:
    get = serve(ChartClient())
    assert set(STATIC) == {f.name for f in STATIC_DIR.iterdir()}
    for path in ("/", *(f"/{name}" for name in STATIC)):
        status, headers, body = get(path)
        assert status == 200 and body, path
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
    status, _, body = get("/api/bots")
    assert status == 200
    assert [b["key"] for b in json.loads(body)["bots"]] == ["trend_live"]
    assert json.loads(get("/api/bots/trend_live")[2])["costs"]
    status, _, body = get("/api/bots/trend_live/candles?symbol=BTC/USD:USD&timeframe=1h")
    assert status == 200
    assert json.loads(body)["candles"][-1]["time"] == int(NOW.timestamp())


@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1.evil.example"])
def test_another_website_cannot_read_the_dashboard(serve: Any, host: str) -> None:
    status, _, body = serve(ChartClient())("/api/bots", host=host)
    assert status == 403
    assert "trend_live" not in body


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/nope", 404),
        ("/../config/default.yaml", 404),
        ("/api/bots/unknown", 404),
        ("/api/bots/trend_live/candles?symbol=DOGE/USD:USD&timeframe=1h", 400),
        ("/api/bots/trend_live/candles?symbol=BTC/USD:USD&timeframe=9y", 400),
        ("/api/bots/trend_live/candles", 400),
    ],
)
def test_bad_requests_are_refused(serve: Any, path: str, status: int) -> None:
    assert serve(ChartClient())(path)[0] == status


def test_nothing_can_be_changed_through_the_server(serve: Any) -> None:
    get = serve(ChartClient())
    assert {get("/api/bots", method=m)[0] for m in ("POST", "PUT", "DELETE")} == {501}


def test_an_exchange_failure_only_costs_the_chart(serve: Any) -> None:
    get = serve(ChartClient(fail=True))
    status, _, body = get("/api/bots/trend_live/candles?symbol=BTC/USD:USD&timeframe=1h")
    assert status == 502
    assert "did not answer" in json.loads(body)["error"]
    assert get("/api/bots/trend_live")[0] == 200


def test_the_command_says_when_there_is_nothing_to_show(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "DEFAULT_CONFIG_PATH", tmp_path / "default.yaml")
    result = CliRunner().invoke(cli.app, ["dashboard", "--no-open"])
    assert result.exit_code == 1
    assert "no paper sessions found from this folder" in result.output


def test_the_command_says_when_the_port_is_taken(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "DEFAULT_CONFIG_PATH", folder / "default.yaml")
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        result = CliRunner().invoke(cli.app, ["dashboard", "--no-open", "--port", str(port)])
    assert result.exit_code == 1
    assert f"port {port} is not available" in result.output


@pytest.mark.parametrize("port", ["0", "80", "65536"])
def test_the_command_refuses_ports_the_page_cannot_use(port: str) -> None:
    result = CliRunner().invoke(cli.app, ["dashboard", "--no-open", "--port", port])
    assert result.exit_code == 2


def test_the_command_opens_the_page_and_stops_on_ctrl_c(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    def stop(_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "DEFAULT_CONFIG_PATH", folder / "default.yaml")
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", stop)
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    result = CliRunner().invoke(cli.app, ["dashboard", "--port", str(port)])
    assert result.exit_code == 0
    assert opened == [f"http://localhost:{port}/"]
    assert "dashboard stopped" in result.output


def test_the_page_script_passes_its_own_tests() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs Node to run the page's script")
    out = subprocess.run(
        [node, "--test", str(Path(__file__).parent / "dashboard_page.test.mjs")],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr
