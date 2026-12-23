"""Smoke test of the backtest engine with synthetic prices."""

from datetime import datetime, timedelta, timezone

from hedger.backtest import backtest_simple
from hedger.base import AssetClass, Bar, Symbol
from hedger.strategies import get
from hedger.strategies.sma_crossover import sma_crossover  # noqa: F401  (registers)


def _synth_bars(n: int = 120) -> list[Bar]:
    sym = Symbol("FAKE", AssetClass.EQUITY)
    bars = []
    px = 100.0
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        # gentle uptrend with noise the SMAs can latch onto
        trend = i * 0.1
        wiggle = (1 if i % 7 < 4 else -1) * 0.5
        c = 100.0 + trend + wiggle
        bars.append(Bar(
            symbol=sym, ts=t0 + timedelta(days=i),
            open=c - 0.1, high=c + 0.2, low=c - 0.3, close=c, volume=10_000,
        ))
    return bars


def test_backtest_runs_and_reports_nav():
    sym = Symbol("FAKE", AssetClass.EQUITY)
    bars = {sym: _synth_bars(120)}
    res = backtest_simple(get("sma_crossover"), bars, fee_bps=2, slippage_bps=1)
    summary = res.summary()
    assert "final_nav" in summary
    assert summary["final_nav"] > 0
    # We don't assert profitability — just that the engine runs end-to-end.


def test_backtest_skips_dust_rebalances_like_live():
    """Small drift around the 10% target is not traded, as in the live runner.

    Before the shared ``min_trade_notional`` threshold, the backtest re-traded
    every cent of drift, so its trade count overstated what paper would do.
    """
    sym = Symbol("FAKE", AssetClass.EQUITY)
    bars = {sym: _synth_bars(120)}
    strat = get("sma_crossover")
    every_drift = backtest_simple(strat, bars, fee_bps=2, slippage_bps=1, min_trade=lambda nav: 0.0)
    like_live = backtest_simple(strat, bars, fee_bps=2, slippage_bps=1)
    n_all, n_live = len(every_drift.trades), len(like_live.trades)
    assert n_live >= 1  # the entry is still taken
    assert n_live < n_all  # sub-threshold rebalances are skipped


def test_backtest_fee_can_depend_on_the_symbol():
    """A per-symbol fee charges crypto and spares equities (Alpaca's schedule)."""
    from dataclasses import replace

    from hedger.execution.brokers import alpaca_fee_bps

    eq = Symbol("FAKE", AssetClass.EQUITY)
    cr = Symbol("FAKE/USD", AssetClass.CRYPTO)
    eq_bars = _synth_bars(120)
    bars = {eq: eq_bars, cr: [replace(b, symbol=cr) for b in eq_bars]}
    strat = get("sma_crossover")
    trades = backtest_simple(strat, bars, fee_bps=alpaca_fee_bps).trades
    assert len(trades) > 0
    by_sym = trades.groupby("symbol")["fee"].sum()
    assert by_sym[str(eq)] == 0.0
    assert by_sym[str(cr)] > 0.0
    flat = backtest_simple(strat, bars).trades.groupby("symbol")["fee"].sum()
    assert flat[str(eq)] > 0.0  # the default flat 5 bps is unchanged


def test_cli_backtest_charges_the_configured_brokers_fees(monkeypatch, tmp_path):
    """``hedger backtest`` prices trades with the configured broker's schedule.

    With ``alpaca:paper`` configured the crypto pair pays Alpaca's 0.25% and
    ``--fees=5`` restores the old flat rate, so the runs end on different NAVs.
    """
    import json

    from hedger import tools

    crypto = Symbol("FAKE/USD", AssetClass.CRYPTO)
    bars = [replace_symbol(b, crypto) for b in _synth_bars(120)]

    class _Src:
        def bars(self, sym, **kw):
            return iter(bars)

    monkeypatch.setattr(tools, "make_source", lambda spec: _Src())
    cfg = tmp_path / "config.toml"
    cfg.write_text('[broker]\nname = "alpaca:paper"\n')
    common = dict(symbols="FAKE/USD", source="test", config=str(cfg))
    by_broker = json.loads(tools.backtest(**common))
    flat = json.loads(tools.backtest(**common, fees="5"))
    zero = json.loads(tools.backtest(**common, fees="0"))
    assert min(r["n_trades"] for r in (by_broker, flat, zero)) >= 1
    assert by_broker["final_nav"] < flat["final_nav"] < zero["final_nav"]


def test_cli_backtest_min_trade_frac_widens_the_rebalance_band(monkeypatch, tmp_path):
    """``--min-trade-frac`` skips rebalances below that fraction of NAV.

    A wide band trades strictly less than the live default, and the default
    matches passing the live runner's own ``nav_frac`` explicitly.
    """
    import json

    from hedger import tools

    crypto = Symbol("FAKE/USD", AssetClass.CRYPTO)
    bars = [replace_symbol(b, crypto) for b in _synth_bars(120)]

    class _Src:
        def bars(self, sym, **kw):
            return iter(bars)

    monkeypatch.setattr(tools, "make_source", lambda spec: _Src())
    cfg = tmp_path / "config.toml"
    cfg.write_text('[broker]\nname = "alpaca:paper"\n')
    common = dict(symbols="FAKE/USD", source="test", config=str(cfg))
    default = json.loads(tools.backtest(**common))
    live = json.loads(tools.backtest(**common, min_trade_frac=0.0005))
    none = json.loads(tools.backtest(**common, min_trade_frac=0.0))
    wide = json.loads(tools.backtest(**common, min_trade_frac=0.05))
    assert default == live
    assert wide["n_trades"] < none["n_trades"]


def replace_symbol(bar: Bar, sym: Symbol) -> Bar:
    from dataclasses import replace

    return replace(bar, symbol=sym)
