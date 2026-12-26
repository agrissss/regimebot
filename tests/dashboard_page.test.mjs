import assert from "node:assert/strict";
import { test } from "node:test";

import { createFeed } from "../regimebot/dashboard/static/feed.js";
import { applyTrade, createCandles, mergeLive } from "../regimebot/dashboard/static/live.js";

const bar = (time, close, high = close, low = close) => ({ time, open: 10, high, low, close });
const answer = (candles, live_product = "PF_XBTUSD") => ({ candles, seconds: 3600, live_product });
const traded = (trade_id, price, seconds, symbol = "PF_XBTUSD") => ({
  symbol,
  trade_id,
  price,
  timestamp: new Date(seconds * 1000).toISOString(),
});

test("a trade moves the last candle or opens the next one", () => {
  const last = { time: 3600, open: 10, high: 12, low: 9, close: 11 };
  assert.deepEqual(applyTrade(last, 13, 3700, 3600), { ...last, high: 13, close: 13 });
  assert.deepEqual(applyTrade(last, 8, 7199, 3600), { ...last, low: 8, close: 8 });
  assert.deepEqual(applyTrade(last, 10.5, 7200, 3600), {
    time: 7200, open: 10.5, high: 10.5, low: 10.5, close: 10.5,
  });
  assert.equal(applyTrade(last, 99, 3599, 3600), null);
});

test("a live candle joins the fetched ones", () => {
  const last = { time: 3600, open: 10, high: 12, low: 9, close: 11 };
  const live = { time: 3600, open: 10, high: 14, low: 9.5, close: 13 };
  assert.deepEqual(mergeLive([last], live), [{ ...last, high: 14, close: 13 }]);
  assert.equal(mergeLive([last], bar(7200, 11)).length, 2);
  assert.deepEqual(mergeLive([last], bar(0, 1)), [last]);
});

test("fetched prices win once live trades have stopped", () => {
  const candles = createCandles();
  candles.select("btc");
  candles.load("btc", answer([bar(3600, 100)]), 0);
  candles.trade(traded(1, 101, 3700), 1_000);
  candles.load("btc", answer([bar(3600, 100)]), 2_000);
  assert.equal(candles.bars.at(-1).close, 101);
  candles.load("btc", answer([bar(3600, 120)]), 60_000);
  assert.equal(candles.bars.at(-1).close, 120);
});

test("a new selection never shows the old coin", () => {
  const candles = createCandles();
  candles.select("btc");
  candles.load("btc", answer([bar(3600, 100)]), 0);
  assert.equal(candles.select("btc"), false);
  assert.equal(candles.select("eth"), true);
  assert.deepEqual([candles.bars, candles.product], [[], null]);
  assert.equal(candles.trade(traded(1, 101, 3700), 0), null);
  assert.equal(candles.load("btc", answer([bar(3600, 100)]), 0), false);
  assert.deepEqual(candles.bars, []);
  assert.equal(candles.load("eth", answer([bar(3600, 5)], "PF_ETHUSD"), 0), true);
  assert.equal(candles.trade(traded(2, 101, 3700), 0), null);
  assert.equal(candles.trade(traded(2, 6, 3700, "PF_ETHUSD"), 0).close, 6);
});

test("a repeated or older trade does not move the price back", () => {
  const candles = createCandles();
  candles.select("btc");
  candles.load("btc", answer([bar(3600, 100)]), 0);
  candles.trade(traded(5, 105, 3700), 0);
  assert.equal(candles.trade(traded(4, 90, 3650), 0), null);
  assert.equal(candles.trade(traded(5, 105, 3700), 0), null);
  assert.equal(candles.bars.at(-1).close, 105);
});

function network() {
  const net = { time: 0, sockets: [], waits: [], trades: [], opens: 0 };
  net.feed = createFeed({
    open: () => {
      const handlers = {};
      const socket = {
        readyState: 0,
        sent: [],
        addEventListener: (name, work) => (handlers[name] = work),
        send: (text) => socket.sent.push(JSON.parse(text)),
        close: () => (socket.closed = true),
        opens: () => ((socket.readyState = 1), handlers.open()),
        says: (message) => handlers.message({ data: JSON.stringify(message) }),
        drops: () => ((socket.readyState = 3), handlers.close()),
      };
      net.sockets.push(socket);
      return socket;
    },
    now: () => net.time,
    later: (work, wait) => net.waits.push({ work, wait }),
    onOpen: () => net.opens++,
    onTrade: (trade) => net.trades.push(trade.trade_id),
  });
  return net;
}

const asked = (socket) =>
  socket.sent.filter((m) => m.method === "subscribe").map((m) => m.params.symbol[0]);
const reply = (symbol, success) => ({
  method: "subscribe", success, result: { channel: "trade", symbol },
});

test("prices are live only after the exchange confirms this coin", () => {
  const { feed, sockets, ...net } = network();
  feed.connect();
  assert.equal(feed.status(), "none");
  feed.follow("PF_XBTUSD");
  sockets[0].opens();
  sockets[0].says({ channel: "status" });
  sockets[0].says({ channel: "heartbeat" });
  assert.equal(feed.status(), "waiting");
  sockets[0].says(reply("PF_XBTUSD", true));
  assert.equal(feed.status(), "live");
  feed.follow("PF_ETHUSD");
  assert.equal(feed.status(), "waiting");
  feed.follow("PF_XBTUSD");
  assert.equal(feed.status(), "live");
  assert.deepEqual(asked(sockets[0]), ["PF_XBTUSD", "PF_ETHUSD"]);
  feed.follow(null);
  assert.equal(feed.status(), "none");
  assert.deepEqual(net.trades, []);
});

test("a refused subscription is asked again", () => {
  const { feed, sockets } = network();
  feed.connect();
  sockets[0].opens();
  feed.follow("PF_XBTUSD");
  feed.follow("PF_XBTUSD");
  assert.equal(asked(sockets[0]).length, 1);
  sockets[0].says(reply("PF_XBTUSD", false));
  assert.equal(feed.status(), "waiting");
  feed.follow("PF_XBTUSD");
  assert.equal(asked(sockets[0]).length, 2);
});

test("silence ends live, and a dead connection is replaced", () => {
  const net = network();
  net.feed.connect();
  net.feed.follow("PF_XBTUSD");
  net.sockets[0].opens();
  net.sockets[0].says(reply("PF_XBTUSD", true));
  net.time = 16_000;
  assert.equal(net.feed.status(), "waiting");
  net.feed.check();
  assert.equal(net.sockets.length, 1);
  net.time = 31_000;
  net.feed.check();
  assert.equal(net.sockets.length, 2);
  assert.equal(net.sockets[0].closed, true);
  net.sockets[0].drops();
  assert.equal(net.waits.length, 0);
  net.sockets[1].opens();
  assert.deepEqual(asked(net.sockets[1]), ["PF_XBTUSD"]);
  net.sockets[1].says(reply("PF_XBTUSD", true));
  assert.equal(net.feed.status(), "live");
  assert.equal(net.opens, 2);
});

test("a dropped connection is retried, slower each time", () => {
  const net = network();
  net.feed.connect();
  net.feed.follow("PF_XBTUSD");
  for (let n = 0; n < 7; n++) {
    net.sockets.at(-1).drops();
    assert.equal(net.feed.status(), "waiting");
    net.waits.at(-1).work();
  }
  assert.deepEqual(net.waits.map((w) => w.wait), [1000, 2000, 4000, 8000, 16000, 30000, 30000]);
  net.sockets.at(-1).opens();
  net.sockets.at(-1).drops();
  assert.equal(net.waits.at(-1).wait, 1000);
});

test("trades arrive oldest first", () => {
  const net = network();
  net.feed.connect();
  net.sockets[0].opens();
  net.sockets[0].says({ channel: "trade", data: [{ trade_id: 3 }, { trade_id: 1 }, { trade_id: 2 }] });
  assert.deepEqual(net.trades, [1, 2, 3]);
});
