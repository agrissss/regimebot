"""Exchange protocol and the ccxt adapter.

ccxt reports a candle by its **open** time; this module converts to the project convention
(``Bar.ts`` = close time) and never returns the still-forming bar.
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import ccxt
import structlog

from regimebot.config import timeframe_minutes
from regimebot.types import Bar, Quote

log = structlog.get_logger(__name__)

MAX_RETRIES = 5  # default retries after the first attempt, so up to 6 calls in total
TIMEOUT_MS = 10_000  # default per-request timeout (ccxt's own default)
BACKOFF_SECONDS = 1.0  # first wait; doubles each retry
# A bar counts as closed only CLOSE_GRACE after its close time: covers local clock skew and
# the exchange building a response just before the boundary (partial bar).
CLOSE_GRACE = timedelta(seconds=2)


class Exchange(Protocol):
    """Public market data. All datetimes are UTC-aware."""

    def fetch_candles(self, symbol: str, timeframe: str, since: datetime, limit: int) -> list[Bar]:
        """Closed bars with ``ts >= since`` (``ts`` = close time), ascending, at most ``limit``."""
        ...

    def fetch_funding(
        self, symbol: str, since: datetime, limit: int
    ) -> list[tuple[datetime, float]]:
        """Funding events ``(ts, rate)`` with ``ts >= since``, ascending, at most ``limit``."""
        ...

    def fetch_quote(self, symbol: str) -> Quote:
        """Current best bid/ask."""
        ...


def _to_ms(ts: datetime) -> int:
    return round(ts.timestamp() * 1000)


def _from_ms(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


class CcxtExchange:
    """``Exchange`` over the synchronous ccxt client; public endpoints only, no API keys.

    Each call is retried up to ``max_retries`` times on ``ccxt.NetworkError`` (1, 2, 4, ... s
    apart); ``timeout_ms`` is ccxt's per-request timeout. The defaults (5 retries, 10 s: about
    91 s worst case) suit a history download; a paper session uses far fewer. ``client``,
    ``sleep`` and ``now`` are injectable for tests.
    """

    def __init__(
        self,
        exchange_id: str,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_retries: int = MAX_RETRIES,
        timeout_ms: int = TIMEOUT_MS,
    ) -> None:
        self._client = client or getattr(ccxt, exchange_id)({"enableRateLimit": True})
        self._client.timeout = timeout_ms  # ccxt reads it on every request
        self._sleep = sleep
        self._now = now
        self._max_retries = max_retries

    def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Call ``fn``, retrying ``ccxt.NetworkError`` with exponential backoff."""
        for attempt in range(self._max_retries + 1):
            try:
                return fn(*args)
            except ccxt.NetworkError as exc:
                if attempt == self._max_retries:
                    raise
                wait = BACKOFF_SECONDS * 2**attempt
                log.warning("exchange_retry", attempt=attempt + 1, wait_s=wait, error=str(exc))
                self._sleep(wait)
        raise AssertionError("unreachable")

    def fetch_candles(self, symbol: str, timeframe: str, since: datetime, limit: int) -> list[Bar]:
        cutoff = self._now() - CLOSE_GRACE  # read BEFORE the request: it may take a while
        bars = self.fetch_chart_candles(symbol, timeframe, since, limit)
        return [b for b in bars if b.ts <= cutoff]  # drop the forming bar (not closed yet)

    def fetch_chart_candles(
        self, symbol: str, timeframe: str, since: datetime, limit: int
    ) -> list[Bar]:
        """Bars with ``ts >= since``, the still-forming one included (its ``ts`` is in the
        future). For display only: a decision must use ``fetch_candles``."""
        width = timedelta(minutes=timeframe_minutes(timeframe))
        # ccxt's `since` is an open time; our `since` is a close time.
        rows = self._call(self._client.fetch_ohlcv, symbol, timeframe, _to_ms(since - width), limit)
        bars = [Bar(symbol, _from_ms(r[0]) + width, *(float(x) for x in r[1:6])) for r in rows]
        return [b for b in bars if b.ts >= since]

    def fetch_funding(
        self, symbol: str, since: datetime, limit: int
    ) -> list[tuple[datetime, float]]:
        rows = self._call(self._client.fetch_funding_rate_history, symbol, _to_ms(since), limit)
        return [
            (_from_ms(r["timestamp"]), float(r["fundingRate"]))
            for r in rows
            if r.get("fundingRate") is not None and _from_ms(r["timestamp"]) >= since
        ]

    def fetch_quote(self, symbol: str) -> Quote:
        # Not fetch_ticker (bid/ask are None on Binance USD-M) nor fetch_bids_asks (downloads
        # the whole book-ticker list): a 5-level order book is the cheap per-symbol call.
        book = self._call(self._client.fetch_order_book, symbol, 5)
        ms = book.get("timestamp")
        ts = _from_ms(ms) if ms is not None else self._now()
        return Quote(symbol, ts, float(book["bids"][0][0]), float(book["asks"][0][0]))
