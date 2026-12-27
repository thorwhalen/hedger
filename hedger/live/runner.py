"""Live runner — the application service that ticks once per cadence.

Single tick:
  1. fetch fresh bars (only the gap since last fetch)
  2. update the bar store
  3. run the active strategy(ies) on the latest window
  4. size signals -> decisions
  5. apply risk + tax middleware
  6. submit orders
  7. drain fills, update positions and stores
  8. log everything to the mall

This is *the* place to look when something goes wrong live.

Idempotency: the client_order_id includes both the runner's lifetime id and
the per-tick timestamp; a re-fired tick at the same wall-clock second produces
the same id, so the broker dedupes. Different ticks produce different ids, so
back-to-back ticks for the same symbol can both submit when needed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Iterator, Mapping

from hedger.base import (
    AssetClass,
    Bar,
    Broker,
    DataSource,
    Decision,
    Order,
    OrderType,
    Side,
    Sizer,
    Strategy,
    Symbol,
    utc_now,
)
from hedger.config import Config
from hedger.data.sources import make_source
from hedger.data.stores import (
    decision_to_dict,
    fill_to_dict,
    mall as default_mall,
    order_to_dict,
    positions_to_snapshot,
    signal_to_dict,
)
from hedger.execution.brokers import AlpacaBroker, is_partial_fill, make_broker
from hedger.execution.risk import default_risk_middleware
from hedger.execution.sizing import equal_weight_sizer, min_trade_notional
from hedger.notify import LogNotifier, Notifier, make_notifier
from hedger.strategies import get as get_strategy
from hedger.tax import get_policy
from hedger.util import get_logger

log = get_logger("hedger.live")


def _latest_fill_ts(mall: Mapping) -> "datetime | None":
    """Return the latest fill ts in mall["fills"] if any, else None."""
    from datetime import datetime as _dt

    try:
        store = mall["fills"]
    except (KeyError, TypeError):
        return None
    latest: _dt | None = None
    try:
        for v in store.values():
            ts_str = v.get("ts") if isinstance(v, dict) else None
            if not ts_str:
                continue
            try:
                ts = _dt.fromisoformat(ts_str)
            except ValueError:
                continue
            if latest is None or ts > latest:
                latest = ts
    except Exception:
        return None
    return latest


def _journalled_fill_ids(mall: Mapping) -> set[str]:
    """Return the ids of orders whose final fill is recorded in mall["fills"].

    A row journalled from a ``partial_fill`` event does not count: after a
    restart the order's completion must still be picked up.

    >>> _journalled_fill_ids({"fills": {("run", "a"): {"order_id": "a"}, ("r", "x"): {}}})
    {'a'}
    >>> _journalled_fill_ids({"fills": {("r", "p"): {"order_id": "p",
    ...                                              "meta": {"event": "partial_fill"}}}})
    set()
    >>> _journalled_fill_ids({})
    set()
    """
    try:
        return {
            str(v["order_id"])
            for v in mall["fills"].values()
            if isinstance(v, dict) and v.get("order_id") and not is_partial_fill(v)
        }
    except Exception:
        return set()


def _one_row_per_order(rows: Iterable) -> Iterator[dict]:
    """Yield one journalled fill row per ``order_id``, preferring a final row.

    A ``partial_fill`` row carries the qty filled so far; the order's final
    row carries the whole qty. When a restart journals both (under different
    run ids), the final row is the one that matches the broker's position,
    whichever was written first. An order with only partial rows yields its
    first one. Rows without an ``order_id`` are each kept as is.

    >>> rows = [{"order_id": "a", "qty": 0.1, "meta": {"event": "partial_fill"}},
    ...         {"order_id": "a", "qty": 1.0, "meta": {"event": "fill"}},
    ...         {"order_id": "b", "qty": 0.2, "meta": {"event": "partial_fill"}},
    ...         {"order_id": "b", "qty": 0.3, "meta": {"event": "partial_fill"}},
    ...         "not a row"]
    >>> [(r["order_id"], r["qty"]) for r in _one_row_per_order(rows)]
    [('a', 1.0), ('b', 0.2)]
    """
    chosen: dict = {}
    for i, v in enumerate(rows):
        if not isinstance(v, dict):
            continue
        key = v.get("order_id") or ("__no_order_id__", i)
        prev = chosen.get(key)
        if prev is None or (is_partial_fill(prev) and not is_partial_fill(v)):
            chosen[key] = v
    yield from chosen.values()


def _fill_qty_by_symbol(
    mall: Mapping, *, after: "datetime | None", until: datetime
) -> dict[str, float]:
    """Signed qty of journalled fills with ``after < ts <= until``, by symbol.

    Fills are deduped by ``order_id`` (a restart could journal one twice);
    see :func:`_one_row_per_order` for which row wins.
    ``after=None`` means no lower bound.

    >>> from datetime import datetime as dt
    >>> fills = {"fills": {
    ...     ("r1", "a"): {"order_id": "a", "symbol": "s", "side": "buy", "qty": 2.0,
    ...                   "ts": "2026-01-01T00:00:01+00:00"},
    ...     ("r2", "a"): {"order_id": "a", "symbol": "s", "side": "buy", "qty": 2.0,
    ...                   "ts": "2026-01-01T00:00:01+00:00"},
    ...     ("r1", "b"): {"order_id": "b", "symbol": "s", "side": "sell", "qty": 0.5,
    ...                   "ts": "2026-01-01T00:00:02+00:00"},
    ...     ("r1", "c"): {"order_id": "c", "symbol": "s", "side": "buy", "qty": 9.0,
    ...                   "ts": "2026-01-01T00:00:09+00:00"}}}
    >>> _fill_qty_by_symbol(fills, after=dt.fromisoformat("2026-01-01T00:00:00+00:00"),
    ...                     until=dt.fromisoformat("2026-01-01T00:00:05+00:00"))
    {'s': 1.5}
    """
    out: dict[str, float] = {}
    try:
        rows = list(mall["fills"].values())
    except Exception:
        return out
    for v in _one_row_per_order(rows):
        try:
            ts = datetime.fromisoformat(v["ts"])
            sign = 1.0 if v["side"] == "buy" else -1.0
            qty = sign * float(v["qty"])
        except (KeyError, TypeError, ValueError):
            continue
        if (after is not None and ts <= after) or ts > until:
            continue
        out[v["symbol"]] = out.get(v["symbol"], 0.0) + qty
    return out


@dataclass
class Runner:
    """Composable application service. All seams are constructor-injected."""

    config: Config
    strategy: Strategy
    broker: Broker
    source: DataSource
    sizer: Sizer = equal_weight_sizer
    mall: Mapping = field(default_factory=default_mall)
    notifier: Notifier = field(default_factory=LogNotifier)
    news_source: object | None = None  # AlpacaNews-like, lazy
    news_refresh_minutes: int = 60
    run_id: str = field(default_factory=lambda: utc_now().isoformat(timespec="seconds"))
    _nav_today_open: float | None = field(default=None, init=False)
    _alerted_drawdown: bool = field(default=False, init=False)
    _last_alert_day: str | None = field(default=None, init=False)
    _last_news_fetch: "datetime | None" = field(default=None, init=False)

    def reconcile(self, *, snapshot_label: str = "startup") -> dict:
        """Compare broker's authoritative positions to our last mall snapshot.

        Logs ``position_drift`` for every symbol whose qty differs by more than
        a small epsilon, persists a fresh snapshot to ``mall["positions"]``,
        and returns a small summary dict the caller can act on.

        This is intentionally read-only on positions — the broker is the
        source of truth, the mall is a journal. If a divergence shows up the
        right response is human investigation, not a silent overwrite.

        Journalled fills since the previous snapshot are netted out first, so
        the bot's own trades are not drift; each drift record carries the
        ``explained_qty`` (own fills) and the ``unexplained_qty`` residual.
        """
        # Taken before reading positions, at full precision: fills up to this
        # instant are in the broker's positions; later ones count next time.
        fills_as_of = utc_now()
        broker_positions = self.broker.positions()
        try:
            broker_nav = self.broker.nav()
        except Exception:
            broker_nav = None
        prev = self._last_snapshot()
        # First reconcile of a fresh journal is a baseline-establishment, not
        # a drift event — without a prior snapshot we have nothing to compare.
        drifts: list[dict] = []
        if prev is not None:
            prev_by_symbol: dict[str, dict] = {
                row["symbol"]: row for row in prev.get("positions", [])
            }
            eps = 1e-9
            prev_as_of = prev.get("fills_as_of") or prev.get("ts")
            explained = _fill_qty_by_symbol(
                self.mall,
                after=datetime.fromisoformat(prev_as_of) if prev_as_of else None,
                until=fills_as_of,
            )

            def _drift(sym_str: str, prev_qty: float, broker_qty: float) -> dict | None:
                own = explained.get(sym_str, 0.0)
                residual = broker_qty - (prev_qty + own)
                if abs(residual) <= eps:
                    return None
                return {
                    "symbol": sym_str,
                    "prev_qty": prev_qty,
                    "broker_qty": broker_qty,
                    "explained_qty": own,
                    "unexplained_qty": residual,
                }

            for sym, pos in broker_positions.items():
                prev_qty = float(prev_by_symbol.get(str(sym), {}).get("qty", 0.0))
                if d := _drift(str(sym), prev_qty, pos.qty):
                    drifts.append(d)
            # Also flag symbols the journal saw that the broker no longer reports.
            reported = {str(s) for s in broker_positions}
            for sym_str, prev_row in prev_by_symbol.items():
                if sym_str in reported or abs(float(prev_row.get("qty", 0.0))) <= eps:
                    continue
                if d := _drift(sym_str, float(prev_row["qty"]), 0.0):
                    drifts.append(d)
            for d in drifts:
                log.warning("position_drift", **d, label=snapshot_label)
            # Persist drifts to the mall so the brief / reflection cycle
            # has a non-log audit source. Each drift is one record.
            try:
                drift_store = self.mall["drifts"]
                drift_ts = utc_now().isoformat(timespec="seconds")
                for i, d in enumerate(drifts):
                    drift_store[(drift_ts, snapshot_label, str(i))] = {
                        **d,
                        "ts": drift_ts,
                        "label": snapshot_label,
                    }
            except (KeyError, TypeError):
                pass

        snap_ts = utc_now().isoformat(timespec="seconds")
        snapshot = positions_to_snapshot(broker_positions, nav=broker_nav, ts=snap_ts)
        snapshot["fills_as_of"] = fills_as_of.isoformat()
        try:
            self.mall["positions"][(snap_ts, snapshot_label)] = snapshot
        except (TypeError, KeyError):
            # If the mall doesn't have a positions slot (e.g. test mall), skip.
            pass

        return {
            "ts": snap_ts,
            "label": snapshot_label,
            "n_positions": len(broker_positions),
            "n_drifts": len(drifts),
            "drifts": drifts,
            "nav": broker_nav,
        }

    def _last_snapshot(self) -> dict | None:
        """Return the most recent positions snapshot from the mall, or None."""
        try:
            store = self.mall["positions"]
        except (KeyError, TypeError):
            return None
        try:
            keys = list(store)
        except Exception:
            return None
        if not keys:
            return None
        # Keys are (ts_iso, label) tuples; sort by ts.
        latest = max(keys, key=lambda k: k[0] if isinstance(k, tuple) else str(k))
        try:
            return store[latest]
        except KeyError:
            return None

    def refresh_news(self, symbols: list[Symbol]) -> int:
        """Best-effort: pull fresh news into mall["news"]. Returns # ingested.

        Skips if no news_source is configured or if last fetch was within
        ``news_refresh_minutes``. Idempotent: persisted by news id, and ids
        already in the store are skipped, so the overlapping 24h lookback
        neither re-appends rows to the jsonl file nor counts them again.
        """
        if self.news_source is None:
            return 0
        now = utc_now()
        if (
            self._last_news_fetch is not None
            and (now - self._last_news_fetch).total_seconds() < self.news_refresh_minutes * 60
        ):
            return 0
        tickers = [s.ticker for s in symbols if s.asset_class is not AssetClass.CRYPTO]
        if not tickers:
            return 0
        ingested = 0
        store = self.mall["news"]
        try:
            for i, item in enumerate(
                self.news_source.fetch(
                    tickers,
                    start=now - timedelta(hours=24),
                    limit=50,
                )
            ):
                key = (item.get("created_at") or now.isoformat(), str(item.get("id") or i))
                if key in store:
                    continue
                store[key] = item
                ingested += 1
        except Exception as e:
            log.warning("news_fetch_failed", error=f"{type(e).__name__}: {e}")
            return 0
        self._last_news_fetch = now
        return ingested

    def journal_fees(self) -> int:
        """Best-effort: copy new broker fee activities into mall["fees"].

        Observation only; nothing on the trading path reads the journal. Runs
        when the broker exposes ``fees()`` (Alpaca; PaperBroker fees are
        already on its fills) and the mall has a ``fees`` slot. Rows are keyed
        by activity id, so the overlapping lookback never journals one twice.
        A failed fetch is logged and returns 0 instead of failing the tick.
        """
        fetch = getattr(self.broker, "fees", None)
        if not callable(fetch) or "fees" not in self.mall:
            return 0
        store = self.mall["fees"]
        n = 0
        try:
            for rec in fetch():
                if rec["id"] in store:
                    continue
                store[rec["id"]] = rec
                n += 1
        except Exception as e:
            log.warning("fee_fetch_failed", error=f"{type(e).__name__}: {e}")
        return n

    def news_context(self, symbols: list[Symbol], *, hours: int = 24) -> dict:
        """Build the {symbol_str: [headlines]} mapping llm_news consumes."""
        try:
            news_store = self.mall["news"]
        except (KeyError, TypeError):
            return {}
        cutoff = utc_now() - timedelta(hours=hours)
        out: dict[str, list[str]] = {}
        sym_strs = {str(s): s for s in symbols}
        ticker_to_symstr: dict[str, str] = {s.ticker: str(s) for s in symbols}
        for v in news_store.values():
            try:
                created = datetime.fromisoformat(v["created_at"])
            except (KeyError, ValueError, TypeError):
                continue
            if created < cutoff:
                continue
            headline = v.get("headline") or ""
            if not headline:
                continue
            for t in v.get("symbols", []):
                # Map by raw ticker; the runner's universe converts to Symbol.
                sym_str = ticker_to_symstr.get(t)
                if sym_str:
                    out.setdefault(sym_str, []).append(headline)
        return out

    def universe(self) -> list[Symbol]:
        # Naive parse: 'AAPL' -> equity, 'BTC/USD' -> crypto. Override in config.
        out: list[Symbol] = []
        for t in self.config.universe:
            ac = AssetClass.CRYPTO if "/" in t else AssetClass.EQUITY
            out.append(Symbol(ticker=t, asset_class=ac))
        return out

    def fetch_window(self, symbol: Symbol, lookback_bars: int = 200) -> list[Bar]:
        """Return the most recent N bars for `symbol`, gap-filling from source.

        Reads cached bars from ``mall["bars"]`` first; only fetches the gap
        between the newest cached bar and now. This drops API usage from
        ``lookback_bars`` per tick to ``new_bars_since_last_tick`` after the
        first warm-up.
        """
        from hedger.data.stores import BarStore  # local import keeps top-level light

        end = utc_now()
        # Alpaca free-tier stock data has a ~15-minute delay; pull back a hair.
        if symbol.asset_class is not AssetClass.CRYPTO and self.source.name == "alpaca":
            end -= timedelta(minutes=20)
        delta = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 60 * 24}.get(
            self.config.timeframe, 60
        )
        full_start = end - timedelta(minutes=delta * (lookback_bars + 5))

        store = self.mall.get("bars") if isinstance(self.mall, Mapping) else None
        cached: list[Bar] = []
        if isinstance(store, BarStore):
            cached = store.read_bars(symbol, self.config.timeframe, start=full_start, end=end)

        # If cache covers the whole window with a recent-enough tail, return it.
        if cached:
            last_ts = cached[-1].ts
            # Need to pull only bars newer than the last cached one. Add one
            # bar's worth of overlap to be safe against partial-bar caching.
            fetch_start = last_ts - timedelta(minutes=delta)
            if fetch_start >= end:
                return cached
        else:
            fetch_start = full_start

        new_bars = list(
            self.source.bars(
                symbol,
                start=fetch_start,
                end=end,
                timeframe=self.config.timeframe,
            )
        )
        if new_bars and isinstance(store, BarStore):
            try:
                store.write_bars(new_bars, timeframe=self.config.timeframe)
            except Exception as e:
                log.warning(
                    "bar_cache_write_failed", symbol=str(symbol), error=f"{type(e).__name__}: {e}"
                )

        # Merge cached + new, dedup by ts.
        if not cached:
            return new_bars
        seen: dict = {}
        for b in cached + new_bars:
            seen[b.ts] = b
        merged = [seen[k] for k in sorted(seen)]
        return merged

    def _journal_fetch_failure(self, symbol: Symbol, error: Exception, *, tick_ts: str) -> None:
        """Best-effort: record a failed bar fetch in ``mall["fetch_failures"]``.

        A failed fetch makes the strategy skip the symbol for that tick, so the
        brief counts these rows. Observation only: nothing on the trading path
        reads them, and a missing slot or failed write never fails the tick.
        """
        try:
            self.mall["fetch_failures"][(tick_ts, str(symbol))] = {
                "ts": tick_ts,
                "symbol": str(symbol),
                "error": f"{type(error).__name__}: {error}",
            }
        except Exception as e:
            log.warning("fetch_failure_journal_failed", error=f"{type(e).__name__}: {e}")

    def pending_qty(self) -> dict[Symbol, float]:
        """Signed quantity per symbol still working at the broker (buys +, sells -).

        Brokers without an ``open_orders()`` method (it is not part of the
        ``Broker`` protocol) report nothing pending. A failed lookup also reports
        nothing pending, with a warning: the broker rejects a duplicate sell anyway.
        """
        lookup = getattr(self.broker, "open_orders", None)
        if lookup is None:
            return {}
        try:
            orders = list(lookup())
        except Exception as e:
            log.warning("open_orders_failed", error=f"{type(e).__name__}: {e}")
            return {}
        pending: dict[Symbol, float] = {}
        for o in orders:
            signed = o.qty if o.side is Side.BUY else -o.qty
            pending[o.symbol] = pending.get(o.symbol, 0.0) + signed
        return pending

    def tick(self) -> dict:
        """Run one full pipeline iteration. Returns a small summary dict."""
        tick_ts = utc_now().isoformat(timespec="seconds")
        symbols = self.universe()

        # Optionally skip equity work outside market hours when using Alpaca.
        market_open = True
        if isinstance(self.broker, AlpacaBroker):
            market_open = self.broker.is_market_open()

        bars: dict[Symbol, list[Bar]] = {}
        for s in symbols:
            try:
                bars[s] = self.fetch_window(s)
            except Exception as e:
                log.warning("fetch_failed", symbol=str(s), error=str(e))
                self._journal_fetch_failure(s, e, tick_ts=tick_ts)
                bars[s] = []

        # 1. Strategy
        # Refresh news (cheap and idempotent if news_source is set), build
        # context. llm_news consumes context['news']; other strategies ignore.
        n_news_ingested = self.refresh_news(symbols)
        context = {"news": self.news_context(symbols), "tick_ts": tick_ts}
        try:
            signals = list(self.strategy(bars, context=context))
        except TypeError:
            # Strategy doesn't accept context kwarg — backward-compat fallback.
            signals = list(self.strategy(bars))
        for s in signals:
            self.mall["signals"][(s.strategy, str(s.symbol), s.ts.isoformat())] = signal_to_dict(s)

        # 2. Sizing
        positions = self.broker.positions()
        nav = self.broker.nav()
        decisions = list(self.sizer(signals, positions=positions, nav=nav))

        # Track today's opening NAV for drawdown calculation.
        today = utc_now().date().isoformat()
        if self._last_alert_day != today:
            self._nav_today_open = nav
            self._alerted_drawdown = False
            self._last_alert_day = today
        nav_today_open_value = self._nav_today_open or nav

        # 3. Risk + Tax middleware
        risk_mw = default_risk_middleware(
            self.config.risk,
            nav_today_open=lambda: nav_today_open_value,
            nav_now=self.broker.nav,
        )
        tax_policy = get_policy(self.config.tax_policy)
        approved: list[Decision] = []
        n_vetoes = 0
        for d in decisions:
            d2 = risk_mw(d)
            if d2 is None:
                n_vetoes += 1
                self.notifier.notify(
                    "warning",
                    "risk middleware veto",
                    symbol=str(d.symbol),
                    target_weight=d.target_weight,
                    rationale=d.rationale,
                )
                continue
            d3 = tax_policy(d2, positions=positions, history={})
            if d3 is None:
                n_vetoes += 1
                self.notifier.notify(
                    "warning",
                    "tax policy veto",
                    symbol=str(d.symbol),
                    target_weight=d.target_weight,
                    policy=getattr(tax_policy, "name", "?"),
                )
                continue
            approved.append(d3)
            self.mall["decisions"][(self.run_id, str(d3.symbol), d3.ts.isoformat())] = (
                decision_to_dict(d3)
            )

        # 4. Convert to orders and submit
        last_close = {s: (bars[s][-1].close if bars[s] else 0.0) for s in symbols}
        pending = self.pending_qty()
        n_submitted = 0
        n_skipped_market_closed = 0
        for d in approved:
            px = last_close.get(d.symbol, 0.0)
            if px <= 0:
                continue
            target_notional = d.target_weight * nav
            current = positions.get(d.symbol)
            # Open orders count as already-held: recomputing them is how an
            # unfilled sell got resubmitted on the next tick.
            current_qty = (current.qty if current else 0.0) + pending.get(d.symbol, 0.0)
            current_notional = current_qty * px
            qty = (target_notional - current_notional) / px
            if abs(qty * px) < min_trade_notional(nav):  # ignore dust trades
                continue
            if not market_open and d.symbol.asset_class is not AssetClass.CRYPTO:
                n_skipped_market_closed += 1
                log.info(
                    "skip_equity_outside_hours", symbol=str(d.symbol), qty=qty, run_id=self.run_id
                )
                continue
            client_order_id = f"{self.run_id}:{tick_ts}:{d.symbol}"
            order = Order(
                symbol=d.symbol,
                side=Side.BUY if qty > 0 else Side.SELL,
                qty=abs(qty),
                order_type=OrderType.MARKET,
                client_order_id=client_order_id,
            )
            try:
                order_id = self.broker.submit(order)
            except Exception as e:
                # Common cause: duplicate client_order_id on retry; safe to swallow.
                log.warning("submit_failed", symbol=str(d.symbol), error=f"{type(e).__name__}: {e}")
                continue
            self.mall["orders"][(self.run_id, client_order_id)] = order_to_dict(order)
            log.info(
                "order_submitted",
                id=order_id,
                symbol=str(d.symbol),
                side=order.side.value,
                qty=order.qty,
            )
            n_submitted += 1

        # 5. Drain fills
        n_fills = 0
        for f in self.broker.fills():
            self.mall["fills"][(self.run_id, f.order_id)] = fill_to_dict(f)
            n_fills += 1
        n_fees = self.journal_fees()

        nav_after = self.broker.nav()

        # Drawdown alert: notify once per day when intraday loss crosses the
        # configured threshold. The risk-middleware circuit-breaker is a
        # harder gate; this alert is an *earlier* warning shot for humans.
        if nav_today_open_value > 0 and not self._alerted_drawdown:
            loss_pct = (nav_today_open_value - nav_after) / nav_today_open_value
            threshold = self.config.notify.drawdown_alert_pct
            if loss_pct >= threshold:
                self._alerted_drawdown = True
                self.notifier.notify(
                    "warning",
                    "intraday drawdown alert",
                    loss_pct=round(loss_pct, 4),
                    threshold=threshold,
                    nav_open=nav_today_open_value,
                    nav_now=nav_after,
                )

        # Per-tick positions snapshot (silent on success, logs drift if any).
        try:
            self.reconcile(snapshot_label=f"tick:{tick_ts}")
        except Exception as e:
            log.warning("tick_reconcile_failed", error=f"{type(e).__name__}: {e}")

        return {
            "ts": utc_now().isoformat(),
            "tick_ts": tick_ts,
            "market_open": market_open,
            "n_signals": len(signals),
            "n_decisions": len(approved),
            "n_vetoes": n_vetoes,
            "n_orders_submitted": n_submitted,
            "n_skipped_market_closed": n_skipped_market_closed,
            "n_fills": n_fills,
            "n_fees": n_fees,
            "nav_before": nav,
            "nav_after": nav_after,
        }


def make_runner(cfg: Config | None = None, *, strategy_name: str = "sma_crossover") -> Runner:
    """Factory wiring config -> runner. The single place broker/source live."""
    cfg = cfg or Config()
    source = make_source(cfg.data.primary)
    broker = make_broker(cfg.broker.name)
    strat = get_strategy(strategy_name)
    try:
        notifier = make_notifier(cfg.notify.kind)
    except Exception as e:
        log.warning("notifier_unavailable", spec=cfg.notify.kind, error=f"{type(e).__name__}: {e}")
        notifier = LogNotifier()
    # News source — best effort; not all setups have alpaca creds, and not
    # all strategies need news. Failures are silent; llm_news degrades to
    # "no opinion" rather than erroring.
    news_source = None
    try:
        from hedger.data.sources import AlpacaNews

        news_source = AlpacaNews()
    except Exception as e:
        log.info("news_source_unavailable", error=f"{type(e).__name__}: {e}")
    runner = Runner(
        config=cfg,
        strategy=strat,
        broker=broker,
        source=source,
        notifier=notifier,
        news_source=news_source,
    )
    # Best-effort: if we're talking to Alpaca, kick off the fill stream so we
    # don't have to poll. Polling is the fallback in fills().
    if isinstance(broker, AlpacaBroker):

        def _on_stream_event(event_name, ctx):
            level = "warning" if event_name == "died" else "info"
            try:
                runner.notifier.notify(level, f"alpaca fill stream: {event_name}", **ctx)
            except Exception:
                pass

        try:
            broker.start_fill_stream(on_stream_event=_on_stream_event)
        except Exception as e:
            log.info("fill_stream_unavailable", error=f"{type(e).__name__}: {e}")
        # Seed the polling watermark from the mall so a process restart
        # doesn't re-emit every fill from the last 24h, and mark journalled
        # fills as seen so the poll's 1s overlap doesn't re-journal the last one.
        try:
            seed = _latest_fill_ts(runner.mall)
            if seed is not None:
                broker.seed_fill_watermark(seed, seen_order_ids=_journalled_fill_ids(runner.mall))
        except Exception as e:
            log.info("fill_watermark_seed_failed", error=f"{type(e).__name__}: {e}")
    # Snapshot + reconcile against any prior journal — surfaces drift that
    # accumulated while the runner wasn't ticking (e.g. process restart,
    # manual broker activity).
    try:
        runner.reconcile(snapshot_label="startup")
    except Exception as e:
        log.warning("startup_reconcile_failed", error=f"{type(e).__name__}: {e}")
    return runner


__all__ = ["Runner", "make_runner"]
