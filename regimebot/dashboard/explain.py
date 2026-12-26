"""Plain words for what a bot is, what it did and why."""

import math
from collections.abc import Sequence

import pandas as pd

from regimebot.config import AppConfig, DailyTrendConfig
from regimebot.strategy.daily_trend import SIGNALS
from regimebot.types import ExitReason, Regime, RiskDecision, RiskEvent

FAST_DAYS, SLOW_DAYS = 50, 200
USUAL_TARGET_VOL = 0.08
SMALL_WALLET = 1_000

EVERY = {
    "1m": "every minute",
    "5m": "every 5 minutes",
    "15m": "every 15 minutes",
    "1h": "every hour",
    "4h": "every 4 hours",
    "1d": "every day",
}

MARKET = {
    Regime.TREND_UP: "rising steadily",
    Regime.TREND_DOWN: "falling steadily",
    Regime.RANGE: "moving sideways",
    Regime.COMPRESSION: "unusually quiet",
    Regime.EXPANSION: "moving fast",
    Regime.LIQUIDITY_STRESS: "hard to trade: few buyers and sellers",
    Regime.EVENT_RISK: "close to a major event",
    Regime.NO_TRADE: "unclear",
}

SETUPS = {
    "breakout": "a breakout",
    "trend": "a pullback in a trend",
    "mean_reversion": "an overshoot to bounce back",
}

EXITS = {
    ExitReason.STOP: "The price reached its safety stop.",
    ExitReason.TARGET: "The price reached its profit target.",
    ExitReason.TRAIL: "The price turned back and reached the stop that follows it.",
    ExitReason.TIME: "It had held the position for its maximum time.",
    ExitReason.REGIME: "The market changed to a kind it does not trade.",
    ExitReason.KILL: "A safety limit or the emergency stop closed everything.",
    ExitReason.END_OF_DATA: "The test ended.",
}

EVENTS = {
    "daily_loss": (
        "Safety limit reached",
        "It lost more than allowed in one day. It closes everything and waits until the next day.",
    ),
    "weekly_loss": (
        "Safety limit reached",
        "It lost more than allowed in one week. It closes everything and waits until the next "
        "week.",
    ),
    "max_drawdown": (
        "Safety limit reached",
        "It fell too far below its highest balance. It closes everything and does not trade again.",
    ),
    "manual_kill": ("Emergency stop", "The emergency stop was used. It closes everything."),
    "stale_data": ("Skipped a check", "No fresh prices arrived in time."),
    "warmup_incomplete": ("Skipped a check", "It did not have enough price history yet."),
}

HALTS = {
    "daily_loss": "Paused by its safety limit",
    "weekly_loss": "Paused by its safety limit",
    "max_drawdown": "Stopped by its safety limit",
    "manual_kill": "Emergency stop",
}

REJECTIONS = {
    "too_small": "The order would have been below the smallest size allowed.",
    "kill_switch": "A safety limit or the emergency stop is active.",
    "day_stopped": "Too many losing trades in a row that day.",
    "position_exists": "It already held that coin.",
    "no_liquidity": "Too little was being traded to fill the order.",
    "gapped_through_stop": "The price had already jumped past the safety stop.",
    "expired": "The signal was too old by the time it could trade.",
    "cap_asset": "It already held as much of that coin as allowed.",
    "cap_group": "It already held as much as allowed in total.",
    "cap_gross": "It already held as much as allowed in total.",
    "cancelled": "The bot stopped or closed everything before the order could trade.",
    "no_equity": "It had no money left to trade with.",
    "invalid_stop": "It could not work out a usable safety stop.",
    "regime_blocks_entries": "It does not open positions in this kind of market.",
    "strategy_not_allowed": "It does not use this kind of trade in this market.",
}

UNFINISHED = {
    "no_liquidity": "Too little was being traded to fill all of it in time.",
    "expired": "It had not filled completely before the next check.",
    "kill_switch": "A safety limit or the emergency stop ended it early.",
    "cancelled": "The bot stopped or closed everything before it had filled completely.",
}


def coin(symbol: str) -> str:
    return symbol.split("/")[0]


def title(cfg: AppConfig) -> str:
    """A short name that tells the configured sessions apart."""
    small = cfg.backtest.initial_equity < SMALL_WALLET
    return f"{_rule_name(cfg)}, small wallet" if small else _rule_name(cfg)


def _rule_name(cfg: AppConfig) -> str:
    trend = cfg.strategies.daily_trend
    if not trend.enabled:
        name = "Mixed signals" if len(_setups(cfg)) > 1 else "Breakout"
        return f"{name}, {EVERY[cfg.exchange.decision_timeframe]}"
    if trend.signal != "sma":
        return {"donchian": "Price channel", "momentum": "Momentum", "hold": "Always hold"}[
            trend.signal
        ]
    if max(trend.lookbacks) <= FAST_DAYS:
        return "Fast trend"
    if max(trend.lookbacks) >= SLOW_DAYS:
        return "Slow trend"
    if trend.mode == "long_flat":
        larger = trend.target_vol > USUAL_TARGET_VOL
        return "Trend, buy only, larger trades" if larger else "Trend, buy only"
    return "Trend, split orders" if trend.fill_minutes > 1 else "Trend"


def about(cfg: AppConfig) -> str:
    """One or two sentences on how the bot decides."""
    trend = cfg.strategies.daily_trend
    if not trend.enabled:
        found = _any_of([SETUPS[name] for name in _setups(cfg)])
        return f"Looks for {found}. Every trade has a safety stop and a profit target."
    too_small = (
        " Leaves out a coin when its share is below the exchange's smallest order."
        if cfg.exchange.qty_steps
        else ""
    )
    if trend.signal == "hold":
        return (
            "Always holds every coin, and holds less of a coin when its price swings more."
            + too_small
        )
    days = _days(trend.lookbacks)
    rule = {
        "sma": f"Checks whether the price is above its average over {days} days.",
        "donchian": f"Checks whether the price is above the middle of its range over {days} days.",
        "momentum": f"Checks whether the price is above the price {days} days ago.",
    }[trend.signal]
    falls = "bets on a fall" if trend.mode == "long_short" else "holds nothing"
    return (
        f"{rule} Buys when most checks point up, {falls} when most point down. Decides once a day."
        f"{too_small}"
    )


def valued(cfg: AppConfig, running: bool) -> str:
    """When the session's balance moves: see ``Engine._check_hour`` and ``Engine.on_decision``."""
    if not running:
        return "The last balance it saved"
    hourly = cfg.strategies.daily_trend.enabled
    every = "every hour" if hourly else EVERY[cfg.exchange.decision_timeframe]
    return f"Balance updated {every} and after each trade"


def halt(reason: str) -> dict[str, str]:
    return {"label": HALTS[reason], "text": EVENTS[reason][1]}


def market_words(regime: Regime) -> str:
    return MARKET[regime]


def exit_reason(reason: ExitReason) -> str:
    return EXITS.get(reason, "Its rule changed direction.")


def event_text(event: RiskEvent) -> tuple[str, str]:
    known = EVENTS.get(event.kind)
    return known or (event.kind.replace("_", " ").capitalize(), event.detail)


def rejection(decision: RiskDecision) -> str:
    return REJECTIONS.get(decision.rule, decision.detail)


def trend_checks(closes: pd.Series, cfg: DailyTrendConfig) -> pd.DataFrame:
    """Per day and lookback, 1 when the check points up and -1 when it points down."""
    rule = SIGNALS[cfg.signal]
    return pd.DataFrame({n: rule(closes, n) for n in cfg.lookbacks})


def checks_text(row: Sequence[float]) -> str:
    """``3 of 3 trend checks point down`` for one day of ``trend_checks``."""
    if any(math.isnan(x) for x in row):
        return "Not enough price history yet."
    up, down = sum(x > 0 for x in row), sum(x < 0 for x in row)
    most, way = (up, "up") if up >= down else (down, "down")
    return f"{most} of {len(row)} trend checks point {way}."


def _setups(cfg: AppConfig) -> list[str]:
    return [name for name in SETUPS if getattr(cfg.strategies, name).enabled]


def _any_of(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


def _days(lookbacks: Sequence[int]) -> str:
    *rest, last = [str(n) for n in lookbacks]
    return f"{', '.join(rest)} and {last}" if rest else last
