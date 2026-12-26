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

export function chosenBot(bots, key) {
  return bots.find((bot) => bot.key === key) ?? walletGroups(bots).euro[0] ?? bots[0];
}
