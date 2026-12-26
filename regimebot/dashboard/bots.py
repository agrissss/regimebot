"""The paper sessions as the page shows them: figures, orders, reasons and chart marks."""

import json
import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import structlog
from sqlalchemy import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from regimebot.config import AppConfig, config_hash, load_config, timeframe_minutes
from regimebot.dashboard import explain
from regimebot.db import repo
from regimebot.db.session import make_engine, session_scope
from regimebot.engine.portfolio import Position
from regimebot.paper.state import PaperStatus, latest_status, silence_limit
from regimebot.types import Bar, ExitReason, Fill, OrderSide, RiskDecision, RiskEvent, Trade

log = structlog.get_logger(__name__)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
ACTIVITY_ITEMS = 40
FLAT_TOLERANCE = 1e-9

Json = dict[str, Any]


@dataclass(frozen=True)
class Bot:
    """One paper session: the name of its config file and a read-only database."""

    key: str
    engine: Engine


@dataclass(frozen=True)
class Order:
    """Fills of one decision: a large order fills in slices over the following minutes."""

    symbol: str
    side: OrderSide
    ts: datetime
    qty: float
    price: float
    before: float
    stamps: tuple[datetime, ...]

    @property
    def after(self) -> float:
        after = self.before + (self.qty if self.side == OrderSide.BUY else -self.qty)
        return 0.0 if abs(after) <= FLAT_TOLERANCE * self.qty else after


def find_bots(config_dir: Path) -> dict[str, Bot]:
    """The config files whose database holds a paper run, one per database."""
    by_database: dict[str, list[tuple[str, AppConfig]]] = {}
    for path in sorted(config_dir.glob("*.yaml")):
        cfg = load_config(path)
        by_database.setdefault(cfg.database_url, []).append((path.stem, cfg))
    bots = {}
    for url, configs in by_database.items():
        if _missing_file(url):
            continue
        engine = make_engine(url, read_only=True)
        try:
            with session_scope(engine) as session:
                status = latest_status(session)
                run_hash = status and repo.load_run(session, status.run_id).config_hash
        except DatabaseError as exc:
            log.warning("dashboard_bot_unreadable", bot=configs[0][0], error=str(exc))
            continue
        if run_hash is None:
            continue
        key = next((name for name, cfg in configs if config_hash(cfg) == run_hash), configs[0][0])
        bots[key] = Bot(key, engine)
    return bots


def summary(bot: Bot, now: datetime) -> Json:
    """One row of the list: what the bot is, its balance and whether it is alive."""
    with session_scope(bot.engine) as session:
        cfg, status = _load(session)
    return _summary(bot, cfg, status, now)


def detail(bot: Bot, daily: Mapping[str, pd.DataFrame], now: datetime) -> Json:
    """Everything about one bot except its candles. ``daily`` holds each symbol's closed daily
    candles; without them the trend reasons are generic."""
    with session_scope(bot.engine) as session:
        cfg, status = _load(session)
        fills = repo.load_fills(session, status.run_id)
        trades = repo.load_trades(session, status.run_id)
        events = repo.load_risk_events(session, status.run_id)
        decisions = repo.load_risk_decisions(session, status.run_id)
        signals = repo.load_signal_stamps(session, status.run_id)
        snapshots = repo.load_equity_snapshots(session, status.run_id)
    checks = _checks(cfg, daily)
    row = _summary(bot, cfg, status, now)
    placed = orders(fills, cfg)
    items = _order_items(cfg, placed, trades, status.positions, checks)
    items += _event_items(cfg, events)
    items += _skipped_items(cfg, decisions, signals, placed)
    items.sort(key=lambda item: item["time"], reverse=True)
    curve = {_seconds(ts): equity for ts, equity, *_ in snapshots}
    if status.last_poll is not None:
        curve[_seconds(status.last_poll)] = row["equity"]
    return row | {
        "costs": _costs(fills, trades, status.positions, row["result"]),
        "curve": sorted(curve.items()),
        "activity": items[:ACTIVITY_ITEMS],
        "outlook": _outlook(cfg, status, checks),
    }


def chart(bot: Bot, bars: Sequence[Bar], symbol: str, timeframe: str) -> Json:
    """Candles by open time, the bot's orders on the candle they fell in, and price lines."""
    with session_scope(bot.engine) as session:
        cfg, status = _load(session)
        fills = repo.load_fills(session, status.run_id)
    width = timedelta(minutes=timeframe_minutes(timeframe))
    times = [_seconds(b.ts - width) for b in bars]
    markers = []
    for order in orders(fills, cfg):
        at = bisect_right(times, _seconds(order.ts)) - 1
        if order.symbol == symbol and at >= 0:
            markers.append({"time": times[at], "side": str(order.side), "text": _verb(order)})
    lines = [
        {"title": title, "price": price}
        for p in status.positions
        if p.symbol == symbol
        for title, price in (("Entry", p.entry_price), ("Stop", p.stop), ("Target", p.target))
        if not math.isnan(price)
    ]
    return {
        "candles": [
            {"time": t, "open": b.open, "high": b.high, "low": b.low, "close": b.close}
            for t, b in zip(times, bars, strict=True)
        ],
        "seconds": int(width.total_seconds()),
        "markers": markers,
        "lines": lines,
        "live_product": _kraken_product(symbol) if cfg.exchange.id == "krakenfutures" else None,
    }


def run_config(bot: Bot) -> AppConfig:
    """The config the bot's session runs with, as stored with the run."""
    with session_scope(bot.engine) as session:
        return _load(session)[0]


def daily_frame(bars: Sequence[Bar], now: datetime) -> pd.DataFrame:
    """Closes of the daily bars closed by ``now``, indexed by close time."""
    closed = [b for b in bars if b.ts <= now]
    return pd.DataFrame(
        {"close": [b.close for b in closed]}, index=pd.DatetimeIndex([b.ts for b in closed])
    )


def orders(fills: Sequence[Fill], cfg: AppConfig) -> list[Order]:
    """``fills`` in time order, the slices of one decision joined into one order."""
    window = timedelta(minutes=cfg.strategies.daily_trend.fill_minutes)
    out: list[Order] = []
    last: dict[str, int] = {}
    for f in sorted(fills, key=lambda f: f.ts):
        at = last.get(f.symbol)
        previous = None if at is None else out[at]
        if at is not None and previous and previous.side == f.side and f.ts < previous.ts + window:
            qty = previous.qty + f.qty
            price = (previous.price * previous.qty + f.price * f.qty) / qty
            out[at] = replace(previous, qty=qty, price=price, stamps=(*previous.stamps, f.ts))
            continue
        before = previous.after if previous else 0.0
        last[f.symbol] = len(out)
        out.append(Order(f.symbol, f.side, f.ts, f.qty, f.price, before, (f.ts,)))
    return out


def _missing_file(url: str) -> bool:
    parsed = make_url(url)
    return parsed.get_backend_name() == "sqlite" and not Path(str(parsed.database)).is_file()


def _load(session: Session) -> tuple[AppConfig, PaperStatus]:
    status = latest_status(session)
    if status is None:
        raise LookupError("the database no longer holds a paper run")
    stored = json.loads(repo.load_run(session, status.run_id).config_json)
    return AppConfig.model_validate(stored | {"database_url": "sqlite://"}), status


def _summary(bot: Bot, cfg: AppConfig, status: PaperStatus, now: datetime) -> Json:
    state = _state(cfg, status, now)
    start = cfg.backtest.initial_equity
    cash = start if status.cash is None else status.cash
    equity = cash + sum(p.unrealised_pnl(_mark(status, p)) for p in status.positions)
    width = timedelta(minutes=timeframe_minutes(cfg.exchange.decision_timeframe))
    return {
        "key": bot.key,
        "title": explain.title(cfg),
        "about": explain.about(cfg),
        "symbols": list(cfg.exchange.symbols),
        "started": _seconds(status.started_at),
        "state": state,
        "halt": status.halted_reason and explain.halt(status.halted_reason),
        "last_poll": status.last_poll and _seconds(status.last_poll),
        "valued": explain.valued(cfg, state == "running"),
        "next_check": _seconds(EPOCH + ((now - EPOCH) // width + 1) * width),
        "start": start,
        "equity": equity,
        "result": equity - start,
        "positions": [
            {
                "symbol": p.symbol,
                "coin": explain.coin(p.symbol),
                "side": str(p.side),
                "qty": p.qty,
                "entry": p.entry_price,
                "price": _mark(status, p),
                "value": p.qty * _mark(status, p),
                "profit": p.unrealised_pnl(_mark(status, p)),
                "stop": _number(p.stop),
                "target": _number(p.target),
            }
            for p in sorted(status.positions, key=lambda p: cfg.exchange.symbols.index(p.symbol))
        ],
    }


def _state(cfg: AppConfig, status: PaperStatus, now: datetime) -> str:
    if not status.is_open:
        return "ended"
    if status.stopped_at is not None:
        return "stopped"
    limit = timedelta(seconds=silence_limit(cfg))
    alive = status.last_poll is not None and now - status.last_poll <= limit
    return "running" if alive else "not_responding"


def _costs(
    fills: Sequence[Fill], trades: Sequence[Trade], positions: Sequence[Position], result: float
) -> Json:
    fees = sum(f.fee for f in fills)
    slippage = sum(
        f.qty * (f.price - f.ref_price) * (1 if f.side == OrderSide.BUY else -1) for f in fills
    )
    funding = sum(t.funding for t in trades) + sum(p.funding for p in positions)
    return {
        "before_costs": result + fees + slippage + funding,
        "fees": fees,
        "slippage": slippage,
        "funding": funding,
        "result": result,
    }


def _checks(cfg: AppConfig, daily: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    trend = cfg.strategies.daily_trend
    if not trend.enabled or trend.signal == "hold":
        return {}
    return {s: explain.trend_checks(d["close"], trend) for s, d in daily.items() if len(d)}


def _order_items(
    cfg: AppConfig,
    placed: Sequence[Order],
    trades: Sequence[Trade],
    positions: Sequence[Position],
    checks: Mapping[str, pd.DataFrame],
) -> list[Json]:
    closed = {(t.symbol, t.exit_ts): t for t in trades}
    entries: list[Trade | Position] = [*trades, *positions]
    opened = {(x.symbol, x.entry_ts): x for x in entries}
    items = []
    for order in placed:
        exits = [closed[key] for ts in order.stamps if (key := (order.symbol, ts)) in closed]
        entry = next(
            (opened[k] for ts in order.stamps if (k := (order.symbol, ts)) in opened), None
        )
        name = explain.coin(order.symbol)
        item = _item(
            order.ts,
            _order_title(order, name),
            _order_reason(cfg, order, exits, entry, checks.get(order.symbol)),
            f"{order.qty:.4g} {name} at {_price(order.price)}",
        )
        items.append(item | {"profit": sum(t.net_pnl for t in exits) if exits else None})
    return items


def _event_items(cfg: AppConfig, events: Sequence[RiskEvent]) -> list[Json]:
    coins: dict[tuple[datetime, str], list[str]] = {}
    for e in events:
        symbol = _symbol_in(e.detail, cfg)
        coins.setdefault((e.ts, e.kind), []).extend([explain.coin(symbol)] if symbol else [])
    items = []
    for (ts, kind), event in {(e.ts, e.kind): e for e in events}.items():
        title, why = explain.event_text(event)
        named = ", ".join(coins[ts, kind])
        items.append(_item(ts, f"{title}: {named}" if named else title, why))
    return items


def _skipped_items(
    cfg: AppConfig,
    decisions: Sequence[tuple[int | None, datetime, RiskDecision]],
    signals: Mapping[int, tuple[str, datetime]],
    placed: Sequence[Order],
) -> list[Json]:
    skipped: dict[tuple[datetime, str, str | None], RiskDecision] = {}
    for signal, ts, d in decisions:
        if not d.approved:
            symbol = _symbol_in(d.detail, cfg) if signal is None else signals[signal][0]
            skipped[ts, d.rule, symbol] = d
    items = []
    for (ts, rule, symbol), d in skipped.items():
        name = explain.coin(symbol) if symbol else ""
        if _partly_filled(cfg, placed, symbol, rule, ts):
            items.append(_item(ts, f"Did not finish an order: {name}", explain.UNFINISHED[rule]))
        else:
            title = f"Skipped an order: {name}" if name else "Skipped an order"
            items.append(_item(ts, title, explain.rejection(d)))
    return items


def _partly_filled(
    cfg: AppConfig, placed: Sequence[Order], symbol: str | None, rule: str, ts: datetime
) -> bool:
    """Whether the daily order that ended at ``ts`` has fills. A symbol has one order per
    decision; ``expired`` is written at the decision after the order's own."""
    if not cfg.strategies.daily_trend.enabled or rule not in explain.UNFINISHED:
        return False
    decided = (ts - EPOCH) // DAY - (1 if rule == "expired" else 0)
    return any(
        o.symbol == symbol and o.ts <= ts and (o.ts - EPOCH) // DAY == decided for o in placed
    )


def _symbol_in(detail: str, cfg: AppConfig) -> str | None:
    return next((s for s in cfg.exchange.symbols if detail.startswith(f"{s}: ")), None)


def _order_title(order: Order, name: str) -> str:
    before, after = order.before, order.after
    if before == 0:
        return f"Bought {name}" if after > 0 else f"Bet against {name}"
    if after == 0:
        return f"Closed {name}"
    if (before > 0) != (after > 0):
        return f"Switched {name} from {'up to down' if before > 0 else 'down to up'}"
    return f"{'Added to' if abs(after) > abs(before) else 'Trimmed'} {name}"


def _order_reason(
    cfg: AppConfig,
    order: Order,
    exits: Sequence[Trade],
    entry: Trade | Position | None,
    checks: pd.DataFrame | None,
) -> str:
    if exits and exits[-1].exit_reason != ExitReason.SIGNAL:
        return explain.exit_reason(exits[-1].exit_reason)
    trend = cfg.strategies.daily_trend
    if not trend.enabled:
        if entry is None or entry.regime is None:
            return "Its trading rule gave a signal."
        found = explain.SETUPS[entry.strategy]
        return f"It saw {found} while the market was {explain.market_words(entry.regime)}."
    if trend.signal == "hold":
        return "Its daily size check: it holds less when the price swings more."
    day = pd.Timestamp(EPOCH + ((order.ts - EPOCH) // DAY) * DAY)
    if checks is None or day not in checks.index:
        return "Its daily trend check."
    today, yesterday = _row(checks, day), _row(checks, day - DAY)
    if order.before * order.after > 0 and today == yesterday:
        return "The trend is unchanged. It adjusted the size."
    return explain.checks_text(today)


def _row(checks: pd.DataFrame, day: pd.Timestamp) -> list[float]:
    return [float(x) for x in checks[checks.index == day].to_numpy().ravel()]


def _outlook(
    cfg: AppConfig, status: PaperStatus, checks: Mapping[str, pd.DataFrame]
) -> list[dict[str, str]]:
    out = []
    for symbol in cfg.exchange.symbols:
        if symbol in checks:
            words = explain.checks_text(_row(checks[symbol], checks[symbol].index[-1]))
        elif cfg.strategies.daily_trend.signal == "hold" and cfg.strategies.daily_trend.enabled:
            words = "It wants to hold this whatever the price does."
        elif cfg.strategies.daily_trend.enabled:
            words = "Prices for the trend check are not available right now."
        elif symbol in status.last_regimes:
            regime = next(r for r in explain.MARKET if r == status.last_regimes[symbol][1])
            idle = not cfg.playbook[regime].allow_entries
            words = f"The market is {explain.market_words(regime)}." + (
                " It does not trade in this." if idle else ""
            )
        else:
            words = "Nothing recorded yet."
        out.append({"coin": explain.coin(symbol), "text": words})
    return out


def _item(ts: datetime, title: str, why: str, detail: str = "") -> Json:
    return {"time": _seconds(ts), "title": title, "why": why, "detail": detail, "profit": None}


def _verb(order: Order) -> str:
    return "Buy" if order.side == OrderSide.BUY else "Sell"


def _mark(status: PaperStatus, position: Position) -> float:
    return status.marks.get(position.symbol, position.entry_price)


def _kraken_product(symbol: str) -> str:
    base, quote = symbol.split(":")[0].split("/")
    return f"PF_{'XBT' if base == 'BTC' else base}{quote}"


def _price(value: float) -> str:
    return f"${value:,.0f}" if value >= 1000 else f"${value:,.2f}"


def _number(value: float) -> float | None:
    return None if math.isnan(value) else value


def _seconds(ts: datetime) -> int:
    return int(ts.timestamp())
