"""Brokers — same protocol, different homes for the orders.

Two implementations ship:

* :class:`PaperBroker` — fast, deterministic, in-memory. Used by the
  backtester and as a development sandbox; **not** the recommended live
  broker even for paper trading (use ``alpaca:paper`` for that, since it
  exercises the full broker round-trip).

* :class:`AlpacaBroker` — thin wrapper around ``alpaca-py``. Same code path
  for paper and live (toggle with ``paper=True/False``).
"""

from __future__ import annotations

import os
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Optional

from hedger.base import (
    AssetClass,
    Broker,
    Fill,
    Order,
    OrderType,
    Position,
    Side,
    Symbol,
    TimeInForce,
    utc_now,
)
from hedger.util import get_logger


# ---------------------------------------------------------------------------
# PaperBroker — fast, deterministic, fee-aware. Use for backtest AND paper.
# ---------------------------------------------------------------------------


def alpaca_fee_bps(symbol: Symbol, *, crypto_bps: float = 25.0, other_bps: float = 0.0) -> float:
    """Alpaca's per-side fee in basis points for ``symbol``.

    Alpaca charges equities and ETFs no commission, and crypto pairs a fee
    (0.25% at the lowest volume tier, paid in kind on buys). Pass it as a
    :class:`PaperBroker` ``fee_bps`` so a backtest pays what the paper
    account pays.

    >>> alpaca_fee_bps(Symbol('BTC/USD', AssetClass.CRYPTO))
    25.0
    >>> alpaca_fee_bps(Symbol('SPY', AssetClass.EQUITY))
    0.0
    """
    return crypto_bps if symbol.asset_class is AssetClass.CRYPTO else other_bps


DEFAULT_FEE_BPS = 5.0  # PaperBroker's flat default, for venues with no schedule


def fee_schedule(
    spec: str | float, *, default_bps: float = DEFAULT_FEE_BPS
) -> float | Callable[[Symbol], float]:
    """Resolve a fee spec to a ``fee_bps`` value for :class:`PaperBroker`.

    ``spec`` is a broker name as in ``config.toml`` (any ``alpaca`` or
    ``alpaca:*`` name gives :func:`alpaca_fee_bps`), a number of basis
    points (or its string form), or any other broker name, which gets the
    flat ``default_bps``.

    >>> fee_schedule('alpaca:paper') is alpaca_fee_bps
    True
    >>> fee_schedule('12.5'), fee_schedule(3), fee_schedule('paper')
    (12.5, 3.0, 5.0)
    """
    if isinstance(spec, (int, float)):
        return float(spec)
    s = spec.strip()
    if s.split(":", 1)[0].lower() == "alpaca":
        return alpaca_fee_bps
    try:
        return float(s)
    except ValueError:
        return default_bps


@dataclass
class PaperBroker:
    """In-memory broker that fills market orders against a price oracle.

    `price_fn(symbol) -> float` injects a price source so the same code runs
    in backtest (price = bar close) and live paper (price = latest quote).

    `fee_bps` is either one rate for every symbol or a function of the
    symbol (e.g. :func:`alpaca_fee_bps`).

    >>> b = PaperBroker(fee_bps=alpaca_fee_bps, slippage_bps=0.0, price_fn=lambda s: 100.0)
    >>> _ = b.submit(Order(Symbol('BTC/USD', AssetClass.CRYPTO), Side.BUY, 1.0))
    >>> _ = b.submit(Order(Symbol('SPY', AssetClass.EQUITY), Side.BUY, 1.0))
    >>> [f.fee for f in b.fills()]
    [0.25, 0.0]
    """

    name: str = "paper"
    starting_cash: float = 100_000.0
    fee_bps: float | Callable[[Symbol], float] = 5.0  # 0.05% per side, tune to your venue
    slippage_bps: float = 2.0  # 0.02% adverse move on market orders

    cash: float = field(init=False)
    _positions: dict[Symbol, Position] = field(default_factory=dict, init=False)
    _fills: deque[Fill] = field(default_factory=deque, init=False)
    _open_orders: dict[str, Order] = field(default_factory=dict, init=False)
    price_fn: Callable[[Symbol], float] = field(default=lambda s: 0.0)

    def __post_init__(self):
        self.cash = self.starting_cash

    def submit(self, order: Order) -> str:
        order_id = order.client_order_id or f"paper-{uuid.uuid4().hex[:12]}"
        # Only market orders are auto-filled; limit/stop are queued.
        if order.order_type is OrderType.MARKET:
            self._execute(order_id, order)
        else:
            self._open_orders[order_id] = order
        return order_id

    def _execute(self, order_id: str, order: Order) -> None:
        px = self.price_fn(order.symbol)
        if not px:
            raise RuntimeError(f"PaperBroker has no price for {order.symbol}")
        slip = px * self.slippage_bps / 10_000
        fill_px = px + slip if order.side is Side.BUY else px - slip
        bps = self.fee_bps(order.symbol) if callable(self.fee_bps) else self.fee_bps
        fee = abs(order.qty) * fill_px * bps / 10_000
        notional = order.qty * fill_px
        self.cash -= notional + fee if order.side is Side.BUY else -notional + fee  # noqa: E501
        # equivalent: cash -= signed_notional + fee
        pos = self._positions.setdefault(order.symbol, Position(symbol=order.symbol))
        fill = Fill(
            order_id=order_id,
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            price=fill_px,
            fee=fee,
            ts=utc_now(),
            venue=self.name,
            meta={"slippage_bps": self.slippage_bps},
        )
        pos.apply(fill)
        self._fills.append(fill)

    def cancel(self, order_id: str) -> None:
        self._open_orders.pop(order_id, None)

    def open_orders(self) -> list[Order]:
        """Queued (limit/stop) orders not yet filled."""
        return list(self._open_orders.values())

    def fills(self) -> Iterable[Fill]:
        while self._fills:
            yield self._fills.popleft()

    def positions(self) -> Mapping[Symbol, Position]:
        return dict(self._positions)

    def nav(self) -> float:
        equity = sum(
            p.qty * (self.price_fn(p.symbol) or p.avg_price) for p in self._positions.values()
        )
        return self.cash + equity


# ---------------------------------------------------------------------------
# AlpacaBroker — thin wrapper around alpaca-py
# ---------------------------------------------------------------------------

# Crypto-only TIFs allowed by Alpaca.
_CRYPTO_TIFS = {TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}


def _alpaca_to_asset_class(raw: str) -> AssetClass:
    """Map Alpaca's asset_class string to our enum (best-effort)."""
    raw = (raw or "").lower()
    if "crypto" in raw:
        return AssetClass.CRYPTO
    if "option" in raw:
        return AssetClass.OPTION
    return AssetClass.EQUITY


_log = get_logger("hedger.brokers")

# Quote currencies Alpaca uses for crypto pairs. Checked in this order so the
# longer stablecoin quotes win over the plain "USD" suffix they end with.
_CRYPTO_QUOTE_CURRENCIES: tuple[str, ...] = ("USDT", "USDC", "USD", "BTC")


def normalize_crypto_ticker(ticker: str) -> str:
    """Return a crypto ticker in hedger's canonical ``BASE/QUOTE`` pair form.

    Alpaca is inconsistent about crypto symbols: orders, fills and bars use
    the pair form (``BTC/USD``) while ``get_all_positions()`` returns the
    concatenated form (``BTCUSD``). hedger's universe, bar cache and
    decisions all use the pair form, so a position keyed ``BTCUSD`` never
    matched the ``BTC/USD`` decision and the runner believed it held nothing.
    That is how the bot bought 10% of NAV in BTC every hour on 2026-05-09
    until buying power ran out. Already-normalised tickers and tickers with
    an unknown quote currency pass through unchanged.

    >>> normalize_crypto_ticker("BTCUSD")
    'BTC/USD'
    >>> normalize_crypto_ticker("ETHUSDT")
    'ETH/USDT'
    >>> normalize_crypto_ticker("BTC/USD")
    'BTC/USD'
    >>> normalize_crypto_ticker("SPY")
    'SPY'
    """
    if "/" in ticker:
        return ticker
    for quote in _CRYPTO_QUOTE_CURRENCIES:
        if ticker.endswith(quote) and len(ticker) > len(quote):
            return f"{ticker[: -len(quote)]}/{quote}"
    return ticker


def _symbol_from_alpaca(raw_symbol: str, raw_asset_class: str) -> Symbol:
    """Build a hedger :class:`Symbol` from Alpaca's ``symbol`` + ``asset_class``.

    Crypto tickers are normalised with :func:`normalize_crypto_ticker` so the
    broker's positions and fills use the same key as the runner's universe;
    everything else passes through untouched.

    >>> str(_symbol_from_alpaca("BTCUSD", "crypto"))
    'default:BTC/USD'
    >>> str(_symbol_from_alpaca("SPY", "us_equity"))
    'default:SPY'
    """
    asset_class = _alpaca_to_asset_class(raw_asset_class)
    ticker = raw_symbol
    if asset_class is AssetClass.CRYPTO:
        ticker = normalize_crypto_ticker(raw_symbol)
        if "/" not in ticker:
            # An unknown quote currency (e.g. BTCEUR) would silently reintroduce
            # the position/decision symbol mismatch normalisation exists to prevent.
            _log.warning(
                "unknown_crypto_quote_currency",
                symbol=raw_symbol,
                known_quotes=_CRYPTO_QUOTE_CURRENCIES,
            )
    return Symbol(ticker=ticker, asset_class=asset_class)


def is_partial_fill(fill: "Fill | Mapping[str, Any]") -> bool:
    """True when a Fill (or its journalled dict) came from a ``partial_fill`` event.

    Streamed fills carry the order's *cumulative* filled qty at event time, so
    a partial one is a snapshot that the order's later ``fill`` event
    supersedes. Dedupe must not treat the order as done on a partial.

    >>> is_partial_fill({"order_id": "a", "meta": {"event": "partial_fill"}})
    True
    >>> is_partial_fill({"order_id": "a", "meta": {"event": "fill"}})
    False
    >>> is_partial_fill({"order_id": "a"})  # polled closed orders have no event
    False
    """
    meta = fill.get("meta") if isinstance(fill, Mapping) else getattr(fill, "meta", None)
    return isinstance(meta, Mapping) and meta.get("event") == "partial_fill"


_FEE_ACTIVITY_TYPES = ("CFEE", "FEE")  # crypto pair fee; regulatory (CAT/REG/TAF)


def fee_record_from_activity(activity: Mapping[str, Any]) -> dict:
    """Normalise one Alpaca fee account activity into a journal row.

    Alpaca does not put fees on orders. A crypto buy pays its 0.25% in the
    asset (``qty < 0``, ``net_amount == 0``); a crypto sell, and equity
    regulatory fees, pay in USD (``net_amount < 0``, no ``qty``). Activities
    carry no ``order_id``, so rows are journalled by activity ``id``, not
    attached to fills. ``usd`` is the fee's signed USD value either way.

    >>> r = fee_record_from_activity({"id": "a1", "activity_type": "CFEE",
    ...     "created_at": "2026-11-02T17:35:00Z", "symbol": "BTCUSD",
    ...     "qty": "-0.000002", "price": "77000", "net_amount": "0"})
    >>> r["symbol"], r["qty"], round(r["usd"], 3)
    ('default:BTC/USD', -2e-06, -0.154)
    >>> r = fee_record_from_activity({"id": "a2", "activity_type": "FEE",
    ...     "activity_sub_type": "CAT", "net_amount": "-0.01"})
    >>> r["symbol"], r["qty"], r["usd"], r["sub_type"]
    (None, 0.0, -0.01, 'CAT')
    """
    raw_symbol = activity.get("symbol")
    qty = float(activity.get("qty") or 0.0)
    price = float(activity.get("price") or 0.0)
    net = float(activity.get("net_amount") or 0.0)
    asset_class = "crypto" if activity.get("activity_type") == "CFEE" else ""
    return {
        "id": str(activity["id"]),
        "activity_type": activity.get("activity_type"),
        "sub_type": activity.get("activity_sub_type"),
        "ts": activity.get("created_at") or activity.get("date"),
        "symbol": str(_symbol_from_alpaca(raw_symbol, asset_class)) if raw_symbol else None,
        "qty": qty,
        "price": price,
        "net_amount": net,
        "usd": net if net else qty * price,
        "description": activity.get("description"),
    }


@dataclass
class AlpacaBroker:
    """Live or paper Alpaca via the official SDK.

    Pass ``paper=True`` (default) to hit the paper endpoint. Same code is used
    for live trading by flipping the flag and providing live keys.

    Fractional shares are supported transparently — ``Order.qty`` may be a
    non-integer for fractionable assets (Alpaca currently fractionalises most
    US stocks/ETFs and crypto).

    To enable real-time fills, call :meth:`start_fill_stream` after
    construction; otherwise :meth:`fills` polls ``GetOrdersRequest`` for
    recently-filled orders. Polling works for paper trading where market
    orders fill near-instantly; live trading should prefer the stream so
    partial fills are not missed.
    """

    name: str = "alpaca"
    paper: bool = True
    api_key: str | None = None
    secret: str | None = None

    _client: object = field(init=False, default=None)
    _seen_fills: set[str] = field(default_factory=set, init=False)
    _fill_watermark: Optional[datetime] = field(default=None, init=False)
    _streamed_fills: deque[Fill] = field(default_factory=deque, init=False)
    _stream_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _stream_thread: Optional[threading.Thread] = field(default=None, init=False)
    _stream_obj: object = field(default=None, init=False)
    _stream_stopping: bool = field(default=False, init=False)
    _stream_restart_count: int = field(default=0, init=False)

    def __post_init__(self):
        try:
            from alpaca.trading.client import TradingClient
        except ImportError as e:
            raise ImportError("`pip install alpaca-py` for AlpacaBroker.") from e
        key = self.api_key or os.environ.get("ALPACA_API_KEY")
        sec = self.secret or os.environ.get("ALPACA_SECRET_KEY")
        if not (key and sec):
            raise RuntimeError("AlpacaBroker needs ALPACA_API_KEY and ALPACA_SECRET_KEY.")
        self.api_key = key
        self.secret = sec
        self._client = TradingClient(key, sec, paper=self.paper)

    # -- order submission -----------------------------------------------------

    def submit(self, order: Order) -> str:
        """Submit an order. Returns the broker order id (string).

        Crypto venues only accept ``gtc``/``ioc``/``fok`` time-in-force; if the
        caller passes ``DAY`` for a crypto order, we silently coerce to
        ``GTC`` rather than failing — this is the canonical Alpaca workaround
        and matches the documented gotcha.
        """
        from alpaca.trading.enums import OrderSide, TimeInForce as AlpacaTif
        from alpaca.trading.requests import LimitOrderRequest, MarketOrderRequest

        side = OrderSide.BUY if order.side is Side.BUY else OrderSide.SELL
        tif_value = order.time_in_force
        is_crypto = order.symbol.asset_class is AssetClass.CRYPTO or "/" in order.symbol.ticker
        if is_crypto and tif_value not in _CRYPTO_TIFS:
            tif_value = TimeInForce.GTC
        tif = AlpacaTif(tif_value.value)

        # Allow callers to pass dollar notional via order.meta['notional'] for
        # fractional dollar-sized orders. Otherwise qty wins.
        notional = (order.meta or {}).get("notional")
        common = {
            "symbol": order.symbol.ticker,
            "side": side,
            "time_in_force": tif,
            "client_order_id": order.client_order_id,
        }
        if order.order_type is OrderType.MARKET:
            if notional:
                req = MarketOrderRequest(notional=float(notional), **common)
            else:
                req = MarketOrderRequest(qty=order.qty, **common)
        else:
            req = LimitOrderRequest(
                qty=order.qty,
                limit_price=order.limit_price,
                **common,
            )
        resp = self._client.submit_order(req)
        return str(resp.id)

    def cancel(self, order_id: str) -> None:
        self._client.cancel_order_by_id(order_id)

    def open_orders(self) -> list[Order]:
        """Orders accepted by the broker but not yet fully filled.

        ``qty`` is the *remaining* quantity, so the runner can treat each as a
        pending position change instead of recomputing the same trade.
        """
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        req = GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=200)
        out: list[Order] = []
        for o in self._client.get_orders(filter=req):
            # Only market orders: that is all the runner submits. A resting limit or
            # stop (e.g. a protective stop placed by hand) is not a pending change to
            # what the bot holds, and counting it would make the bot trade more.
            if not str(getattr(o, "order_type", "")).lower().endswith("market"):
                continue
            remaining = float(o.qty or 0.0) - float(getattr(o, "filled_qty", 0) or 0.0)
            if remaining <= 0:
                continue
            out.append(
                Order(
                    symbol=_symbol_from_alpaca(o.symbol, getattr(o, "asset_class", "")),
                    side=Side.BUY if str(o.side).lower().endswith("buy") else Side.SELL,
                    qty=remaining,
                    client_order_id=getattr(o, "client_order_id", None),
                )
            )
        return out

    # -- fill reconciliation --------------------------------------------------

    def fills(self) -> Iterable[Fill]:
        """Yield fills observed since the last call.

        Drains the streaming queue first (if a stream was started), then polls
        ``GetOrdersRequest(after=watermark)`` for anything missed. The
        watermark advances to the most recent ``filled_at`` we've seen, so
        steady-state polls are O(new fills) rather than O(200). Both paths
        dedupe via :attr:`_seen_fills` so calling repeatedly is safe.

        On a fresh broker (no watermark yet) the first poll falls back to a
        24-hour lookback — long enough to recover from a process restart, short
        enough that a busy account isn't penalised.
        """
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        # Streamed fills first (cheap).
        with self._stream_lock:
            while self._streamed_fills:
                f = self._streamed_fills.popleft()
                if f.order_id in self._seen_fills:
                    continue
                # A partial fill must not close the order: its later "fill"
                # event (cumulative qty) would otherwise be deduped away.
                if not is_partial_fill(f):
                    self._seen_fills.add(f.order_id)
                if f.ts and (self._fill_watermark is None or f.ts > self._fill_watermark):
                    self._fill_watermark = f.ts
                yield f

        # Poll recent closed orders for anything we missed.
        if self._fill_watermark is not None:
            # Tiny overlap protects against the boundary including a fill
            # that was already partially processed.
            after = self._fill_watermark - timedelta(seconds=1)
        else:
            after = utc_now() - timedelta(days=1)
        req = GetOrdersRequest(
            status=QueryOrderStatus.CLOSED,
            limit=200,
            after=after,
        )
        for o in self._client.get_orders(filter=req):
            if not o.filled_qty or float(o.filled_qty) <= 0:
                continue
            if str(o.id) in self._seen_fills:
                continue
            self._seen_fills.add(str(o.id))
            ts = o.filled_at or utc_now()
            if self._fill_watermark is None or ts > self._fill_watermark:
                self._fill_watermark = ts
            yield Fill(
                order_id=str(o.id),
                symbol=_symbol_from_alpaca(o.symbol, getattr(o, "asset_class", "")),
                side=Side.BUY if str(o.side).lower().endswith("buy") else Side.SELL,
                qty=float(o.filled_qty),
                price=float(o.filled_avg_price or 0.0),
                fee=0.0,  # Alpaca is commission-free for equities/ETF
                ts=ts,
                venue=self.name,
            )

    def seed_fill_watermark(
        self, watermark: datetime, *, seen_order_ids: Iterable[str] = ()
    ) -> None:
        """Set the watermark from outside (e.g. mall["fills"] on restart).

        ``seen_order_ids`` are order ids already journalled. Pass them on
        restart: the poll re-reads one second behind the watermark, and a
        fresh process has an empty ``_seen_fills``, so without them the last
        journalled fill(s) are yielded (and journalled) a second time.
        """
        if self._fill_watermark is None or watermark > self._fill_watermark:
            self._fill_watermark = watermark
        for order_id in seen_order_ids:
            self._seen_fills.add(str(order_id))

    def fees(self, *, lookback: timedelta = timedelta(days=2)) -> Iterable[dict]:
        """Yield fee account activities (crypto ``CFEE``, regulatory ``FEE``).

        Covers the last ``lookback`` (newest first, one page). Callers dedupe
        by ``id``: overlapping windows are expected. Fill rows keep
        ``fee=0.0`` because Alpaca reports fees only as activities; see
        :func:`fee_record_from_activity` for the row shape.
        """
        after = (utc_now() - lookback).isoformat()
        params = {
            "activity_types": ",".join(_FEE_ACTIVITY_TYPES),
            "after": after,
            "page_size": 100,
        }
        for activity in self._client.get("/account/activities", params) or []:
            yield fee_record_from_activity(activity)

    def start_fill_stream(
        self,
        *,
        on_stream_event: Optional[Callable[[str, dict], None]] = None,
        max_backoff_s: float = 60.0,
    ) -> None:
        """Spin up a background TradingStream with auto-reconnect.

        The stream subscribes to trade updates and pushes Fills into a
        thread-safe queue (see :meth:`fills`). If the connection drops,
        the watchdog rebuilds the stream and re-subscribes after an
        exponential backoff (capped at ``max_backoff_s``).

        ``on_stream_event(event_name, context)`` is called for lifecycle
        events ('started', 'died', 'reconnecting'); the runner uses this to
        notify humans. Per-fill events go through the normal fills() path.

        Calling twice is a no-op if the previous thread is still alive.
        Polling via :meth:`fills` continues to work if the stream is dead.
        """
        if self._stream_thread is not None and self._stream_thread.is_alive():
            return
        try:
            from alpaca.trading.stream import TradingStream
        except ImportError:
            return
        import time as _time

        self._stream_stopping = False

        async def handler(data):  # pragma: no cover — needs live socket
            ev = getattr(data, "event", None)
            if ev not in ("fill", "partial_fill"):
                return
            order = getattr(data, "order", None)
            if order is None:
                return
            sym = _symbol_from_alpaca(order.symbol, getattr(order, "asset_class", ""))
            fill = Fill(
                order_id=str(order.id),
                symbol=sym,
                side=Side.BUY if str(order.side).lower().endswith("buy") else Side.SELL,
                qty=float(order.filled_qty or 0.0),
                price=float(order.filled_avg_price or 0.0),
                fee=0.0,
                ts=getattr(order, "filled_at", None) or utc_now(),
                venue=self.name,
                meta={"event": ev},
            )
            with self._stream_lock:
                self._streamed_fills.append(fill)

        def _runner():  # pragma: no cover — runs forever in background
            backoff = 1.0
            while not self._stream_stopping:
                try:
                    stream = TradingStream(self.api_key, self.secret, paper=self.paper)
                    self._stream_obj = stream
                    stream.subscribe_trade_updates(handler)
                    if on_stream_event:
                        on_stream_event("started", {})
                    backoff = 1.0
                    stream.run()
                    # Clean exit only happens if stop() was called.
                    if self._stream_stopping:
                        break
                except Exception as e:
                    if on_stream_event:
                        on_stream_event(
                            "died",
                            {
                                "error": f"{type(e).__name__}: {e}",
                                "restart_count": self._stream_restart_count,
                            },
                        )
                if self._stream_stopping:
                    break
                _time.sleep(min(backoff, max_backoff_s))
                backoff = min(backoff * 2, max_backoff_s)
                self._stream_restart_count += 1
                if on_stream_event:
                    on_stream_event(
                        "reconnecting",
                        {
                            "restart_count": self._stream_restart_count,
                            "backoff_s": backoff,
                        },
                    )

        t = threading.Thread(target=_runner, name="alpaca-fill-stream", daemon=True)
        t.start()
        self._stream_thread = t

    def stop_fill_stream(self) -> None:  # pragma: no cover — called on shutdown
        self._stream_stopping = True
        if self._stream_obj is None:
            return
        try:
            self._stream_obj.stop()
        except Exception:
            pass
        self._stream_obj = None
        self._stream_thread = None

    # -- account state --------------------------------------------------------

    def positions(self) -> Mapping[Symbol, Position]:
        out: dict[Symbol, Position] = {}
        for p in self._client.get_all_positions():
            # Alpaca reports crypto positions as "BTCUSD"; normalise to the
            # "BTC/USD" form the runner's universe and decisions use.
            sym = _symbol_from_alpaca(p.symbol, getattr(p, "asset_class", ""))
            out[sym] = Position(
                symbol=sym,
                qty=float(p.qty),
                avg_price=float(p.avg_entry_price),
            )
        return out

    def nav(self) -> float:
        acc = self._client.get_account()
        return float(acc.equity)

    def is_market_open(self) -> bool:
        """Convenience: True iff the equity market is currently open per Alpaca."""
        try:
            return bool(self._client.get_clock().is_open)
        except Exception:
            return True  # fail-open: better than vetoing every tick on a glitch


def make_broker(spec: str = "alpaca:paper", **kwargs) -> Broker:
    """Factory: 'paper' | 'alpaca' | 'alpaca:paper' | 'alpaca:live' -> Broker.

    Default is ``alpaca:paper`` (the recommended starting target). ``paper``
    (no colon) returns the in-memory :class:`PaperBroker` used by the
    backtester.

    >>> isinstance(make_broker('paper', price_fn=lambda s: 1.0), PaperBroker)
    True
    """
    if spec == "paper":
        return PaperBroker(**kwargs)
    if spec.startswith("alpaca"):
        paper = ":live" not in spec
        return AlpacaBroker(paper=paper, **kwargs)
    raise ValueError(f"Unknown broker spec: {spec!r}")


__all__ = ["PaperBroker", "AlpacaBroker", "make_broker", "normalize_crypto_ticker"]
