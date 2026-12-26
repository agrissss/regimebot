import json
import math
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from regimebot.config import (
    DEFAULT_CONFIG_PATH,
    AppConfig,
    config_hash,
    config_json,
    effective_gross_cap,
    gross_cap_limits,
    load_config,
    timeframe_minutes,
    with_overrides,
)
from regimebot.types import (
    OrderSide,
    Regime,
    Side,
    entry_order_side,
    exit_order_side,
    side_sign,
)

KRAKEN_STEPS = {"BTC/USD:USD": 0.0001, "ETH/USD:USD": 0.001, "SOL/USD:USD": 0.01}


@pytest.fixture(autouse=True)
def _no_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_default_config_loads_independent_of_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = load_config()
    assert cfg.database_url == "sqlite:///data/regimebot.db"
    assert set(cfg.playbook) == set(Regime)
    assert cfg.risk.max_gross_leverage == 1.5
    assert cfg.strategies.mean_reversion.trail_atr_mult is None
    assert cfg.backtest.start.utcoffset() is not None


def test_overrides_apply_and_unknown_path_raises() -> None:
    cfg = load_config(overrides={"risk.risk_per_trade": 0.01, "strategies.trend.min_rr": 3.0})
    assert cfg.risk.risk_per_trade == 0.01
    assert cfg.strategies.trend.min_rr == 3.0
    for bad in ("risk.nope", "nope.risk_per_trade", "risk.risk_per_trade.deeper"):
        with pytest.raises(ValueError, match="unknown config path"):
            load_config(overrides={bad: 1})


def test_override_is_validated() -> None:
    with pytest.raises(ValidationError):
        load_config(overrides={"risk.max_gross_leverage": 1.6})


def test_missing_playbook_regime_rejected(tmp_path: Path) -> None:
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text())
    del raw["playbook"]["range"]
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError, match="playbook missing regimes"):
        load_config(path)


def test_ema_fast_must_be_below_slow() -> None:
    with pytest.raises(ValidationError, match="ema_fast"):
        load_config(overrides={"features.ema_fast": 384})


def test_pctile_window_must_cover_rv_window() -> None:
    with pytest.raises(ValidationError, match="pctile_window"):
        load_config(overrides={"features.pctile_window": 10})


def test_paper_warmup_must_cover_the_feature_warm_up() -> None:
    assert load_config().paper.warmup_bars == 3400  # the default passes (it needs 2976)
    load_config(overrides={"paper.warmup_bars": 2976})
    with pytest.raises(ValidationError, match="paper.warmup_bars 2975 is below the 2976"):
        load_config(overrides={"paper.warmup_bars": 2975})
    with pytest.raises(ValidationError, match="raise paper.warmup_bars to at least 2976"):
        load_config(overrides={"paper.warmup_bars": 2975})
    with pytest.raises(ValidationError, match="raise paper.warmup_bars to at least 3496"):
        load_config(overrides={"features.pctile_window": 3400})  # 96 + 3400


def test_effective_gross_cap() -> None:
    cfg = load_config()  # every symbol in "majors": its 1.0 cap binds before the 1.5 gross cap
    assert effective_gross_cap(cfg.risk, cfg.exchange.symbols) == 1.0
    both = with_overrides(cfg, {"risk.max_group_exposure": 1.5})  # group caps may exceed 1x now
    assert effective_gross_cap(both.risk, both.exchange.symbols) == 1.5
    split = with_overrides(cfg, {"risk.groups": {"a": ["BTC/USDT:USDT"], "b": ["SOL/USDT:USDT"]}})
    assert effective_gross_cap(split.risk, split.exchange.symbols) == 1.5  # no group holds all
    low_gross = with_overrides(cfg, {"risk.max_gross_leverage": 0.8})
    assert effective_gross_cap(low_gross.risk, low_gross.exchange.symbols) == 0.8
    with pytest.raises(ValueError):
        with_overrides(cfg, {"risk.max_group_exposure": 1.6})  # same hard cap as gross
    # the per-asset cap: n symbols can reach at most n x max_asset_exposure
    btc = with_overrides(cfg, {"exchange.symbols": ["BTC/USDT:USDT"]})
    assert effective_gross_cap(btc.risk, btc.exchange.symbols) == 0.75  # not the 1.0 group cap
    two = with_overrides(
        cfg,
        {"exchange.symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"], "risk.max_asset_exposure": 0.6},
    )
    assert effective_gross_cap(two.risk, two.exchange.symbols) == pytest.approx(1.0)  # group
    assert gross_cap_limits(two.risk, two.exchange.symbols) == {
        "gross": 1.5,
        "group": 1.0,
        "asset": pytest.approx(1.2),
    }
    loose = with_overrides(two, {"risk.max_group_exposure": 1.5})
    assert effective_gross_cap(loose.risk, loose.exchange.symbols) == pytest.approx(1.2)  # 2 x 0.6


def test_min_notional_is_configured_positive_and_defaults_for_old_stored_configs() -> None:
    assert load_config().risk.min_notional == 10.0
    assert load_config(overrides={"risk.min_notional": 25.0}).risk.min_notional == 25.0
    for bad in (0.0, -1.0):
        with pytest.raises(ValidationError, match="min_notional"):
            load_config(overrides={"risk.min_notional": bad})
    # a run stored before the field existed still validates (`report` rebuilds old runs)
    raw = load_config().model_dump(mode="json")
    del raw["risk"]["min_notional"]
    assert AppConfig.model_validate(raw).risk.min_notional == 10.0


def test_fraction_and_timeframe_rejected() -> None:
    with pytest.raises(ValidationError):
        load_config(overrides={"risk.daily_loss": 0.0})
    with pytest.raises(ValidationError):
        load_config(overrides={"exchange.decision_timeframe": "7m"})


def test_config_hash_stable_and_sensitive() -> None:
    base = config_hash(load_config())
    assert base == config_hash(load_config())
    assert len(base) == 16
    assert base != config_hash(load_config(overrides={"risk.risk_per_trade": 0.01}))


def test_order_steps_name_every_symbol_and_leave_older_config_hashes_unchanged() -> None:
    hash_before_qty_steps = "128cd0ef746fcece"
    assert config_hash(load_config()) == hash_before_qty_steps
    steps = {"BTC/USDT:USDT": 0.0001, "ETH/USDT:USDT": 0.001, "SOL/USDT:USDT": 0.01}
    stepped = load_config(overrides={"exchange.qty_steps": steps})
    assert config_hash(stepped) != config_hash(load_config())
    stored = json.loads(config_json(stepped)) | {"database_url": stepped.database_url}
    assert AppConfig.model_validate(stored) == stepped
    for wrong_symbols in ({"BTC/USDT:USDT": 0.0001}, {**steps, "DOGE/USDT:USDT": 1.0}):
        with pytest.raises(ValidationError, match="qty_steps must name every symbol"):
            load_config(overrides={"exchange.qty_steps": wrong_symbols})
    for wrong_step in (0.0, math.inf, math.nan):
        with pytest.raises(ValidationError):
            load_config(overrides={"exchange.qty_steps": {**steps, "BTC/USDT:USDT": wrong_step}})


def test_database_url_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db/x")
    assert load_config().database_url == "postgresql+psycopg://u:p@db/x"
    monkeypatch.setenv("DATABASE_URL", "")
    assert load_config().database_url == "sqlite:///data/regimebot.db"


def test_timeframe_minutes() -> None:
    assert [timeframe_minutes(t) for t in ("1m", "5m", "15m", "1h", "4h")] == [1, 5, 15, 60, 240]
    with pytest.raises(ValueError):
        timeframe_minutes("2h")


def _write(tmp_path: Path, mutate) -> Path:  # type: ignore[no-untyped-def]  # test helper
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text())
    mutate(raw)
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def test_unknown_playbook_key_and_strategy_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, lambda r: r["playbook"].update(bogus=r["playbook"]["range"])))
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, lambda r: r["playbook"]["range"].update(strategies=["x"])))


def test_non_positive_window_rejected() -> None:
    with pytest.raises(ValidationError):
        load_config(overrides={"features.atr_window": 0})


def test_percent_style_fractions_rejected() -> None:
    with pytest.raises(ValidationError):
        load_config(overrides={"strategies.breakout.min_target_pct": 5})
    with pytest.raises(ValidationError):
        load_config(overrides={"playbook.range.size_mult": 2.0})


def test_datetimes_normalised_to_utc_and_hash_equal() -> None:
    plus2 = load_config(overrides={"backtest.start": "2024-01-01T02:00:00+02:00"})
    zulu = load_config(overrides={"backtest.start": "2024-01-01T00:00:00Z"})
    assert plus2.backtest.start.utcoffset().total_seconds() == 0  # type: ignore[union-attr]  # aware
    assert config_hash(plus2) == config_hash(zulu)


def test_event_window_ordered_and_utc() -> None:
    ok = {"start": "2024-05-01T10:00:00+02:00", "end": "2024-05-01T12:00:00Z", "label": "fomc"}
    cfg = load_config(overrides={"regime.event_windows": [ok]})
    assert cfg.regime.event_windows[0].start.isoformat() == "2024-05-01T08:00:00+00:00"
    with pytest.raises(ValidationError, match="before end"):
        load_config(overrides={"regime.event_windows": [{**ok, "end": ok["start"]}]})


def test_config_json_and_hash_exclude_database_url() -> None:
    a = load_config(overrides={"database_url": "postgresql+psycopg://u:secret@db/x"})
    b = load_config()
    assert "database_url" not in config_json(a) and "secret" not in config_json(a)
    assert config_hash(a) == config_hash(b)


def test_empty_or_non_mapping_yaml_rejected(tmp_path: Path) -> None:
    for text in ("", "- a\n- b\n"):
        path = tmp_path / "bad.yaml"
        path.write_text(text)
        with pytest.raises(ValueError, match="bad.yaml"):
            load_config(path)


def test_order_sides_open_and_close_each_position_side() -> None:
    assert (entry_order_side(Side.LONG), exit_order_side(Side.LONG)) == (
        OrderSide.BUY,
        OrderSide.SELL,
    )
    assert (entry_order_side(Side.SHORT), exit_order_side(Side.SHORT)) == (
        OrderSide.SELL,
        OrderSide.BUY,
    )


def test_side_sign() -> None:
    assert side_sign(Side.LONG) == 1
    assert side_sign(Side.SHORT) == -1
    assert side_sign("long") == 1
    assert side_sign("short") == -1
    with pytest.raises(ValueError):
        side_sign("sideways")


def test_cost_bounds() -> None:
    load_config()  # default passes
    with pytest.raises(ValidationError, match="worst-case taker cost"):
        load_config(overrides={"costs.impact_bps_per_pct": 10.0})  # 1000 + 3 bps
    with pytest.raises(ValidationError):
        load_config(overrides={"costs.slippage_bps": 1001.0})


def test_with_overrides_copies_validates_and_keeps_original() -> None:
    cfg = load_config()
    new = with_overrides(cfg, {"risk.risk_per_trade": 0.01, "strategies.breakout.min_rr": 3.0})
    assert (new.risk.risk_per_trade, new.strategies.breakout.min_rr) == (0.01, 3.0)
    assert cfg.risk.risk_per_trade != 0.01
    assert config_json(with_overrides(cfg, {})) == config_json(cfg)
    with pytest.raises(ValueError, match="unknown config path"):
        with_overrides(cfg, {"risk.nope": 1})
    with pytest.raises(ValueError):
        with_overrides(cfg, {"risk.max_gross_leverage": 1.6})


def test_a_config_can_extend_another_and_change_only_some_keys(tmp_path: Path) -> None:
    child = tmp_path / "child.yaml"
    child.write_text(f"extends: {DEFAULT_CONFIG_PATH}\nrisk:\n  min_notional: 0.5\n")
    grandchild = tmp_path / "grandchild.yaml"
    grandchild.write_text("extends: child.yaml\nbacktest: {initial_equity: 100.0}\n")
    assert load_config(child) == load_config(overrides={"risk.min_notional": 0.5})
    assert load_config(grandchild) == load_config(
        overrides={"risk.min_notional": 0.5, "backtest.initial_equity": 100.0}
    )
    child.write_text(f"extends: {DEFAULT_CONFIG_PATH}\nrisk:\n  min_notionl: 0.5\n")
    with pytest.raises(ValidationError, match="min_notionl"):
        load_config(child)


def test_a_wallet100_session_differs_from_its_big_twin_only_in_money() -> None:
    folder = DEFAULT_CONFIG_PATH.parent
    paths = sorted(set(folder.glob("wallet100_*.yaml")) - {folder / "wallet100_candidate.yaml"})
    assert len(paths) == 7
    for path in paths:
        small = load_config(path)
        twin = load_config(path.with_name(yaml.safe_load(path.read_text())["extends"]))
        assert small.backtest.initial_equity == 106.95
        assert small == with_overrides(
            twin,
            {
                "database_url": f"sqlite:///data/paper_{path.stem}.db",
                "exchange.qty_steps": KRAKEN_STEPS,
                "risk.min_notional": 0.5,
                "backtest.initial_equity": 106.95,
            },
        )


def test_the_candidate_is_the_small_long_or_cash_session_with_bigger_positions() -> None:
    folder = DEFAULT_CONFIG_PATH.parent
    assert load_config(folder / "wallet100_candidate.yaml") == with_overrides(
        load_config(folder / "wallet100_trend_longflat.yaml"),
        {
            "database_url": "sqlite:///data/paper_wallet100_candidate.db",
            "strategies.daily_trend.target_vol": 0.15,
            "risk.max_gross_leverage": 1.0,
            "risk.max_drawdown": 0.20,
        },
    )


def test_the_start_script_lists_every_session_config() -> None:
    script = (DEFAULT_CONFIG_PATH.parents[1] / "scripts" / "paper_all.sh").read_text()
    listed = script.split('CONFIGS="')[1].split('"')[0].split()
    files = {p.stem for p in DEFAULT_CONFIG_PATH.parent.glob("*.yaml")}
    assert len(listed) == len(set(listed)) == 18
    assert set(listed) == {n for n in files if n.startswith(("kraken", "wallet100_"))}


def test_every_config_file_loads_and_each_kraken_session_has_its_own_database() -> None:
    paths = sorted((DEFAULT_CONFIG_PATH.parent).glob("*.yaml"))
    configs = {path.stem: load_config(path) for path in paths}
    assert len(configs) >= 12
    kraken = configs["kraken"]
    for name, cfg in configs.items():
        if name.startswith("kraken_"):  # sessions side by side: one SQLite file each
            assert cfg.database_url == f"sqlite:///data/paper_{name}.db"
        if name.startswith("kraken_") and cfg.strategies.daily_trend.enabled:
            assert (cfg.exchange, cfg.costs, cfg.risk) == (
                kraken.exchange,
                kraken.costs,
                kraken.risk,
            )
