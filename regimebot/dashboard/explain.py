"""Plain words for what a bot is, what it did and why."""

import math
from collections.abc import Sequence

import pandas as pd

from regimebot.config import AppConfig, DailyTrendConfig
from regimebot.strategy.daily_trend import SIGNALS
from regimebot.types import ExitReason, Regime, RiskDecision, RiskEvent

FAST_DAYS, SLOW_DAYS = 50, 200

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
    ExitReason.TRAIL: "The price fell back to the stop that follows it.",
    ExitReason.TIME: "It had held the position for its maximum time.",
    ExitReason.REGIME: "The market changed to a kind it does not trade.",
    ExitReason.KILL: "A safety limit or the emergency stop closed everything.",
    ExitReason.END_OF_DATA: "The test ended.",
}

EVENTS = {
    "daily_loss": (
        "Safety limit reached",
        "It lost more than allowed in one day, so it closed everything and paused until the next "
        "day.",
    ),
    "weekly_loss": (
        "Safety limit reached",
        "It lost more than allowed in one week, so it closed everything and paused until the next "
        "week.",
    ),
    "max_drawdown": (
        "Safety limit reached",
        "It fell too far below its highest balance, so it closed everything and stopped for good.",
    ),
    "manual_kill": ("Emergency stop", "The emergency stop was used, so it closed everything."),
    "stale_data": ("Skipped a check", "No fresh prices arrived in time."),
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
}


def coin(symbol: str) -> str:
    return symbol.split("/")[0]


def title(cfg: AppConfig) -> str:
    """A short name that tells the configured sessions apart."""
    trend = cfg.strategies.daily_trend
    if not trend.enabled:
        name = "Mixed signals" if len(_setups(cfg)) > 1 else "Breakout"
        every = {"15m": "every 15 minutes", "1h": "every hour", "4h": "every 4 hours"}
        return f"{name}, {every.get(cfg.exchange.decision_timeframe, 'every day')}"
    if trend.signal != "sma":
        return {"donchian": "Price channel", "momentum": "Momentum", "hold": "Always hold"}[
            trend.signal
        ]
    if max(trend.lookbacks) <= FAST_DAYS:
        return "Fast trend"
    if max(trend.lookbacks) >= SLOW_DAYS:
        return "Slow trend"
    if trend.mode == "long_flat":
        return "Trend, buy only"
    return "Trend, split orders" if trend.fill_minutes > 1 else "Trend"


def about(cfg: AppConfig) -> str:
    """One or two sentences on how the bot decides."""
    trend = cfg.strategies.daily_trend
    if not trend.enabled:
        found = _any_of([SETUPS[name] for name in _setups(cfg)])
        return f"Looks for {found}. Every trade has a safety stop and a profit target."
    if trend.signal == "hold":
        return "Always holds every coin, and holds less of a coin when its price swings more."
    days = _days(trend.lookbacks)
    rule = {
        "sma": f"Compares today's price with its average over {days} days.",
        "donchian": f"Compares today's price with the middle of its range over {days} days.",
        "momentum": f"Compares today's price with the price {days} days ago.",
    }[trend.signal]
    falls = "bets on a fall" if trend.mode == "long_short" else "holds nothing"
    return f"{rule} Buys when it is higher, {falls} when it is lower. Decides once a day."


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
