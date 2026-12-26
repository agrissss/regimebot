"""The page and its JSON, served to this computer only."""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import ccxt
import pandas as pd
import structlog
from sqlalchemy.exc import OperationalError

from regimebot.dashboard.bots import Bot, chart, daily_frame, detail, run_config, summary
from regimebot.dashboard.market import Market

log = structlog.get_logger(__name__)

LOOPBACK = "127.0.0.1"
TIMEFRAMES = ("1m", "15m", "1h", "4h", "1d")
STATIC_DIR = Path(__file__).parent / "static"
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "feed.js": "text/javascript; charset=utf-8",
    "figures.js": "text/javascript; charset=utf-8",
    "live.js": "text/javascript; charset=utf-8",
    "money.js": "text/javascript; charset=utf-8",
    "lightweight-charts.js": "text/javascript; charset=utf-8",
    "lightweight-charts.LICENSE": "text/plain; charset=utf-8",
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self' wss://uws.kraken.com; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class Refused(Exception):
    """A request answered with an error status and a sentence for the reader."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


class Pages:
    """Answers GET paths with a content type and a body."""

    def __init__(
        self, bots: Mapping[str, Bot], market: Market, now: Callable[[], datetime]
    ) -> None:
        self._bots = bots
        self._market = market
        self._now = now

    def get(self, target: str) -> tuple[str, bytes]:
        url = urlsplit(target)
        name = url.path.removeprefix("/") or "index.html"
        if name in STATIC:
            return STATIC[name], (STATIC_DIR / name).read_bytes()
        body = json.dumps(self._api(url.path.split("/")[1:], url.query), allow_nan=False)
        return "application/json", body.encode()

    def _api(self, parts: list[str], query: str) -> dict[str, Any]:
        match parts:
            case ["api", "bots"]:
                return {"bots": [summary(bot, self._now()) for bot in self._bots.values()]}
            case ["api", "bots", key]:
                bot = self._bot(key)
                return detail(bot, self._daily(bot), self._now())
            case ["api", "bots", key, "candles"]:
                return self._candles(self._bot(key), query)
        raise Refused(HTTPStatus.NOT_FOUND, "There is nothing at this address.")

    def _bot(self, key: str) -> Bot:
        bot = self._bots.get(unquote(key))
        if bot is None:
            raise Refused(HTTPStatus.NOT_FOUND, "There is no bot with this name.")
        return bot

    def _candles(self, bot: Bot, query: str) -> dict[str, Any]:
        asked = parse_qs(query)
        symbol, timeframe = asked.get("symbol", [""])[0], asked.get("timeframe", [""])[0]
        cfg = run_config(bot)
        if symbol not in cfg.exchange.symbols or timeframe not in TIMEFRAMES:
            raise Refused(HTTPStatus.BAD_REQUEST, "This coin or candle size is not available.")
        try:
            bars = self._market.candles(cfg.exchange.id, symbol, timeframe)
        except ccxt.BaseError as exc:
            log.warning("dashboard_candles_failed", symbol=symbol, error=str(exc))
            raise Refused(
                HTTPStatus.BAD_GATEWAY, "The exchange did not answer, so there are no candles now."
            ) from None
        return chart(bot, bars, symbol, timeframe)

    def _daily(self, bot: Bot) -> dict[str, pd.DataFrame]:
        cfg = run_config(bot)
        if not cfg.strategies.daily_trend.enabled:
            return {}
        out = {}
        for symbol in cfg.exchange.symbols:
            try:
                bars = self._market.candles(cfg.exchange.id, symbol, "1d")
            except ccxt.BaseError as exc:
                log.warning("dashboard_daily_failed", symbol=symbol, error=str(exc))
                break
            out[symbol] = daily_frame(bars, self._now())
        return out


def make_server(
    port: int,
    bots: Mapping[str, Bot],
    market: Market,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ThreadingHTTPServer:
    """A server on 127.0.0.1 (``port`` 0 picks a free one); the caller runs and closes it."""
    pages = Pages(bots, market, now)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            try:
                self._refuse_other_hosts()
                content_type, body = pages.get(self.path)
                self._reply(HTTPStatus.OK, content_type, body)
            except Refused as exc:
                self._error(exc.status, str(exc))
            except OperationalError:
                log.exception("dashboard_database_failed", path=self.path)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "The bot's records cannot be read now.")
            except ConnectionError:
                self.close_connection = True
            except Exception:
                log.exception("dashboard_request_failed", path=self.path)
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong here.")

        def _refuse_other_hosts(self) -> None:
            own = server.server_port
            if self.headers.get("Host") not in {f"localhost:{own}", f"{LOOPBACK}:{own}"}:
                raise Refused(HTTPStatus.FORBIDDEN, "Open this page as localhost.")

        def _error(self, status: HTTPStatus, message: str) -> None:
            self._reply(status, "application/json", json.dumps({"error": message}).encode())

        def _reply(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
            self.send_response(status)
            for name, value in HEADERS.items():
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((LOOPBACK, port), Handler)
    server.daemon_threads = True
    return server
