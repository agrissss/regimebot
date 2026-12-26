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
