import assert from "node:assert/strict";
import { test } from "node:test";

import { createFeed } from "../regimebot/dashboard/static/feed.js";
import { createFigures } from "../regimebot/dashboard/static/figures.js";
import { applyTrade, createCandles, mergeLive } from "../regimebot/dashboard/static/live.js";
import {
  balanceCurve,
  chosenBot,
  moneyIn,
  overview,
  rateText,
} from "../regimebot/dashboard/static/money.js";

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

function program() {
  const page = { key: "a", asked: [], lists: [], details: [], problem: null };
  page.load = createFigures({
    getJson: (path) =>
      new Promise((answers, fails) => page.asked.push({ path, answers, fails: () => fails(new Error("down")) })),
    chosen: () => page.key,
    onList: (bots) => page.lists.push(bots),
    onDetail: (detail) => page.details.push(detail.from),
    onProblem: (message) => (page.problem = message),
  });
  page.asks = async () => {
    page.load();
    await settled();
    return page.asked.at(-1);
  };
  page.receives = async (request, bots = "bots") => {
    request.answers({ bots });
    await settled();
    return page.asked.at(-1);
  };
  return page;
}

const settled = () => new Promise((done) => setTimeout(done));
const detail = (key, from) => ({ key, from });

test("details slower than the next poll are still shown", async () => {
  const page = program();
  let slow = await page.receives(await page.asks());
  for (const poll of [1, 2, 3]) {
    const next = await page.receives(await page.asks());
    slow.answers(detail("a", poll));
    await settled();
    assert.equal(page.details.at(-1), poll);
    slow = next;
  }
});

test("an older answer never replaces a newer one", async () => {
  const page = program();
  const first = await page.asks();
  const second = await page.asks();
  const secondDetail = await page.receives(second, "new");
  await page.receives(first, "old");
  assert.deepEqual(page.lists, ["new"]);
  const thirdDetail = await page.receives(await page.asks(), "newer");
  thirdDetail.answers(detail("a", "third"));
  await settled();
  secondDetail.answers(detail("a", "second"));
  await settled();
  assert.deepEqual(page.details, ["third"]);
});

test("details of a bot that is no longer chosen are not shown", async () => {
  const page = program();
  const request = await page.receives(await page.asks());
  assert.equal(request.path, "api/bots/a");
  page.key = "b";
  request.answers(detail("a", "late"));
  await settled();
  assert.deepEqual(page.details, []);
});

test("a failure is shown until a newer request succeeds", async () => {
  const page = program();
  const slow = await page.receives(await page.asks());
  (await page.asks()).fails();
  await settled();
  assert.equal(page.problem, "down");
  slow.answers(detail("a", 1));
  await settled();
  assert.equal(page.problem, "down");
  (await page.receives(await page.asks())).answers(detail("a", 3));
  await settled();
  assert.equal(page.problem, null);
});

test("a 100 euro wallet is shown in euros", () => {
  const { money, own, plain, signed, direction } = moneyIn(1.0695);
  assert.equal(money(106.95), "€100.00");
  assert.equal(own(2.139).toFixed(6), "2.000000");
  assert.equal(plain(-1.0695), "€1.00");
  assert.equal(money(-1.0695), "−€1.00");
  assert.deepEqual([signed(1.0695), direction(1.0695)], ["+€1.00", "up"]);
  assert.deepEqual([signed(-1.0695), direction(-1.0695)], ["−€1.00", "down"]);
  assert.deepEqual([signed(-0.005), direction(-0.005), money(-0.005)], ["€0.00", "", "€0.00"]);
});

test("a wallet without a rate stays in dollars", () => {
  const { money, own, signed } = moneyIn(null);
  assert.deepEqual([money(10208.91), own(5), signed(-17.98)], ["$10,208.91", 5, "−$17.98"]);
});

const big = { key: "big", eur_usd: null, start: 10000, curve: [[1, 10000], [2, 10203.81]] };
const small = { key: "small", eur_usd: 1.0695, start: 106.95, curve: [[1, 106.95], [2, 108.0195]] };
const small2 = { ...small, key: "small2" };
const keys = (bots) => bots.map((bot) => bot.key);

test("the header speaks only for the euro wallets, which fill the main list", () => {
  const { main, older, total, note } = overview([big, small, small2]);
  assert.deepEqual([keys(main), keys(older), total], [["small", "small2"], ["big"], "€100.00"]);
  assert.equal(
    note,
    "of pretend money. Each of the 2 bots in the main list tries its own strategy with the same €100.00, so nothing is added up.",
  );
  assert.match(overview([small]).note, /The bot in the main list/);
  assert.deepEqual(overview([small]).older, []);
});

test("without euro wallets the dollar ones fill the main list and nothing is added up", () => {
  const { main, older, total, note } = overview([big]);
  assert.deepEqual([keys(main), older, total, note], [["big"], [], "", "Bots with simulated money: 1"]);
});

test("a euro wallet is chosen first unless another bot is remembered", () => {
  assert.equal(chosenBot([big, small, small2], null).key, "small");
  assert.equal(chosenBot([big, small, small2], "big").key, "big");
  assert.equal(chosenBot([big, small, small2], "gone").key, "small");
  assert.equal(chosenBot([big], null).key, "big");
});

test("the balance curve is drawn in the currency of its wallet", () => {
  const euro = balanceCurve(small);
  assert.equal(euro.base.toFixed(4), "100.0000");
  assert.deepEqual(euro.points.map((p) => [p.time, p.value.toFixed(4)]), [[1, "100.0000"], [2, "101.0000"]]);
  assert.deepEqual(balanceCurve(big), {
    base: 10000,
    points: [{ time: 1, value: 10000 }, { time: 2, value: 10203.81 }],
  });
});

test("the exchange rate is named only for a euro wallet", () => {
  assert.equal(rateText(small), "Euro amounts use a fixed rate: €1 is $1.0695. Coin prices are in dollars.");
  assert.equal(rateText(big), "");
});
