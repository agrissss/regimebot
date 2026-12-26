"""Candles for the page, cached for a few seconds and shared by every bot."""

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from regimebot.config import timeframe_minutes
from regimebot.data.exchange import CcxtExchange
from regimebot.types import Bar

CHART_BARS = 500
PARTIAL_BARS = 2
CACHE_SECONDS = 15.0
TIMEOUT_MS = 5_000


class Market:
    """Recent candles per exchange, symbol and timeframe, the still-forming one included."""

    def __init__(
        self,
        make_exchange: Callable[[str], CcxtExchange] = lambda exchange_id: CcxtExchange(
            exchange_id, max_retries=1, timeout_ms=TIMEOUT_MS
        ),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make_exchange = make_exchange
        self._now = now
        self._clock = clock
        self._exchanges: dict[str, CcxtExchange] = {}
        self._cache: dict[tuple[str, str, str], tuple[float, list[Bar]]] = {}
        self._lock = threading.Lock()

    def candles(self, exchange_id: str, symbol: str, timeframe: str) -> list[Bar]:
        key = (exchange_id, symbol, timeframe)
        with self._lock:
            asked = self._clock()
            cached = self._cache.get(key)
            if cached is not None and asked - cached[0] < CACHE_SECONDS:
                return cached[1]
            if exchange_id not in self._exchanges:
                self._exchanges[exchange_id] = self._make_exchange(exchange_id)
            since = self._now() - CHART_BARS * timedelta(minutes=timeframe_minutes(timeframe))
            bars = self._exchanges[exchange_id].fetch_chart_candles(
                symbol, timeframe, since, CHART_BARS + PARTIAL_BARS
            )
            self._cache[key] = (asked, bars)
            return bars
