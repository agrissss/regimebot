import { QUIET_MS } from "./feed.js";

export function applyTrade(last, price, seconds, width) {
  const time = Math.floor(seconds / width) * width;
  if (time < last.time) return null;
  if (time > last.time) return { time, open: price, high: price, low: price, close: price };
  return {
    time,
    open: last.open,
    high: Math.max(last.high, price),
    low: Math.min(last.low, price),
    close: price,
  };
}

export function mergeLive(candles, live) {
  const last = candles.at(-1);
  if (!last || !live || live.time < last.time) return candles;
  if (live.time > last.time) return [...candles, live];
  const merged = {
    ...last,
    high: Math.max(last.high, live.high),
    low: Math.min(last.low, live.low),
    close: live.close,
  };
  return [...candles.slice(0, -1), merged];
}

export function createCandles() {
  let wanted = null;
  let bars = [];
  let seconds = 0;
  let product = null;
  let newest = 0;
  let traded = -Infinity;

  return {
    get key() {
      return wanted;
    },
    get bars() {
      return bars;
    },
    get product() {
      return product;
    },
    select(key) {
      if (key === wanted) return false;
      wanted = key;
      bars = [];
      product = null;
      newest = 0;
      traded = -Infinity;
      return true;
    },
    load(key, data, now) {
      if (key !== wanted) return false;
      const live = now - traded < QUIET_MS;
      bars = live ? mergeLive(data.candles, bars.at(-1)) : [...data.candles];
      seconds = data.seconds;
      product = data.live_product;
      return true;
    },
    trade(trade, now) {
      const last = bars.at(-1);
      if (trade.symbol !== product || !last || trade.trade_id <= newest) return null;
      newest = trade.trade_id;
      const next = applyTrade(last, trade.price, Date.parse(trade.timestamp) / 1000, seconds);
      if (!next) return null;
      traded = now;
      bars = [...(next.time === last.time ? bars.slice(0, -1) : bars), next];
      return next;
    },
  };
}
