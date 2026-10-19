"""
Stage 19 — MockExchangeClient: a fully deterministic, in-memory exchange
implementation used by tests and by the paper pipeline's dry-run path.

Guarantees:
  - No network access of any kind.
  - Credentials may be supplied (from config) but are NEVER stored or used;
    only their presence is recorded, and live trading stays disabled.
  - All money math is Decimal, quantized, ROUND_HALF_UP.
  - submit_order is idempotent on client_order_id.
  - Errors are typed, carry stable codes, and are sanitized of secrets.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Mapping, Optional

from whale_agent.exchange.models import (
    LIVE_TRADING_ENABLED,
    DecimalValidationError,
    ExchangeAccountState,
    ExchangeError,
    ExchangeOrder,
    ExchangeOrderRequest,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangePosition,
    ExchangeSymbol,
    InsufficientFundsError,
    InvalidOrderError,
    OrderNotFoundError,
    OrderRejectedError,
    PRICE_DP,
    SymbolInactiveError,
    SymbolNotFoundError,
    q,
    to_decimal,
)

DEFAULT_MARK = 1_700_000_000_000  # fixed epoch-ms; deterministic clock

DEFAULT_SYMBOLS: Dict[str, ExchangeSymbol] = {
    "BTC": ExchangeSymbol(
        symbol="BTC",
        tick_size=Decimal("0.1"),
        lot_size=Decimal("0.0001"),
        min_notional_usd=Decimal("10"),
        mark_price=Decimal("50000"),
    ),
    "ETH": ExchangeSymbol(
        symbol="ETH",
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
        min_notional_usd=Decimal("10"),
        mark_price=Decimal("3000"),
    ),
    "SOL": ExchangeSymbol(
        symbol="SOL",
        tick_size=Decimal("0.001"),
        lot_size=Decimal("0.01"),
        min_notional_usd=Decimal("10"),
        mark_price=Decimal("100"),
    ),
    "DOGE": ExchangeSymbol(
        symbol="DOGE",
        tick_size=Decimal("0.00001"),
        lot_size=Decimal("1"),
        min_notional_usd=Decimal("10"),
        mark_price=Decimal("0.15"),
        is_active=False,
    ),
}


class MockExchangeClient:
    """Deterministic in-memory exchange. Implements the ExchangeClient protocol."""

    def __init__(
        self,
        symbols: Optional[Mapping[str, ExchangeSymbol]] = None,
        starting_cash_usd: Decimal = Decimal("10000"),
        credentials: Optional[Mapping[str, str]] = None,
        initial_clock_ms: int = DEFAULT_MARK,
    ) -> None:
        self._symbols: Dict[str, ExchangeSymbol] = dict(symbols or DEFAULT_SYMBOLS)
        cash = to_decimal(starting_cash_usd, "starting_cash_usd", allow_negative=False)
        self._cash = q(cash, PRICE_DP)
        self._margin = Decimal("0")
        self._orders: Dict[str, ExchangeOrder] = {}
        self._positions: Dict[str, ExchangePosition] = {}
        self._clock_ms = int(initial_clock_ms)
        self._seq = 0
        # Credentials: presence only. Values are dropped immediately — they are
        # never stored, logged, or used (live trading is not enabled at Stage 19).
        self._has_credentials = bool(credentials)
        self._queued_failures: List[object] = []

    # ------------------------------------------------------------- factory

    @classmethod
    def from_config(cls) -> "MockExchangeClient":
        """Build from whale_agent config; exchange credentials are loaded but
        deliberately NOT used at this stage."""
        from whale_agent.config import get_config

        ex = getattr(get_config(), "exchange", None)
        creds = None
        if ex is not None:
            candidate = {
                "api_key": getattr(ex, "api_key", None),
                "api_secret": getattr(ex, "api_secret", None),
                "passphrase": getattr(ex, "passphrase", None),
            }
            if any(candidate.values()):
                creds = candidate  # presence recorded; values discarded in __init__
        return cls(credentials=creds)

    # ------------------------------------------------------------- protocol

    @property
    def live_trading_enabled(self) -> bool:
        return LIVE_TRADING_ENABLED  # always False at Stage 19

    @property
    def has_credentials(self) -> bool:
        return self._has_credentials

    def queue_failure(self, failure: object) -> None:
        """Deterministic fault injection: an ExchangeError instance or the
        strings 'timeout' / 'unavailable'."""
        self._queued_failures.append(failure)

    async def get_account(self) -> ExchangeAccountState:
        self._maybe_fail()
        unrealized = sum(
            (pos.unrealized_pnl for pos in self._positions.values()), Decimal("0")
        )
        return ExchangeAccountState(
            account_id="mock-account",
            cash_usd=self._cash,
            margin_used_usd=q(self._margin, PRICE_DP),
            unrealized_pnl_usd=q(unrealized, PRICE_DP),
            updated_at_ms=self._now(),
        )

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        self._maybe_fail()
        return self._lookup_symbol(symbol)

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        self._maybe_fail()

        if not request.client_order_id or not str(request.client_order_id).strip():
            raise InvalidOrderError("client_order_id is required")

        # Idempotency: same client_order_id -> same order, no double effect.
        existing = self._orders.get(request.client_order_id)
        if existing is not None:
            return existing

        sym = self._lookup_symbol(request.symbol)

        try:
            quantity = to_decimal(
                request.quantity, "quantity", require_positive=True
            )
        except DecimalValidationError as exc:
            raise InvalidOrderError(str(exc)) from exc

        if quantity % sym.lot_size != 0:
            raise InvalidOrderError(
                f"quantity {quantity} is not a multiple of lot size {sym.lot_size}"
            )

        if request.order_type == ExchangeOrderType.LIMIT:
            if request.price is None:
                raise InvalidOrderError("limit orders require a price")
            try:
                price = to_decimal(
                    request.price, "price", require_positive=True
                )
            except DecimalValidationError as exc:
                raise InvalidOrderError(str(exc)) from exc
            if price % sym.tick_size != 0:
                raise InvalidOrderError(
                    f"price {price} is not a multiple of tick size {sym.tick_size}"
                )
            ref_price = price
        else:
            ref_price = sym.mark_price

        notional = q(quantity * ref_price, PRICE_DP)
        if notional < sym.min_notional_usd:
            raise InvalidOrderError(
                f"notional {notional} below min {sym.min_notional_usd}"
            )

        pos = self._positions.get(sym.symbol)
        old_abs = abs(pos.quantity) if pos else Decimal("0")
        old_notional = q(old_abs * (pos.mark_price if pos else Decimal("0")), PRICE_DP)

        if request.reduce_only:
            if pos is None or pos.quantity == 0:
                raise OrderRejectedError("reduce_only order with no open position")
            increasing = (
                (request.side == ExchangeOrderSide.BUY and pos.quantity < 0)
                or (request.side == ExchangeOrderSide.SELL and pos.quantity > 0)
            )
            if not increasing:
                raise OrderRejectedError("reduce_only order does not reduce position")
            if quantity > old_abs:
                raise OrderRejectedError("reduce_only quantity exceeds position")

        # Margin basis — reserve and release must use the SAME amount:
        #   MARKET: fills instantly -> incremental exposure at mark price.
        #   LIMIT : rests open      -> full notional at its own limit price,
        #            which is exactly what cancel_order() releases later.
        available = max(Decimal("0"), self._cash - self._margin)
        if request.order_type == ExchangeOrderType.MARKET:
            new_abs = old_abs + quantity if self._increases(pos, request) else old_abs
            new_notional = q(new_abs * sym.mark_price, PRICE_DP)
            required = max(Decimal("0"), new_notional - old_notional)
        else:
            required = q(quantity * ref_price, PRICE_DP)
        if required > available:
            raise InsufficientFundsError(
                f"required {required} exceeds available {available}"
            )

        now = self._now()
        self._seq += 1
        order = ExchangeOrder(
            client_order_id=request.client_order_id,
            exchange_order_id=f"mock-{self._seq:06d}",
            symbol=sym.symbol,
            side=request.side,
            order_type=request.order_type,
            status=(
                ExchangeOrderStatus.FILLED
                if request.order_type == ExchangeOrderType.MARKET
                else ExchangeOrderStatus.OPEN
            ),
            quantity=quantity,
            filled_quantity=quantity if request.order_type == ExchangeOrderType.MARKET else Decimal("0"),
            avg_price=ref_price if request.order_type == ExchangeOrderType.MARKET else Decimal("0"),
            price=ref_price if request.order_type == ExchangeOrderType.LIMIT else None,
            reduce_only=request.reduce_only,
            created_at_ms=now,
            updated_at_ms=now,
            source_tid=request.source_tid,
            wallet_address=request.wallet_address,
        )

        if order.status == ExchangeOrderStatus.FILLED:
            self._apply_fill(order, sym)
        else:
            self._margin += required  # reserve for resting limit order

        self._orders[order.client_order_id] = order
        return order

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        self._maybe_fail()
        order = self._orders.get(client_order_id)
        if order is None:
            raise OrderNotFoundError(f"unknown client_order_id {client_order_id!r}")
        return order

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        self._maybe_fail()
        order = self._orders.get(client_order_id)
        if order is None:
            raise OrderNotFoundError(f"unknown client_order_id {client_order_id!r}")
        if order.is_terminal:
            return order  # idempotent cancel
        order.status = ExchangeOrderStatus.CANCELED
        order.updated_at_ms = self._now()
        if order.order_type == ExchangeOrderType.LIMIT and order.price is not None:
            reserved = q(order.quantity * order.price, PRICE_DP)
            self._margin = max(Decimal("0"), self._margin - reserved)
        return order

    async def get_positions(self) -> List[ExchangePosition]:
        self._maybe_fail()
        result = []
        for symbol in sorted(self._positions):
            pos = self._positions[symbol]
            sym = self._symbols[symbol]
            pos.mark_price = sym.mark_price
            result.append(pos)
        return result

    # ------------------------------------------------------------- internals

    def _now(self) -> int:
        self._clock_ms += 1
        return self._clock_ms

    def _maybe_fail(self) -> None:
        if not self._queued_failures:
            return
        failure = self._queued_failures.pop(0)
        if isinstance(failure, ExchangeError):
            raise failure
        if failure == "timeout":
            from whale_agent.exchange.models import ExchangeTimeoutError

            raise ExchangeTimeoutError("injected timeout")
        if failure == "unavailable":
            from whale_agent.exchange.models import ExchangeUnavailableError

            raise ExchangeUnavailableError("injected unavailable")
        raise InvalidOrderError(f"unknown injected failure: {failure!r}")

    def _lookup_symbol(self, symbol: str) -> ExchangeSymbol:
        key = str(symbol).strip().upper()
        sym = self._symbols.get(key)
        if sym is None:
            raise SymbolNotFoundError(f"unknown symbol {key!r}")
        if not sym.is_active:
            raise SymbolInactiveError(f"symbol {key!r} is inactive")
        return sym

    @staticmethod
    def _increases(pos: Optional[ExchangePosition], request: ExchangeOrderRequest) -> bool:
        if pos is None or pos.quantity == 0:
            return True
        same_dir = (request.side == ExchangeOrderSide.BUY) == (pos.quantity > 0)
        return same_dir

    def _apply_fill(self, order: ExchangeOrder, sym: ExchangeSymbol) -> None:
        """Update position + margin from a filled market order (Decimal only)."""
        delta = order.quantity if order.side == ExchangeOrderSide.BUY else -order.quantity
        fill_price = order.avg_price
        pos = self._positions.get(sym.symbol)

        if pos is None or pos.quantity == 0:
            self._positions[sym.symbol] = ExchangePosition(
                symbol=sym.symbol,
                quantity=delta,
                avg_entry_price=fill_price,
                mark_price=sym.mark_price,
            )
        elif (pos.quantity > 0) == (delta > 0):
            total = pos.quantity + delta
            cost = pos.avg_entry_price * abs(pos.quantity) + fill_price * abs(delta)
            pos.avg_entry_price = q(cost / abs(total), PRICE_DP)
            pos.quantity = total
        else:
            closing = min(abs(pos.quantity), abs(delta))
            if pos.quantity > 0:
                realized = (fill_price - pos.avg_entry_price) * closing
            else:
                realized = (pos.avg_entry_price - fill_price) * closing
            pos.realized_pnl = q(pos.realized_pnl + realized, PRICE_DP)
            remaining = pos.quantity + delta
            if remaining == 0:
                del self._positions[sym.symbol]
            else:
                if (remaining > 0) != (pos.quantity > 0):
                    pos.avg_entry_price = fill_price  # flipped
                pos.quantity = remaining

        # Recompute margin as: open-position exposure + still-open LIMIT
        # reservations. Ignoring the reservations would silently free margin
        # held by resting orders.
        position_margin = sum(
            (abs(p.quantity) * p.mark_price for p in self._positions.values()),
            Decimal("0"),
        )
        reserved = sum(
            (
                q(o.quantity * o.price, PRICE_DP)
                for o in self._orders.values()
                if o.status is ExchangeOrderStatus.OPEN and o.price is not None
            ),
            Decimal("0"),
        )
        self._margin = q(position_margin + reserved, PRICE_DP)