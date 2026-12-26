import { applyTrade, mergeLive } from "./live.js";

const Charts = window.LightweightCharts;
const FEED = "wss://uws.kraken.com/v2/public";
const SIZES = { "1m": "1 min", "15m": "15 min", "1h": "1 hour", "4h": "4 hours", "1d": "1 day" };
const POLL_MS = 10_000;
const CANDLES_MS = 60_000;
const PING_MS = 30_000;
const QUIET_MS = 15_000;
const RETRY_MAX_MS = 30_000;
const BARS_SHOWN = 120;
const RECENT_ITEMS = 8;
const STATES = {
  running: "Running",
  stopped: "Stopped",
  ended: "Finished",
  not_responding: "Not responding",
};

const $ = (id) => document.getElementById(id);
const remembered = new URLSearchParams(location.hash.slice(1));
const view = {
  bots: [],
  key: remembered.get("bot"),
  symbol: remembered.get("coin"),
  size: SIZES[remembered.get("size")] ? remembered.get("size") : "1h",
  candles: [],
  seconds: 3600,
  product: null,
  older: false,
};

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

const dollars = (value) =>
  Math.abs(value).toLocaleString("en-US", { style: "currency", currency: "USD" });
const money = (value) => (value < 0 ? `−${dollars(value)}` : dollars(value));
const price = (value) =>
  value.toLocaleString("en-US", {
    minimumFractionDigits: value >= 1000 ? 0 : 2,
    maximumFractionDigits: value >= 1000 ? 0 : 2,
  });
const rounded = (value) => Math.round(value * 100) / 100;
const signed = (value) =>
  rounded(value) === 0 ? dollars(0) : `${value > 0 ? "+" : "−"}${dollars(value)}`;
const percent = (value) => {
  const text = `${Math.abs(value * 100).toFixed(2)}%`;
  return text === "0.00%" ? text : `${value < 0 ? "−" : "+"}${text}`;
};
const direction = (value) => (rounded(value) === 0 ? "" : value > 0 ? "up" : "down");
const coinOf = (symbol) => symbol.split("/")[0];
const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const when = (seconds) =>
  new Date(seconds * 1000).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });

function span(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h` : `${Math.round(hours / 24)} days`;
}

async function getJson(path) {
  const reply = await fetch(path);
  const body = await reply.json();
  if (!reply.ok) throw new Error(body.error);
  return body;
}

function chartOptions(daily) {
  const label = (seconds, options) =>
    new Date(seconds * 1000).toLocaleString("en-GB", daily ? { ...options, timeZone: "UTC" } : options);
  const date = { day: "numeric", month: "short" };
  const clock = { hour: "2-digit", minute: "2-digit" };
  return {
    autoSize: true,
    layout: {
      background: { color: color("--surface") },
      textColor: color("--quiet"),
      fontFamily: getComputedStyle(document.body).fontFamily,
      fontSize: 14,
    },
    grid: { vertLines: { color: color("--grid") }, horzLines: { color: color("--grid") } },
    rightPriceScale: { borderColor: color("--line") },
    timeScale: {
      borderColor: color("--line"),
      timeVisible: !daily,
      rightOffset: 4,
      tickMarkFormatter: (time, kind) =>
        kind === 0
          ? label(time, { year: "numeric" })
          : kind === 1
            ? label(time, { month: "short" })
            : label(time, kind === 2 ? date : clock),
    },
    localization: {
      priceFormatter: price,
      timeFormatter: (time) => label(time, daily ? date : { ...date, ...clock }),
    },
  };
}

function candleColors() {
  const [up, down] = [color("--up"), color("--down")];
  return {
    upColor: color("--surface"),
    downColor: down,
    borderUpColor: up,
    borderDownColor: down,
    wickUpColor: up,
    wickDownColor: down,
    priceLineColor: color("--ink"),
  };
}

function curveColors() {
  const [up, down] = [color("--up"), color("--down")];
  const clear = "rgba(0, 0, 0, 0)";
  return {
    topLineColor: up,
    topFillColor1: clear,
    topFillColor2: clear,
    bottomLineColor: down,
    bottomFillColor1: clear,
    bottomFillColor2: clear,
  };
}

const chart = Charts.createChart($("candles"), chartOptions(false));
const series = chart.addSeries(Charts.CandlestickSeries, candleColors());
const marks = Charts.createSeriesMarkers(series, []);
let lines = [];
const curveOptions = () => {
  const options = chartOptions(false);
  return { ...options, layout: { ...options.layout, attributionLogo: false } };
};
const curveChart = Charts.createChart($("curve"), curveOptions());
const curve = curveChart.addSeries(Charts.BaselineSeries, {
  ...curveColors(),
  lineWidth: 2,
  priceLineVisible: false,
});

function remember() {
  const kept = new URLSearchParams({ bot: view.key, coin: view.symbol, size: view.size });
  history.replaceState(null, "", `#${kept}`);
}

function drawPrice() {
  const last = view.candles.at(-1);
  $("price-title").textContent = last
    ? `${coinOf(view.symbol)} $${price(last.close)}`
    : coinOf(view.symbol ?? "");
}

function drawBots() {
  const list = $("bots");
  for (const bot of view.bots) {
    let button = list.querySelector(`[data-key="${CSS.escape(bot.key)}"]`);
    if (!button) {
      button = make("button", { type: "button" });
      button.dataset.key = bot.key;
      button.addEventListener("click", () => choose({ key: bot.key }));
      list.append(make("li", {}, button));
    }
    button.setAttribute("aria-current", String(bot.key === view.key));
    const bad = bot.state !== "running" || Boolean(bot.paused);
    button.replaceChildren(
      make("span", { className: "name", textContent: bot.title }),
      make("span", {
        className: direction(bot.result),
        textContent: percent(bot.result / bot.start),
      }),
      make("span", {
        className: bad ? "status bad" : "status",
        textContent: bot.paused ? "Paused by its safety limit" : STATES[bot.state],
      }),
    );
  }
  const total = view.bots.reduce((sum, bot) => sum + bot.equity, 0);
  const start = view.bots.reduce((sum, bot) => sum + bot.start, 0);
  $("total").textContent = money(total);
  $("total-note").textContent =
    `in ${view.bots.length} bots, ${signed(total - start)} so far. Simulated money.`;
}

function stateText(bot) {
  const now = Date.now() / 1000;
  if (bot.paused) return bot.paused;
  if (bot.state === "running") {
    return `Running since ${when(bot.started)}. Next check in ${span(bot.next_check - now)}.`;
  }
  const seen = bot.last_poll ? ` Last seen ${when(bot.last_poll)}.` : "";
  return `${STATES[bot.state]}.${seen}`;
}

function drawChoices(id, options, chosen, pick) {
  const group = $(id);
  const same = [...group.children].map((b) => b.value).join() === Object.keys(options).join();
  if (!same) {
    group.replaceChildren(
      ...Object.entries(options).map(([value, textContent]) => {
        const button = make("button", { type: "button", value, textContent });
        button.addEventListener("click", () => pick(value));
        return button;
      }),
    );
  }
  for (const button of group.children) {
    button.setAttribute("aria-pressed", String(button.value === chosen));
  }
}

function drawMoney(costs) {
  const rows = [
    ["Before costs", costs.before_costs, "What the trades made on price alone"],
    ["Fees", -costs.fees, "Paid to the exchange for every order"],
    ["Slippage", -costs.slippage, "Prices moved between deciding and trading"],
    ["Funding", -costs.funding, "Paid between traders for holding"],
    ["Result", costs.result, "What is left"],
  ];
  $("money").replaceChildren(
    ...rows.map(([name, value, note]) =>
      make(
        "div",
        {},
        make("dt", { textContent: name }),
        make("dd", { className: `figure ${direction(value)}`, textContent: signed(value) }),
        make("dd", { className: "note", textContent: note }),
      ),
    ),
  );
}

function drawActivity(all) {
  const items = view.older ? all : all.slice(0, RECENT_ITEMS);
  $("older").hidden = items.length === all.length;
  if (!items.length) {
    $("activity").replaceChildren(make("li", { textContent: "It has not traded yet." }));
    return;
  }
  $("activity").replaceChildren(
    ...items.map((item) =>
      make(
        "li",
        {},
        make(
          "div",
          { className: "head" },
          make("span", { textContent: item.title }),
          item.profit === null
            ? ""
            : make("span", {
                className: direction(item.profit),
                textContent: signed(item.profit),
              }),
        ),
        make("p", { textContent: item.why }),
        make("p", {
          className: "size",
          textContent: [when(item.time), item.detail].filter(Boolean).join(", "),
        }),
      ),
    ),
  );
}

function drawHoldings(positions) {
  if (!positions.length) {
    $("holdings").replaceChildren(make("p", { textContent: "Nothing at the moment." }));
    return;
  }
  const head = ["Coin", "Profit", "Worth", "Entry", "Now"];
  const rows = positions.map((p) =>
    make(
      "tr",
      {},
      make(
        "th",
        { scope: "row" },
        p.coin,
        make("span", {
          className: "side",
          textContent: p.side === "long" ? "Gains if it rises" : "Gains if it falls",
        }),
      ),
      make("td", {}, make("span", { className: direction(p.profit), textContent: signed(p.profit) })),
      make("td", { textContent: dollars(p.value) }),
      make("td", { textContent: `$${price(p.entry)}` }),
      make("td", { textContent: `$${price(p.price)}` }),
    ),
  );
  $("holdings").replaceChildren(
    make(
      "table",
      {},
      make("thead", {}, make("tr", {}, ...head.map((h) => make("th", { scope: "col", textContent: h })))),
      make("tbody", {}, ...rows),
    ),
  );
}

function drawCurve(bot) {
  curve.applyOptions({ baseValue: { type: "price", price: bot.start } });
  curve.setData(bot.curve.map(([time, value]) => ({ time, value })));
  curveChart.timeScale().fitContent();
  $("curve").setAttribute("aria-label", `Balance from ${money(bot.start)} to ${money(bot.equity)}`);
  $("curve-note").textContent = `Started with ${money(bot.start)}, now ${money(bot.equity)}.`;
}

function drawDetail(bot) {
  $("title").textContent = bot.title;
  $("about").textContent = bot.about;
  $("state").textContent = stateText(bot);
  $("balance").textContent = money(bot.equity);
  $("valued").textContent = bot.valued ? `Valued at the prices of ${when(bot.valued)}` : "";
  $("result").className = direction(bot.result);
  $("result").textContent = `${signed(bot.result)} (${percent(bot.result / bot.start)})`;
  drawChoices("coins", Object.fromEntries(bot.symbols.map((s) => [s, coinOf(s)])), view.symbol, (symbol) =>
    choose({ symbol }),
  );
  drawChoices("sizes", SIZES, view.size, (size) => choose({ size }));
  drawMoney(bot.costs);
  drawActivity(bot.activity);
  $("older").onclick = () => {
    view.older = true;
    drawActivity(bot.activity);
  };
  drawHoldings(bot.positions);
  drawCurve(bot);
  $("outlook").replaceChildren(
    ...bot.outlook.map((o) =>
      make("div", {}, make("dt", { textContent: o.coin }), make("dd", { textContent: o.text })),
    ),
  );
}

function drawMarks(data) {
  marks.setMarkers(
    data.markers.map(({ time, side, text }) => ({
      time,
      text,
      position: side === "buy" ? "belowBar" : "aboveBar",
      shape: side === "buy" ? "arrowUp" : "arrowDown",
      color: color("--ink"),
    })),
  );
  lines.forEach((line) => series.removePriceLine(line));
  lines = data.lines.map(({ title, price }) =>
    series.createPriceLine({
      title,
      price,
      color: color("--quiet"),
      lineWidth: 1,
      lineStyle: Charts.LineStyle.Dashed,
      axisLabelVisible: true,
    }),
  );
}

let shown = "";
async function loadCandles() {
  const asked = `${view.key} ${view.symbol} ${view.size}`;
  const fresh = asked !== shown;
  if (fresh) $("chart-note").textContent = "Loading candles";
  const query = new URLSearchParams({ symbol: view.symbol, timeframe: view.size });
  try {
    const data = await getJson(`api/bots/${encodeURIComponent(view.key)}/candles?${query}`);
    if (asked !== `${view.key} ${view.symbol} ${view.size}`) return;
    const range = chart.timeScale().getVisibleLogicalRange();
    const moved = view.candles.findIndex((c) => c.time === data.candles[0]?.time);
    view.candles = fresh ? data.candles : mergeLive(data.candles, view.candles.at(-1));
    view.seconds = data.seconds;
    view.product = data.live_product;
    chart.applyOptions(chartOptions(view.size === "1d"));
    series.setData(view.candles);
    if (fresh || !range) {
      const n = view.candles.length;
      chart.timeScale().setVisibleLogicalRange({ from: n - BARS_SHOWN, to: n + 4 });
    } else {
      const by = Math.max(0, moved);
      chart.timeScale().setVisibleLogicalRange({ from: range.from - by, to: range.to - by });
    }
    drawMarks(data);
    drawPrice();
    $("candles").setAttribute(
      "aria-label",
      `${coinOf(view.symbol)} candles, ${SIZES[view.size]} each, with ${data.markers.length} trades marked`,
    );
    $("chart-note").textContent = data.candles.length ? "" : "No candles for this coin yet.";
    shown = asked;
    follow();
  } catch (error) {
    if (fresh) $("chart-note").textContent = error.message;
  }
}

async function loadFigures() {
  try {
    view.bots = (await getJson("api/bots")).bots;
    const bot = view.bots.find((b) => b.key === view.key) ?? view.bots[0];
    const changed = view.key !== bot.key || !bot.symbols.includes(view.symbol);
    view.key = bot.key;
    if (!bot.symbols.includes(view.symbol)) view.symbol = bot.symbols[0];
    drawBots();
    if (changed || !shown) {
      showChosenBot();
      loadCandles();
    }
    const key = view.key;
    const data = await getJson(`api/bots/${encodeURIComponent(key)}`);
    if (key === view.key) drawDetail(data);
    document.body.classList.remove("loading");
    $("problem").hidden = true;
  } catch (error) {
    const lost = error instanceof TypeError;
    $("problem").textContent = lost
      ? "The dashboard program has stopped. Start it again with: regimebot dashboard"
      : error.message;
    $("problem").hidden = false;
  }
}

function showChosenBot() {
  const strip = $("bots");
  const chosen = strip.querySelector('[aria-current="true"]')?.parentElement;
  if (chosen) strip.scrollLeft = chosen.offsetLeft - strip.offsetLeft;
}

function choose(change) {
  if (change.key) view.older = false;
  Object.assign(view, change);
  remember();
  drawBots();
  loadCandles();
  loadFigures();
}

let socket = null;
let retry = 1000;
let heard = 0;

function drawFeed() {
  const live = Date.now() - heard < QUIET_MS;
  const text = live ? "Live prices" : "Reconnecting to live prices";
  if ($("feed").textContent === text) return;
  $("feed").className = live ? "feed live" : "feed";
  $("feed").textContent = text;
}

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

const followed = new Set();
function follow() {
  if (!view.product || followed.has(view.product) || socket?.readyState !== WebSocket.OPEN) return;
  followed.add(view.product);
  send({
    method: "subscribe",
    params: {
      channel: "trade",
      asset_class: "derivatives",
      symbol: [view.product],
      snapshot: true,
    },
  });
}

function onTrades(message) {
  const oldestFirst = message.data.toSorted((a, b) => a.trade_id - b.trade_id);
  for (const trade of oldestFirst) {
    const last = view.candles.at(-1);
    if (trade.symbol !== view.product || !last) continue;
    const next = applyTrade(last, trade.price, Date.parse(trade.timestamp) / 1000, view.seconds);
    if (!next) continue;
    if (next.time === last.time) view.candles.pop();
    view.candles.push(next);
    series.update(next);
    drawPrice();
  }
}

function connect() {
  socket = new WebSocket(FEED);
  followed.clear();
  socket.addEventListener("open", () => {
    retry = 1000;
    follow();
    if (shown) loadCandles();
  });
  socket.addEventListener("message", (event) => {
    heard = Date.now();
    drawFeed();
    const message = JSON.parse(event.data);
    if (message.channel === "trade") onTrades(message);
  });
  socket.addEventListener("close", () => {
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, RETRY_MAX_MS);
  });
}

function whenVisible(work, every) {
  setInterval(() => document.hidden || work(), every);
  document.addEventListener("visibilitychange", () => document.hidden || work());
}

matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  chart.applyOptions(chartOptions(view.size === "1d"));
  curveChart.applyOptions(curveOptions());
  series.applyOptions(candleColors());
  curve.applyOptions(curveColors());
  loadCandles();
});

loadFigures();
connect();
whenVisible(loadFigures, POLL_MS);
whenVisible(() => view.symbol && loadCandles(), CANDLES_MS);
setInterval(() => send({ method: "ping" }), PING_MS);
setInterval(drawFeed, 1000);
