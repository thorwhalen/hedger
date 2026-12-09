"""Tests for the daily reflection brief."""

from __future__ import annotations

import tempfile
from datetime import datetime, timedelta, timezone

from hedger.data.stores import mall, positions_to_snapshot
from hedger.base import AssetClass, Position, Symbol
from hedger.reflection.monitor import daily_brief, write_brief


def _now_iso(offset_h: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=offset_h)).isoformat()


def _populate(m):
    m["signals"][("sma_crossover", "default:SPY", _now_iso(1))] = {
        "ts": _now_iso(1), "score": 1.0, "strategy": "sma_crossover",
        "symbol": "default:SPY",
    }
    m["signals"][("sma_crossover", "default:QQQ", _now_iso(1))] = {
        "ts": _now_iso(1), "score": 0.0, "strategy": "sma_crossover",
        "symbol": "default:QQQ",
    }
    m["signals"][("llm_news", "default:SPY", _now_iso(1))] = {
        "ts": _now_iso(1), "score": 0.5, "strategy": "llm_news",
        "symbol": "default:SPY",
    }
    m["decisions"][("run-1", "default:SPY", _now_iso(0.5))] = {
        "ts": _now_iso(0.5), "symbol": "default:SPY", "target_weight": 0.05,
        "rationale": "test",
    }
    m["orders"][("run-1", "cid-spy")] = {
        "symbol": "default:SPY", "side": "buy", "qty": 10.0,
        "client_order_id": "cid-spy",
    }
    m["orders"][("run-1", "cid-msft-stuck")] = {
        "symbol": "default:MSFT", "side": "buy", "qty": 5.0,
        "client_order_id": "cid-msft-stuck",
    }
    m["fills"][("run-1", "broker-id-1")] = {
        "ts": _now_iso(0.4), "order_id": "broker-id-1", "symbol": "default:SPY",
        "side": "buy", "qty": 10.0, "price": 500.0, "fee": 0.0, "venue": "alpaca",
    }
    m["news"][(_now_iso(2), "n1")] = {
        "id": "n1", "headline": "Markets rally", "summary": "",
        "symbols": ["SPY"], "created_at": _now_iso(2), "url": None, "author": None,
    }
    sym = Symbol("SPY", AssetClass.EQUITY)
    snap = positions_to_snapshot(
        {sym: Position(symbol=sym, qty=10, avg_price=500)},
        nav=100_000.0,
        ts=_now_iso(0),
    )
    m["positions"][(_now_iso(0), "tick:t0")] = snap


def test_brief_counts_and_per_strategy():
    m = mall(tempfile.mkdtemp())
    _populate(m)
    b = daily_brief(m)
    assert b["counts"]["signals"] == 3
    assert b["counts"]["decisions"] == 1
    assert b["counts"]["orders"] == 2
    assert b["counts"]["fills"] == 1
    assert b["counts"]["news"] == 1
    assert b["signals_by_strategy"]["sma_crossover"] == 2
    assert b["signals_by_strategy"]["llm_news"] == 1


def test_brief_per_symbol_rollup():
    m = mall(tempfile.mkdtemp())
    _populate(m)
    b = daily_brief(m)
    spy = b["by_symbol"]["default:SPY"]
    assert spy["signals"] == 2
    assert spy["fills"] == 1
    assert spy["buy_qty"] == 10.0
    assert spy["notional_traded"] == 5000.0


def test_brief_flags_unfilled_orders():
    """An order whose symbol+side has no fill in the window should be flagged."""
    m = mall(tempfile.mkdtemp())
    _populate(m)
    b = daily_brief(m)
    flagged = {u["client_order_id"] for u in b["unfilled_orders"]}
    assert "cid-msft-stuck" in flagged  # MSFT order with no MSFT fill
    assert "cid-spy" not in flagged     # SPY order is matched by SPY fill


def test_brief_includes_latest_positions_snapshot():
    m = mall(tempfile.mkdtemp())
    _populate(m)
    b = daily_brief(m)
    assert b["latest_nav"] == 100_000.0
    assert b["latest_positions"][0]["symbol"] == "default:SPY"


def test_brief_flags_negative_cost_basis():
    m = mall(tempfile.mkdtemp())
    _populate(m)
    spy = Symbol("SPY", AssetClass.EQUITY)
    btc = Symbol("BTC/USD", AssetClass.CRYPTO)
    later = _now_iso(-0.1)  # newer than _populate's snapshot
    m["positions"][(later, "tick:t1")] = positions_to_snapshot(
        {
            spy: Position(symbol=spy, qty=10, avg_price=500),
            btc: Position(symbol=btc, qty=0.16, avg_price=-467_932.0),
        },
        nav=100_000.0,
        ts=later,
    )
    b = daily_brief(m)
    assert [p["symbol"] for p in b["suspect_cost_basis"]] == [str(btc)]
    assert b["suspect_cost_basis"][0]["avg_price"] == -467_932.0


def test_brief_handles_empty_mall_safely():
    m = mall(tempfile.mkdtemp())
    b = daily_brief(m)
    assert b["counts"]["signals"] == 0
    assert b["by_symbol"] == {}
    assert b["unfilled_orders"] == []
    assert b["latest_positions"] == []
    assert b["suspect_cost_basis"] == []


def test_brief_includes_position_drifts():
    m = mall(tempfile.mkdtemp())
    _populate(m)
    # Persist a synthetic drift in the window.
    m["drifts"][(_now_iso(0), "tick:t1", "0")] = {
        "symbol": "default:SPY", "prev_qty": 10.0, "broker_qty": 11.0,
        "ts": _now_iso(0), "label": "tick:t1",
    }
    b = daily_brief(m)
    assert len(b["position_drifts"]) == 1
    assert b["position_drifts"][0]["symbol"] == "default:SPY"


def test_write_brief_round_trip():
    import json
    m = mall(tempfile.mkdtemp())
    _populate(m)
    out = write_brief(m, out_dir=tempfile.mkdtemp())
    assert out.exists()
    payload = json.loads(out.read_text())
    assert payload["counts"]["signals"] == 3


def test_brief_windows_orders_by_tick_in_client_order_id():
    """Orders from long ago are neither counted nor listed as unfilled."""
    m = mall(tempfile.mkdtemp())
    run = "2026-05-07T18:00:57+00:00"
    old_cid = f"{run}:2026-05-07T19:00:57+00:00:default:QQQ"
    m["orders"][(run, old_cid)] = {
        "symbol": "default:QQQ", "side": "buy", "qty": 14.0, "client_order_id": old_cid,
    }
    new_cid = f"{run}:{_now_iso(2)}:default:QQQ"
    m["orders"][(run, new_cid)] = {
        "symbol": "default:QQQ", "side": "sell", "qty": 1.0, "client_order_id": new_cid,
    }
    b = daily_brief(m)
    assert b["counts"]["orders"] == 1
    assert [o["client_order_id"] for o in b["unfilled_orders"]] == [new_cid]


def test_brief_counts_a_twice_journalled_fill_once():
    """A fill re-journalled under a restart's run id is one fill, not two."""
    m = mall(tempfile.mkdtemp())
    row = {
        "ts": _now_iso(1), "order_id": "broker-id-1", "symbol": "default:BTC/USD",
        "side": "buy", "qty": 0.01, "price": 80_000.0, "fee": 0.0, "venue": "alpaca",
    }
    m["fills"][("run-1", "broker-id-1")] = row
    m["fills"][("run-2", "broker-id-1")] = row
    b = daily_brief(m)
    assert b["counts"]["fills"] == 1
    assert b["by_symbol"]["default:BTC/USD"]["fills"] == 1
    assert b["approx_realized_cash_change"] == -800.0


def test_brief_labels_in_kind_crypto_fee_drift_and_sums_fees():
    """A BTC-buy residual of exactly the 0.25% fee is labelled, not flagged.

    Shape of every drift on 2026-11-22: a buy, then a residual of -0.25%.
    """
    m = mall(tempfile.mkdtemp())
    m["drifts"][(_now_iso(2), "tick:fee", "0")] = {
        "symbol": "default:BTC/USD", "prev_qty": 0.1, "broker_qty": 0.109975,
        "explained_qty": 0.01, "unexplained_qty": -2.5e-05,
        "ts": _now_iso(2), "label": "tick:fee",
    }
    m["drifts"][(_now_iso(1), "tick:real", "0")] = {
        "symbol": "default:SPY", "prev_qty": 10.0, "broker_qty": 11.0,
        "explained_qty": 0.0, "unexplained_qty": 1.0,
        "ts": _now_iso(1), "label": "tick:real",
    }
    m["fees"]["a1"] = {"id": "a1", "ts": _now_iso(1), "symbol": "default:BTC/USD",
                       "qty": -3e-05, "usd": -1.8}
    m["fees"]["a2"] = {"id": "a2", "ts": _now_iso(1), "symbol": None, "qty": 0.0, "usd": -0.01}
    m["fees"]["old"] = {"id": "old", "ts": _now_iso(48), "symbol": None, "qty": 0.0, "usd": -9.0}
    b = daily_brief(m)
    causes = {d["symbol"]: d["cause"] for d in b["position_drifts"]}
    assert causes == {"default:BTC/USD": "in_kind_fee", "default:SPY": "unexplained"}
    assert b["n_unexplained_drifts"] == 1
    assert b["fees"] == {"n": 2, "usd": -1.81, "asset_qty": {"default:BTC/USD": -3e-05}}


def test_brief_lists_recent_reflections_and_counts_failed():
    """A rolled-back cycle shows up in the next brief, with its summary tail."""
    m = mall(tempfile.mkdtemp())
    m["reflections"][("2026-11-22", "session")] = {
        "ts": "2026-11-22T22:09:14+00:00", "tag": "reflect-a", "returncode": 0,
        "summary_tail": "legacy pass, no status field",
    }
    m["reflections"][("2026-11-25", "session")] = {
        "ts": "2026-11-25T22:06:42+00:00", "status": "ok", "tag": "reflect-b",
        "returncode": 0, "cost_usd": 1.0, "cost_over_cap": False,
    }
    m["reflections"][("2026-11-29", "session")] = {
        "ts": "2026-11-29T22:30:00+00:00", "status": "rolled_back", "tag": "reflect-c",
        "returncode": 1, "cost_usd": 2.0, "cost_over_cap": True,
        "summary_tail": "x" * 1000 + "pytest failed",
    }
    b = daily_brief(m, n_reflections=2)
    assert [r["tag"] for r in b["recent_reflections"]] == ["reflect-b", "reflect-c"]
    assert b["n_failed_reflections"] == 1
    failed = b["recent_reflections"][-1]
    assert failed["summary_tail"].endswith("pytest failed")
    assert len(failed["summary_tail"]) <= 300
    assert "summary_tail" not in b["recent_reflections"][0]
    # A legacy row without status counts as a pass.
    assert daily_brief(m, n_reflections=3)["recent_reflections"][0]["status"] == "ok"


def test_brief_without_reflections_slot_is_empty():
    b = daily_brief({})
    assert b["recent_reflections"] == [] and b["n_failed_reflections"] == 0


def test_brief_lists_bar_hours_per_symbol():
    """An overnight equity bar shows up as its UTC hour; a symbol without
    signals in the window has no ``bar_hours_utc``."""
    m = mall(tempfile.mkdtemp())
    end = datetime(2026, 12, 9, 22, tzinfo=timezone.utc)
    for h in (3, 14, 15):
        ts = end.replace(hour=h).isoformat()
        m["signals"][("sma_crossover", "default:SPY", ts)] = {
            "ts": ts, "score": 0.0, "strategy": "sma_crossover", "symbol": "default:SPY",
        }
    m["fills"][("run-1", "b1")] = {
        "ts": end.replace(hour=15).isoformat(), "order_id": "b1", "symbol": "default:QQQ",
        "side": "buy", "qty": 1.0, "price": 600.0, "fee": 0.0, "venue": "alpaca",
    }
    b = daily_brief(m, day=end)
    assert b["by_symbol"]["default:SPY"]["bar_hours_utc"] == [3, 14, 15]
    assert "bar_hours_utc" not in b["by_symbol"]["default:QQQ"]
