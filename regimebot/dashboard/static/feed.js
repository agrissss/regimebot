export const QUIET_MS = 15_000;
const DEAD_MS = 30_000;
const RETRY_MS = 1_000;
const RETRY_MAX_MS = 30_000;

export function createFeed({ open, now, later, onOpen, onTrade }) {
  let socket = null;
  let product = null;
  let heard = 0;
  let retry = RETRY_MS;
  const asked = new Set();
  const confirmed = new Set();

  function send(message) {
    if (socket?.readyState === 1) socket.send(JSON.stringify(message));
  }

  function ask() {
    if (!product || asked.has(product) || socket?.readyState !== 1) return;
    asked.add(product);
    send({
      method: "subscribe",
      params: { channel: "trade", asset_class: "derivatives", symbol: [product], snapshot: true },
    });
  }

  function receive(message) {
    if (message.method === "subscribe") {
      const symbol = message.result?.symbol;
      if (message.success) confirmed.add(symbol);
      else asked.delete(symbol);
    }
    if (message.channel === "trade") {
      message.data.toSorted((a, b) => a.trade_id - b.trade_id).forEach(onTrade);
    }
  }

  function connect() {
    const mine = open();
    socket = mine;
    heard = now();
    asked.clear();
    confirmed.clear();
    const current = (work) => (event) => mine === socket && work(event);
    mine.addEventListener(
      "open",
      current(() => {
        retry = RETRY_MS;
        ask();
        onOpen();
      }),
    );
    mine.addEventListener(
      "message",
      current((event) => {
        heard = now();
        receive(JSON.parse(event.data));
      }),
    );
    mine.addEventListener(
      "close",
      current(() => {
        socket = null;
        later(connect, retry);
        retry = Math.min(retry * 2, RETRY_MAX_MS);
      }),
    );
  }

  return {
    connect,
    follow(next) {
      product = next;
      ask();
    },
    check() {
      send({ method: "ping" });
      if (!socket || now() - heard <= DEAD_MS) return;
      const dead = socket;
      connect();
      dead.close();
    },
    status() {
      if (!product) return "none";
      return socket && confirmed.has(product) && now() - heard < QUIET_MS ? "live" : "waiting";
    },
  };
}
