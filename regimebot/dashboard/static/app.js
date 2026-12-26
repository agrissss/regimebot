import { createFeed } from "./feed.js";
import { createFigures } from "./figures.js";
import { createCandles } from "./live.js";
import { chosenBot, moneyIn, walletGroups } from "./money.js";

const Charts = window.LightweightCharts;
const FEED = "wss://uws.kraken.com/v2/public";
const SIZES = { "1m": "1 min", "15m": "15 min", "1h": "1 hour", "4h": "4 hours", "1d": "1 day" };
const POLL_MS = 10_000;
const CANDLES_MS = 60_000;
const PING_MS = 10_000;
const REQUEST_MS = 60_000;
const CURVE_MARGIN = 0.1;
const BARS_SHOWN = 120;
const RECENT_ITEMS = 8;
const STATES = {
  running: "Running",
  stopped: "Stopped",
  ended: "Finished",
  not_responding: "Not responding",
};
const FEED_TEXT = {
  live: "Live prices",
  waiting: "Waiting for live prices",
  none: "Prices update every minute",
};

const $ = (id) => document.getElementById(id);
const remembered = new URLSearchParams(location.hash.slice(1));
const view = {
  bots: [],
  key: remembered.get("bot"),
  symbol: remembered.get("coin"),
  size: SIZES[remembered.get("size")] ? remembered.get("size") : "1h",
  older: false,
};
const candles = createCandles();
let wallet = moneyIn(null);

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

const price = (value) =>
  value.toLocaleString("en-US", {
    minimumFractionDigits: value >= 1000 ? 0 : 2,
    maximumFractionDigits: value >= 1000 ? 0 : 2,
  });
const percent = (value) => {
  const text = `${Math.abs(value * 100).toFixed(2)}%`;
  return text === "0.00%" ? text : `${value < 0 ? "−" : "+"}${text}`;
};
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
  const reply = await fetch(path, { signal: AbortSignal.timeout(REQUEST_MS) }).catch(() => {
    throw new Error(
      "The dashboard program is not answering. If it has stopped, start it with: regimebot dashboard.",
    );
  });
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
  const last = candles.bars.at(-1);
  $("price-title").textContent = last
    ? `${coinOf(view.symbol)} $${price(last.close)}`
    : coinOf(view.symbol ?? "");
}

function drawBots() {
  const { euro, dollar } = walletGroups(view.bots);
  drawList($("bots"), euro.length ? euro : dollar);
  drawList($("dollar-bots"), euro.length ? dollar : []);
  $("dollar-wallets").hidden = !euro.length || !dollar.length;
  $("total").textContent = euro.length ? moneyIn(euro[0].eur_usd).money(euro[0].start) : "";
  $("total-note").textContent = euro.length
    ? "of pretend money. Each bot tries its own strategy with the same €100, so nothing is added up."
    : `${dollar.length} bots with simulated money`;
}

function drawList(list, bots) {
  for (const bot of bots) {
    let button = list.querySelector(`[data-key="${CSS.escape(bot.key)}"]`);
    if (!button) {
      button = make("button", { type: "button" });
      button.dataset.key = bot.key;
      button.addEventListener("click", () => choose({ key: bot.key }));
      list.append(make("li", {}, button));
    }
    button.setAttribute("aria-current", String(bot.key === view.key));
    const running = bot.state === "running";
    button.replaceChildren(
      make("span", { className: "name", textContent: bot.title }),
      make("span", {
        className: moneyIn(bot.eur_usd).direction(bot.result),
        textContent: percent(bot.result / bot.start),
      }),
      make("span", {
        className: running && !bot.halt ? "status" : "status bad",
        textContent: (running && bot.halt?.label) || STATES[bot.state],
      }),
    );
  }
}

function stateText(bot) {
  const now = Date.now() / 1000;
  if (bot.state === "running") {
    if (bot.halt) return bot.halt.text;
    return `Running. Started ${when(bot.started)}. Next check in ${span(bot.next_check - now)}.`;
  }
  const seen = bot.last_poll ? ` Last seen ${when(bot.last_poll)}.` : "";
  return `${STATES[bot.state]}.${seen}${bot.halt ? ` ${bot.halt.text}` : ""}`;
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
        make("dd", { className: `figure ${wallet.direction(value)}`, textContent: wallet.signed(value) }),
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
                className: wallet.direction(item.profit),
                textContent: wallet.signed(item.profit),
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
  const head = ["Coin", "Open profit", "Worth", "Entry", "Valued at"];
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
      make("td", {}, make("span", {
          className: wallet.direction(p.profit),
          textContent: wallet.signed(p.profit),
        })),
      make("td", { textContent: wallet.plain(p.value) }),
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
  curve.applyOptions({ baseValue: { type: "price", price: wallet.own(bot.start) } });
  curve.setData(bot.curve.map(([time, value]) => ({ time, value: wallet.own(value) })));
  const points = bot.curve.length;
  curveChart.timeScale().setVisibleLogicalRange({ from: -points * CURVE_MARGIN, to: points });
  $("curve").setAttribute("aria-label", `Balance from ${wallet.money(bot.start)} to ${wallet.money(bot.equity)}`);
  $("curve-note").textContent = `Started with ${wallet.money(bot.start)}, now ${wallet.money(bot.equity)}.`;
}

function drawBot(bot) {
  wallet = moneyIn(bot.eur_usd);
  $("rate").textContent = bot.eur_usd ? `Euro amounts use a fixed rate: €1 is $${bot.eur_usd}.` : "";
  $("title").textContent = bot.title;
  $("about").textContent = bot.about;
  $("state").textContent = stateText(bot);
  $("balance").textContent = wallet.money(bot.equity);
  $("valued").textContent = bot.valued;
  $("result").className = wallet.direction(bot.result);
  $("result").textContent = `${wallet.signed(bot.result)} (${percent(bot.result / bot.start)})`;
  drawChoices("coins", Object.fromEntries(bot.symbols.map((s) => [s, coinOf(s)])), view.symbol, (symbol) =>
    choose({ symbol }),
  );
  drawChoices("sizes", SIZES, view.size, (size) => choose({ size }));
}

function drawDetail(bot) {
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
  $("main").classList.remove("waiting");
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

function clearChart() {
  series.setData([]);
  drawMarks({ markers: [], lines: [] });
  drawPrice();
  $("chart-age").textContent = "";
  $("chart-note").textContent = "Loading candles";
  feed.follow(null);
}

let refreshed = 0;
async function loadCandles() {
  const key = `${view.key} ${view.symbol} ${view.size}`;
  if (candles.select(key)) clearChart();
  const query = new URLSearchParams({ symbol: view.symbol, timeframe: view.size });
  const path = `api/bots/${encodeURIComponent(view.key)}/candles?${query}`;
  try {
    const data = await getJson(path);
    const before = candles.bars;
    if (!candles.load(key, data, Date.now())) return;
    refreshed = Date.now() / 1000;
    const range = before.length ? chart.timeScale().getVisibleLogicalRange() : null;
    chart.applyOptions(chartOptions(view.size === "1d"));
    series.setData(candles.bars);
    if (range) {
      const by = Math.max(0, before.findIndex((c) => c.time === candles.bars[0]?.time));
      chart.timeScale().setVisibleLogicalRange({ from: range.from - by, to: range.to - by });
    } else {
      const n = candles.bars.length;
      chart.timeScale().setVisibleLogicalRange({ from: n - BARS_SHOWN, to: n + 4 });
    }
    drawMarks(data);
    drawPrice();
    $("candles").setAttribute(
      "aria-label",
      `${coinOf(view.symbol)} candles, ${SIZES[view.size]} each, with ${data.markers.length} trades marked`,
    );
    $("chart-note").textContent = candles.bars.length ? "" : "No candles for this coin yet.";
    $("chart-age").textContent = "";
    feed.follow(candles.product);
    drawFeed();
  } catch (error) {
    if (candles.key === key) showCandleProblem(error.message);
  }
}

function showCandleProblem(message) {
  if (candles.bars.length) {
    $("chart-age").textContent = `Candles last refreshed ${when(refreshed)}. ${message}`;
  } else {
    $("chart-note").textContent = message;
  }
}

let completeAt = 0;
const loadFigures = createFigures({
  getJson,
  chosen: () => view.key,
  onList(bots) {
    view.bots = bots;
    const bot = chosenBot(bots, view.key);
    const changed = view.key !== bot.key || !bot.symbols.includes(view.symbol);
    view.key = bot.key;
    if (!bot.symbols.includes(view.symbol)) view.symbol = bot.symbols[0];
    drawBots();
    drawBot(bot);
    document.body.classList.remove("loading");
    if (changed || !candles.bars.length) {
      showChosenBot();
      loadCandles();
    }
  },
  onDetail(detail) {
    completeAt = Date.now() / 1000;
    drawDetail(detail);
  },
  onProblem(message) {
    const age = completeAt ? ` Last complete update: ${when(completeAt)}.` : "";
    $("problem").textContent = message ? message + age : "";
    $("problem").hidden = !message;
  },
});

function showChosenBot() {
  const chosen = document.querySelector('nav [aria-current="true"]')?.parentElement;
  if (!chosen) return;
  const strip = chosen.parentElement;
  if (strip.id === "dollar-bots") $("dollar-wallets").open = true;
  strip.scrollLeft = chosen.offsetLeft - strip.offsetLeft;
}

function choose(change) {
  Object.assign(view, change);
  const bot = view.bots.find((b) => b.key === view.key);
  if (!bot.symbols.includes(view.symbol)) view.symbol = bot.symbols[0];
  if (change.key) {
    view.older = false;
    $("main").classList.add("waiting");
  }
  remember();
  drawBots();
  drawBot(bot);
  loadCandles();
  loadFigures();
}

function drawFeed() {
  const status = feed.status();
  const text = candles.bars.length ? FEED_TEXT[status] : "";
  if ($("feed").textContent === text) return;
  $("feed").className = status === "live" ? "feed live" : "feed";
  $("feed").textContent = text;
}

const feed = createFeed({
  open: () => new WebSocket(FEED),
  now: Date.now,
  later: setTimeout.bind(window),
  onOpen: () => candles.bars.length && loadCandles(),
  onTrade: (trade) => {
    const next = candles.trade(trade, Date.now());
    if (!next) return;
    series.update(next);
    drawPrice();
  },
});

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
feed.connect();
whenVisible(loadFigures, POLL_MS);
whenVisible(() => view.symbol && loadCandles(), CANDLES_MS);
setInterval(feed.check, PING_MS);
setInterval(drawFeed, 1000);
