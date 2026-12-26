export function createFigures({ getJson, chosen, onList, onDetail, onProblem }) {
  let started = 0;
  let listed = 0;
  let detailed = 0;
  let settled = 0;

  function settle(turn, message) {
    if (turn < settled) return;
    settled = turn;
    onProblem(message);
  }

  return async function load() {
    const turn = ++started;
    try {
      const { bots } = await getJson("api/bots");
      if (turn < listed) return;
      listed = turn;
      onList(bots);
      const detail = await getJson(`api/bots/${encodeURIComponent(chosen())}`);
      if (detail.key === chosen() && turn > detailed) {
        detailed = turn;
        onDetail(detail);
      }
      settle(turn, null);
    } catch (error) {
      settle(turn, error.message);
    }
  };
}
