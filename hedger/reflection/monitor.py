"""Reflection monitor: read the mall, summarise the day, save a brief.

The brief is what gets handed to Claude Code as context for the overnight
reflection session. Keep it small (~few KB) so the agent has a clean view.

Design contract (do not break without updating REFLECT_PROMPT in the
orchestrator and the reflection-cycle skill):

  {
    "window": {"start": iso, "end": iso},
    "counts": {"signals": int, "decisions": int, "fills": int,
               "orders": int, "news": int},   # all windowed; fills
                                              # deduped by order_id
    "signals_by_strategy": {strategy_name: count},
    "by_symbol": {
        "SYM": {"signals": int, "fills": int, "buy_qty": float,
                "sell_qty": float, "notional_traded": float,
                "bar_hours_utc": [int]}    # hours of the scored bars
                                           # (absent when no signal)
    },
    "approx_realized_cash_change": float,
    "unfilled_orders":  [{...}],   # in-window orders with no fill in window
    "position_drifts":  [{...}],   # recent reconciliation drifts, each
                                   # with "cause": "in_kind_fee" | "unexplained"
    "n_unexplained_drifts": int,   # drifts NOT explained by the crypto fee
    "fees": {"n": int, "usd": float, "asset_qty": {sym: float}},  # journalled
                                   # fee activities in window (posted late)
    "fetch_failures": {"SYM": {"n": int, "last_ts": iso, "last_error": str}},
                                   # ticks whose bar fetch failed, so the
                                   # strategy skipped the symbol ({} = none)
    "recent_reflections": [{...}], # last N sessions (not windowed), oldest
                                   # first; summary_tail only when not "ok"
    "n_failed_reflections": int,   # of those, how many are not "ok"
    "latest_positions": [...],     # last positions snapshot, if any
    "suspect_cost_basis": [{...}], # held positions whose avg_price <= 0
                                   # (broker cost-basis artefact; P&L unusable)
    "fills_sample":     [...],
    "decisions_sample": [...],
    "recent_news":      [...]
  }
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping


def _coerce_ts(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _in_window(record_ts: str | None, start: datetime, end: datetime) -> bool:
    if not record_ts:
        return False
    ts = _coerce_ts(record_ts)
    return bool(ts and start <= ts <= end)


_ISO_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?")


def _order_tick_ts(order: Mapping) -> str | None:
    """Return the tick timestamp embedded in an order's ``client_order_id``.

    The runner builds ids as ``f"{run_id}:{tick_ts}:{symbol}"``, where both
    ``run_id`` and ``tick_ts`` are ISO timestamps, so the tick is the *last*
    ISO timestamp in the id. Returns ``None`` when the id carries none.

    >>> _order_tick_ts({"client_order_id":
    ...     "2026-10-24T06:34:50+00:00:2026-11-01T00:34:53+00:00:default:BTC/USD"})
    '2026-11-01T00:34:53+00:00'
    >>> _order_tick_ts({"client_order_id": "cid-spy"}) is None
    True
    """
    found = _ISO_TS.findall(str(order.get("client_order_id") or ""))
    return found[-1] if found else None


def _order_in_window(order: Mapping, start: datetime, end: datetime) -> bool:
    """True when the order was submitted in ``[start, end]``.

    Orders whose submit time cannot be read are kept (fail-open), so an
    unusual id never hides an order from the brief.

    >>> s, e = datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 11, 2, tzinfo=timezone.utc)
    >>> _order_in_window({"client_order_id": "r:2026-05-07T19:00:57+00:00:default:SPY"}, s, e)
    False
    >>> _order_in_window({"client_order_id": "r:2026-11-01T17:34:53+00:00:default:SPY"}, s, e)
    True
    >>> _order_in_window({"client_order_id": "cid-spy"}, s, e)
    True
    """
    ts = _order_tick_ts(order)
    return ts is None or _in_window(ts, start, end)


def _dedupe_by_order_id(fills: list[dict]) -> list[dict]:
    """Keep the first journalled row per broker ``order_id``.

    Restarts before 2026-10-25 journalled some fills twice under a new run
    id; counting both inflates fill counts, notional and cash change.

    >>> _dedupe_by_order_id([{"order_id": "a"}, {"order_id": "a"}, {"order_id": "b"}, {}])
    [{'order_id': 'a'}, {'order_id': 'b'}, {}]
    """
    seen: set = set()
    out = []
    for f in fills:
        oid = f.get("order_id")
        if oid is not None:
            if oid in seen:
                continue
            seen.add(oid)
        out.append(f)
    return out


ALPACA_CRYPTO_FEE_RATE = 0.0025  # taker fee Alpaca takes in the asset on crypto buys
FEE_RATE_REL_TOL = 0.05  # how close the implied rate must be to count as the fee


def _label_drift(
    drift: Mapping, *, fee_rate: float = ALPACA_CRYPTO_FEE_RATE, rel_tol: float = FEE_RATE_REL_TOL
) -> dict:
    """Return a copy of a drift row labelled with its likely ``cause``.

    Alpaca takes its crypto fee *in the asset* on buys, so after every BTC buy
    the position is ``explained_qty * (1 - fee_rate)`` and ``reconcile`` logs a
    small negative residual. The fee activity (``CFEE``) is posted days later,
    if at all, so it cannot be matched on the day. Instead the residual is
    compared with the fee rate: ``cause`` is ``"in_kind_fee"`` when
    ``-unexplained / explained`` is within ``rel_tol`` of ``fee_rate``, else
    ``"unexplained"``. ``implied_fee_rate`` is added whenever it is defined.

    >>> d = _label_drift({"explained_qty": 0.01, "unexplained_qty": -2.5e-05})
    >>> d["cause"], round(d["implied_fee_rate"], 5)
    ('in_kind_fee', 0.0025)
    >>> _label_drift({"explained_qty": 0.01, "unexplained_qty": -0.001})["cause"]
    'unexplained'
    >>> _label_drift({"prev_qty": 10.0, "broker_qty": 11.0})["cause"]
    'unexplained'
    """
    out = dict(drift)
    explained = float(drift.get("explained_qty") or 0.0)
    unexplained = drift.get("unexplained_qty")
    out["cause"] = "unexplained"
    if explained > 0 and unexplained is not None and float(unexplained) < 0:
        implied = -float(unexplained) / explained
        out["implied_fee_rate"] = implied
        if abs(implied - fee_rate) <= rel_tol * fee_rate:
            out["cause"] = "in_kind_fee"
    return out


def _fee_summary(fees: list[dict]) -> dict:
    """Total the journalled fee activities of a window.

    ``usd`` is the signed USD sum (negative = paid); ``asset_qty`` sums
    in-kind fees by symbol. Note Alpaca posts ``CFEE`` activities late, so
    this lags the drift labels by up to several days.

    >>> _fee_summary([{"usd": -0.5, "symbol": "default:BTC/USD", "qty": -1e-05},
    ...               {"usd": -0.01, "symbol": None, "qty": 0.0}])
    {'n': 2, 'usd': -0.51, 'asset_qty': {'default:BTC/USD': -1e-05}}
    """
    asset_qty: dict[str, float] = {}
    for f in fees:
        if f.get("symbol") and f.get("qty"):
            asset_qty[f["symbol"]] = asset_qty.get(f["symbol"], 0.0) + float(f["qty"])
    usd = round(sum((float(f.get("usd") or 0.0) for f in fees), 0.0), 4)
    return {"n": len(fees), "usd": usd, "asset_qty": asset_qty}


FETCH_ERROR_CHARS = 200  # how much of a failed fetch's error message to keep


def _fetch_failure_summary(rows: list[dict], *, error_chars: int = FETCH_ERROR_CHARS) -> dict:
    """Count failed bar fetches per symbol, with the latest one's time and error.

    >>> _fetch_failure_summary([
    ...     {"symbol": "default:BTC/USD", "ts": "2026-12-27T10:37:32+00:00", "error": "B"},
    ...     {"symbol": "default:BTC/USD", "ts": "2026-12-27T02:37:32+00:00", "error": "A"}])
    {'default:BTC/USD': {'n': 2, 'last_ts': '2026-12-27T10:37:32+00:00', 'last_error': 'B'}}
    >>> _fetch_failure_summary([])
    {}
    """
    out: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: r["ts"]):
        d = out.setdefault(r["symbol"], {"n": 0})
        d["n"] += 1
        d["last_ts"] = r["ts"]
        d["last_error"] = str(r.get("error") or "")[:error_chars]
    return out


REFLECTION_TAIL_CHARS = 300  # how much of a failed session's summary to keep


def _recent_reflections(
    rows: list[dict], *, n: int, tail_chars: int = REFLECTION_TAIL_CHARS
) -> list[dict]:
    """Return the last ``n`` reflection sessions, oldest first, in short form.

    Not windowed: cycles run every few days, so the last ones are what tell
    the next session whether its predecessor's work was kept. Rows written
    before 2026-11-11 have no ``status``; only passing sessions were recorded
    then, so a missing status reads as ``"ok"``. ``summary_tail`` is kept
    (truncated) only for non-``ok`` rows, where it is the only clue.

    >>> rows = [{"ts": "2026-11-25T22:06", "tag": "b", "returncode": 0},
    ...         {"ts": "2026-11-29T22:30", "tag": "c", "status": "rolled_back",
    ...          "returncode": 1, "summary_tail": "pytest failed: 2 errors"},
    ...         {"ts": "2026-11-22T22:09", "tag": "a", "status": "ok"}]
    >>> [(r["tag"], r["status"]) for r in _recent_reflections(rows, n=2)]
    [('b', 'ok'), ('c', 'rolled_back')]
    >>> _recent_reflections(rows, n=1)[0]["summary_tail"]
    'pytest failed: 2 errors'
    >>> "summary_tail" in _recent_reflections(rows, n=2)[0]
    False
    """
    keep = ("ts", "tag", "status", "returncode", "cost_usd", "cost_over_cap")
    latest = sorted(rows, key=lambda r: str(r.get("ts") or ""))[-n:] if n > 0 else []
    out = []
    for r in latest:
        short = {k: r.get(k) for k in keep}
        short["status"] = r.get("status") or "ok"
        if short["status"] != "ok" and r.get("summary_tail"):
            short["summary_tail"] = str(r["summary_tail"])[-tail_chars:]
        out.append(short)
    return out


def _suspect_cost_basis(positions: list[dict]) -> list[dict]:
    """Return the held positions whose ``avg_price`` cannot be a cost basis.

    A long or short position bought at a positive price has ``avg_price > 0``.
    Alpaca paper can report ``0.0`` (a position opened under another symbol
    form) or a negative basis (after a partial sell of such a position, the
    proceeds are subtracted from a zero basis). Nothing on the trading path
    reads ``avg_price``, but any per-position P&L built on it is wrong, so the
    brief names these instead of leaving the reader to spot the sign.
    Flat positions (``qty == 0``) and rows without an ``avg_price`` are skipped.

    >>> _suspect_cost_basis([
    ...     {"symbol": "default:BTC/USD", "qty": 0.16, "avg_price": -467932.0},
    ...     {"symbol": "default:SPY", "qty": 13.3, "avg_price": 751.3},
    ...     {"symbol": "default:ETH/USD", "qty": 0.0, "avg_price": -5.0},
    ...     {"symbol": "default:QQQ", "qty": 2.0, "avg_price": 0.0}])
    [{'symbol': 'default:BTC/USD', 'qty': 0.16, 'avg_price': -467932.0}, {'symbol': 'default:QQQ', 'qty': 2.0, 'avg_price': 0.0}]
    """
    out = []
    for p in positions:
        qty, avg = p.get("qty"), p.get("avg_price")
        if qty and avg is not None and float(avg) <= 0.0:
            out.append({"symbol": p.get("symbol"), "qty": qty, "avg_price": avg})
    return out


def _bar_hours_utc(signals: list[dict]) -> dict[str, list[int]]:
    """Return, per symbol, the sorted UTC hours of the bars it was scored on.

    The data feed decides which hours an equity trades: until 2026-12-04
    Alpaca's default feed gave SPY/QQQ bars at 09:00-00:00 UTC only, and from
    2026-12-07 it adds the overnight session (02:00-08:00 UTC). Such a change
    shifts what a bar-count lookback means, so the brief shows the hours.
    A signal's ``ts`` is its bar's ``ts``; unparsable ones are skipped.

    >>> _bar_hours_utc([
    ...     {"symbol": "default:SPY", "ts": "2026-12-09T14:00:00+00:00"},
    ...     {"symbol": "default:SPY", "ts": "2026-12-09T03:00:00+00:00"},
    ...     {"symbol": "default:SPY", "ts": "2026-12-08T14:00:00+00:00"},
    ...     {"symbol": "default:QQQ", "ts": "not a time"}])
    {'default:SPY': [3, 14]}
    """
    hours: dict[str, set[int]] = {}
    for s in signals:
        ts = _coerce_ts(s.get("ts") or "")
        if ts is not None:
            hours.setdefault(s["symbol"], set()).add(ts.astimezone(timezone.utc).hour)
    return {sym: sorted(h) for sym, h in hours.items()}


def _safe_values(mall: Mapping, slot: str):
    """Return mall[slot].values() or () if the slot is missing/unreadable."""
    try:
        return list(mall[slot].values())
    except (KeyError, TypeError, AttributeError):
        return []


def _safe_items(mall: Mapping, slot: str):
    try:
        return list(mall[slot].items())
    except (KeyError, TypeError, AttributeError):
        return []


def daily_brief(
    mall: Mapping,
    *,
    day: datetime | None = None,
    fee_rate: float = ALPACA_CRYPTO_FEE_RATE,
    fee_rate_rel_tol: float = FEE_RATE_REL_TOL,
    n_reflections: int = 5,
) -> dict:
    """Compute a human-readable brief of the last 24h of activity.

    The agent uses this to decide what to investigate; the schema is
    intentionally minimal and stable so prompts don't break on changes.
    ``fee_rate`` / ``fee_rate_rel_tol`` drive the drift ``cause`` labels
    (see :func:`_label_drift`). ``n_reflections`` is how many of the latest
    reflection sessions to list (see :func:`_recent_reflections`).
    """
    end = day or datetime.now(tz=timezone.utc)
    start = end - timedelta(hours=24)

    signals = [v for v in _safe_values(mall, "signals") if _in_window(v.get("ts"), start, end)]
    decisions = [v for v in _safe_values(mall, "decisions") if _in_window(v.get("ts"), start, end)]
    # Orders have no top-level ts; their submit tick is in the client_order_id.
    orders = [v for v in _safe_values(mall, "orders") if _order_in_window(v, start, end)]
    fills = _dedupe_by_order_id(
        [v for v in _safe_values(mall, "fills") if _in_window(v.get("ts"), start, end)]
    )
    news = [v for v in _safe_values(mall, "news") if _in_window(v.get("created_at"), start, end)]

    # Realised cash change (rough: doesn't track lots).
    realized = 0.0
    by_sym: dict[str, list[dict]] = {}
    for f in fills:
        by_sym.setdefault(f["symbol"], []).append(f)
    for sym, fs in by_sym.items():
        fs = sorted(fs, key=lambda x: x["ts"])
        for f in fs:
            sign = 1 if f["side"] == "buy" else -1
            realized -= sign * f["qty"] * f["price"]
            realized -= f["fee"]

    by_strategy: dict[str, int] = {}
    for s in signals:
        by_strategy[s["strategy"]] = by_strategy.get(s["strategy"], 0) + 1

    # Per-symbol activity rollup.
    by_symbol_stats: dict[str, dict] = {}
    for s in signals:
        d = by_symbol_stats.setdefault(s["symbol"], _empty_symbol_stats())
        d["signals"] += 1
    for sym, hours in _bar_hours_utc(signals).items():
        by_symbol_stats[sym]["bar_hours_utc"] = hours
    for fl in fills:
        d = by_symbol_stats.setdefault(fl["symbol"], _empty_symbol_stats())
        d["fills"] += 1
        notional = float(fl["qty"]) * float(fl["price"])
        d["notional_traded"] += notional
        if fl["side"] == "buy":
            d["buy_qty"] += float(fl["qty"])
        else:
            d["sell_qty"] += float(fl["qty"])

    # Unfilled-order anomaly: orders we logged but never saw a fill for.
    # We match by client_order_id substring against fill.order_id (Alpaca
    # exposes a different broker id from our client_order_id; stale-fill
    # detection here is a heuristic, not a guarantee).
    fill_order_ids: set[str] = {f["order_id"] for f in fills}
    fill_symbols_recent: set[tuple[str, str]] = {(f["symbol"], f["side"]) for f in fills}
    unfilled: list[dict] = []
    for ord_dict in orders:
        # Orders are keyed by (run_id, client_order_id); the value is the
        # serialised Order dict. We only flag unfilled where:
        # (a) the order was submitted in our window (filtered above), and
        # (b) we have no fill for the same symbol+side within the window.
        if (ord_dict["symbol"], ord_dict["side"]) not in fill_symbols_recent:
            unfilled.append(
                {
                    "symbol": ord_dict["symbol"],
                    "side": ord_dict["side"],
                    "qty": ord_dict.get("qty"),
                    "client_order_id": ord_dict.get("client_order_id"),
                }
            )

    # Recent reconciliation drift events (from mall["drifts"]).
    position_drifts: list[dict] = [
        _label_drift(v, fee_rate=fee_rate, rel_tol=fee_rate_rel_tol)
        for v in _safe_values(mall, "drifts")
        if isinstance(v, dict) and _in_window(v.get("ts"), start, end)
    ]
    fees = [
        v
        for v in _safe_values(mall, "fees")
        if isinstance(v, dict) and _in_window(v.get("ts"), start, end)
    ]
    fetch_failures = [
        v
        for v in _safe_values(mall, "fetch_failures")
        if isinstance(v, dict) and _in_window(v.get("ts"), start, end)
    ]
    latest_snapshot = _latest_positions_snapshot(mall)
    latest_positions = (latest_snapshot or {}).get("positions", [])
    reflections = _recent_reflections(
        [v for v in _safe_values(mall, "reflections") if isinstance(v, dict)], n=n_reflections
    )

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "counts": {
            "signals": len(signals),
            "decisions": len(decisions),
            "orders": len(orders),
            "fills": len(fills),
            "news": len(news),
        },
        "signals_by_strategy": by_strategy,
        "by_symbol": by_symbol_stats,
        "approx_realized_cash_change": round(realized, 4),
        "unfilled_orders": unfilled[:20],
        "position_drifts": position_drifts[:20],
        "n_unexplained_drifts": sum(d["cause"] == "unexplained" for d in position_drifts),
        "fees": _fee_summary(fees),
        "fetch_failures": _fetch_failure_summary(fetch_failures),
        "recent_reflections": reflections,
        "n_failed_reflections": sum(r["status"] != "ok" for r in reflections),
        "latest_positions": latest_positions,
        "suspect_cost_basis": _suspect_cost_basis(latest_positions),
        "latest_nav": (latest_snapshot or {}).get("nav"),
        "fills_sample": fills[:20],
        "decisions_sample": decisions[:20],
        "recent_news": [
            {
                "headline": n.get("headline", ""),
                "symbols": n.get("symbols", []),
                "created_at": n.get("created_at"),
            }
            for n in news[:20]
        ],
    }


def _empty_symbol_stats() -> dict:
    return {"signals": 0, "fills": 0, "buy_qty": 0.0, "sell_qty": 0.0, "notional_traded": 0.0}


def _latest_positions_snapshot(mall: Mapping) -> dict | None:
    try:
        store = mall["positions"]
    except (KeyError, TypeError):
        return None
    keys = []
    try:
        keys = list(store)
    except Exception:
        return None
    if not keys:
        return None
    latest = max(keys, key=lambda k: k[0] if isinstance(k, tuple) else str(k))
    try:
        return store[latest]
    except KeyError:
        return None


def write_brief(mall: Mapping, *, out_dir: str | Path | None = None) -> Path:
    """Write today's brief to disk and return the path.

    Default ``out_dir`` is the user's hedger state directory under ``briefs/``.
    Override by passing an explicit path or via ``HEDGER_STATE_DIR``.
    """
    if out_dir is None:
        from hedger._paths import state_dir

        out_dir = state_dir() / "briefs"
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    brief = daily_brief(mall)
    out = p / f"brief-{datetime.now(tz=timezone.utc).date().isoformat()}.json"
    out.write_text(json.dumps(brief, indent=2, default=str))
    return out


__all__ = ["daily_brief", "write_brief"]
