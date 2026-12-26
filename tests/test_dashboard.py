"""The local dashboard: figures, plain-word reasons and the loopback server."""

import http.client
import json
import math
import shutil
import subprocess
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import ccxt
import pandas as pd
import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from regimebot.config import AppConfig, load_config
from regimebot.dashboard import explain
from regimebot.dashboard.bots import Bot, chart, detail, find_bots, summary
from regimebot.dashboard.market import CHART_BARS, Market
from regimebot.dashboard.server import STATIC, make_server
from regimebot.data.exchange import CcxtExchange
from regimebot.db import repo
from regimebot.db.session import make_engine, session_scope, upgrade_to_head
from regimebot.engine.portfolio import Position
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
    raw = yaml.safe_load((CONFIGS / source).read_text())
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


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    cfg = write_config(tmp_path, "trend_live", "kraken_trend_ls_fill.yaml")
    upgrade_to_head(cfg.database_url)
    with session_scope(make_engine(cfg.database_url)) as session:
        run = repo.create_run(session, Mode.PAPER, cfg)
        repo.save_fills(session, run, FILLS)
        repo.save_trades(session, run, [CLOSED])
        repo.save_equity(session, run, [(D0 + k * DAY, START + k, 0.1, 0.0) for k in range(1, 4)])
        for p in SHORTS:
            repo.save_open_position(session, run, p.symbol, p.to_state())
        valued = {s: (NOW - timedelta(hours=1)).isoformat() for s in MARKS}
        state = {"cash": CASH, "last_prices": MARKS, "last_bar": valued, "stopped_at": None}
        repo.save_open_position(session, run, "__portfolio__", state)
        repo.save_open_position(session, run, "__risk__", {"halts": []})
        session.execute(
            text("UPDATE open_positions SET updated_at = :ts"),
            {"ts": (NOW - timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S.%f")},
        )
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
    assert list(find_bots(folder)) == ["trend_live"]
    assert not (folder / "never_started.db").exists()


def test_the_dashboard_cannot_write_to_a_session_database(bot: Bot) -> None:
    with pytest.raises(OperationalError, match="readonly"), bot.engine.begin() as conn:
        conn.execute(text("DELETE FROM fills"))
    with bot.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM fills")).scalar() == len(FILLS)


def test_balance_is_cash_plus_open_positions_at_the_sessions_marks(bot: Bot) -> None:
    s = summary(bot, NOW)
    assert s["equity"] == pytest.approx(EQUITY)
    assert s["result"] == pytest.approx(EQUITY - START)
    assert [(p["coin"], p["side"], round(p["profit"], 2)) for p in s["positions"]] == [
        ("BTC", "short", 9.8),
        ("ETH", "short", -25.5),
    ]
    assert s["positions"][0]["stop"] is None
    assert s["valued"] == int((NOW - timedelta(hours=1)).timestamp())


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


def test_titles_tell_the_ten_sessions_apart() -> None:
    names = [
        "kraken", "kraken_trend_longflat", "kraken_playbook_15m", "kraken_breakout_1h",
        "kraken_trend_ls_fill", "kraken_trend_fast", "kraken_trend_slow", "kraken_donchian",
        "kraken_momentum", "kraken_hold",
    ]  # fmt: skip
    titles = [explain.title(load_config(CONFIGS / f"{n}.yaml")) for n in names]
    assert len(set(titles)) == len(names)
    assert titles[0] == "Trend"


def test_events_are_put_in_plain_words() -> None:
    loss = RiskEvent(D0, "daily_loss", "equity 9720.00 <= 9760.74", "halt")
    assert explain.event_text(loss) == (
        "Safety limit reached",
        "It lost more than allowed in one day, so it closed everything and paused until the next "
        "day.",
    )
    unknown = RiskEvent(D0, "brand_new_kind", "some detail", "none")
    assert explain.event_text(unknown) == ("Brand new kind", "some detail")


def test_a_stop_and_a_rejected_order_say_what_happened() -> None:
    assert explain.exit_reason(ExitReason.STOP) == "The price reached its safety stop."
    small = RiskDecision(False, 0.0, "too_small", "BTC/USD:USD: order notional 5.70 < 10.0")
    assert explain.rejection(small) == "The order would have been below the smallest size allowed."
    assert explain.market_words(Regime.COMPRESSION) == "unusually quiet"


class ChartClient:
    """ccxt-shaped client with an endless hourly history: like an exchange, it answers with the
    oldest ``limit`` candles opened at or after ``since``. The last one opened at ``NOW``."""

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


def market(client: ChartClient, ticks: list[float] | None = None) -> Market:
    clock = iter(ticks or [])
    return Market(
        lambda _: CcxtExchange("fake", client, sleep=lambda _: None, max_retries=0),
        now=lambda: NOW + timedelta(minutes=10),
        clock=lambda: next(clock, 0.0),
    )


def test_the_chart_includes_the_candle_still_forming() -> None:
    got = market(ChartClient()).candles("fake", BTC, "1h")
    assert [b.ts for b in got[-3:]] == [NOW + timedelta(hours=h) for h in (-1, 0, 1)]
    assert len(got) >= CHART_BARS


def test_candles_are_cached_for_a_few_seconds() -> None:
    client = ChartClient()
    m = market(client, ticks=[0.0, 1.0, 100.0])
    for _ in range(3):
        m.candles("fake", BTC, "1h")
    assert client.calls == 2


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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to run the page's script")
def test_live_trades_move_the_last_candle() -> None:
    script = """
    const { applyTrade, mergeLive } = await import(process.argv[1]);
    const last = { time: 3600, open: 10, high: 12, low: 9, close: 11 };
    console.log(JSON.stringify([
      applyTrade(last, 13, 3700, 3600),
      applyTrade(last, 8, 7199, 3600),
      applyTrade(last, 10.5, 7200, 3600),
      applyTrade(last, 99, 3599, 3600),
      mergeLive([last], { time: 3600, open: 10, high: 14, low: 9.5, close: 13 }),
      mergeLive([last], { time: 7200, open: 11, high: 11, low: 11, close: 11 }).length,
      mergeLive([last], { time: 0, open: 1, high: 1, low: 1, close: 1 }),
    ]));
    """
    live = (
        Path(__file__).resolve().parents[1] / "regimebot" / "dashboard" / "static" / "live.js"
    ).as_uri()
    out = subprocess.run(
        ["node", "--input-type=module", "-e", script, live], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [
        {"time": 3600, "open": 10, "high": 13, "low": 9, "close": 13},
        {"time": 3600, "open": 10, "high": 12, "low": 8, "close": 8},
        {"time": 7200, "open": 10.5, "high": 10.5, "low": 10.5, "close": 10.5},
        None,
        [{"time": 3600, "open": 10, "high": 14, "low": 9, "close": 13}],
        2,
        [{"time": 3600, "open": 10, "high": 12, "low": 9, "close": 11}],
    ]
