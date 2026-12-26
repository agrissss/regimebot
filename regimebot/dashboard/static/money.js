export function moneyIn(eurUsd) {
  const [rate, currency] = eurUsd ? [eurUsd, "EUR"] : [1, "USD"];
  const own = (value) => value / rate;
  const cents = (value) => Math.round(own(value) * 100);
  const plain = (value) =>
    Math.abs(own(value)).toLocaleString("en-US", { style: "currency", currency });
  return {
    own,
    plain,
    money: (value) => (cents(value) < 0 ? `−${plain(value)}` : plain(value)),
    signed: (value) =>
      cents(value) === 0 ? plain(0) : `${value > 0 ? "+" : "−"}${plain(value)}`,
    direction: (value) => (cents(value) === 0 ? "" : value > 0 ? "up" : "down"),
  };
}

export function walletGroups(bots) {
  return { euro: bots.filter((bot) => bot.eur_usd), dollar: bots.filter((bot) => !bot.eur_usd) };
}

export function overview(bots) {
  const { euro, dollar } = walletGroups(bots);
  if (!euro.length) {
    return { main: dollar, older: [], total: "", note: `Bots with simulated money: ${dollar.length}` };
  }
  const total = moneyIn(euro[0].eur_usd).money(euro[0].start);
  const who = euro.length === 1 ? "The bot" : `Each of the ${euro.length} bots`;
  return {
    main: euro,
    older: dollar,
    total,
    note: `of pretend money. ${who} in the main list tries its own strategy with the same ${total}, so nothing is added up.`,
  };
}

export function balanceCurve(bot) {
  const { own } = moneyIn(bot.eur_usd);
  return {
    base: own(bot.start),
    points: bot.curve.map(([time, value]) => ({ time, value: own(value) })),
  };
}

export function rateText(bot) {
  return bot.eur_usd
    ? `Euro amounts use a fixed rate: €1 is $${bot.eur_usd}. Coin prices are in dollars.`
    : "";
}

export function chosenBot(bots, key) {
  return bots.find((bot) => bot.key === key) ?? walletGroups(bots).euro[0] ?? bots[0];
}
