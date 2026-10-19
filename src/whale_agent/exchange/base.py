"""
Stage 19 — ExchangeClient protocol, Risk/Paper → exchange order mapping,
and a fail-closed retry wrapper.

The protocol is the ONLY surface a future live client may implement.
Nothing in this module performs network I/O.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Awaitable, Callable, List, Optional, Protocol, runtime_checkable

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
    InvalidOrderError,
    QTY_DP,
    TRANSIENT_ERRORS,
    q,
    to_decimal,
)


@runtime_checkable
class ExchangeClient(Protocol):
    """Exchange-neutral execution interface (async, deterministic errors)."""

    @property
    def live_trading_enabled(self) -> bool:
        """Must be False until a dedicated, approved stage enables it."""
        ...

    async def get_account(self) -> ExchangeAccountState:
        """Account/equity query."""
        ...

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        """Symbol/market validation; raises SymbolNotFoundError/Inactive."""
        ...

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        """Order submission; idempotent on client_order_id."""
        ...

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        """Order status query; raises OrderNotFoundError for unknown ids."""
        ...

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        """Cancel an open order; idempotent for terminal orders."""
        ...

    async def get_positions(self) -> List[ExchangePosition]:
        """Position query, deterministically sorted by symbol."""
        ...


# --------------------------------------------------------------- mapping

def make_client_order_id(source_tid: int, prefix: str = "whale") -> str:
    """Deterministic, idempotent client-order id derived from the source tid."""
    return f"{prefix}-{int(source_tid)}"


def order_request_from_risk_decision(
    risk_decision: Any,
    *,
    order_type: ExchangeOrderType = ExchangeOrderType.MARKET,
    price: Optional[Decimal] = None,
    reduce_only: bool = False,
) -> ExchangeOrderRequest:
    """
    Map an APPROVED RiskDecision (Stage 7) to an ExchangeOrderRequest.

    quantity = approved_notional / reference price, where the reference price
    is the explicit ``price`` argument or ``risk_decision.source_price``.
    Duck-typed on RiskDecision to avoid importing the risk package.
    """
    if not getattr(risk_decision, "is_approved", False):
        raise InvalidOrderError("only APPROVED risk decisions map to orders")

    reference = to_decimal(
        price if price is not None else risk_decision.source_price,
        "reference_price",
        require_positive=True,
    )
    notional = to_decimal(
        risk_decision.approved_notional, "approved_notional", require_positive=True
    )
    quantity = q(notional / reference, QTY_DP)
    if quantity <= 0:
        raise InvalidOrderError("computed quantity is zero or negative")

    direction = str(getattr(risk_decision, "direction", "")).upper()
    side = ExchangeOrderSide.BUY if direction == "LONG" else ExchangeOrderSide.SELL

    return ExchangeOrderRequest(
        client_order_id=make_client_order_id(risk_decision.source_tid),
        symbol=str(risk_decision.coin),
        side=side,
        quantity=quantity,
        order_type=order_type,
        price=price,
        reduce_only=reduce_only,
        source_tid=int(risk_decision.source_tid),
        wallet_address=str(getattr(risk_decision, "wallet_address", "")),
    )


def order_request_from_paper_order(paper_order: Any) -> ExchangeOrderRequest:
    """
    Map a filled PaperOrder (Stage 8) to an ExchangeOrderRequest shape.

    Used for replay/audit reconciliation; duck-typed to avoid importing the
    execution package (paper accounting stays untouched).
    """
    side = (
        ExchangeOrderSide.BUY
        if str(getattr(paper_order.side, "value", paper_order.side)).upper() == "BUY"
        else ExchangeOrderSide.SELL
    )
    return ExchangeOrderRequest(
        client_order_id=make_client_order_id(int(paper_order.source_tid)),
        symbol=str(paper_order.coin),
        side=side,
        quantity=to_decimal(paper_order.quantity, "quantity", require_positive=True),
        order_type=ExchangeOrderType.MARKET,
        price=None,
        reduce_only=False,
        source_tid=int(paper_order.source_tid),
        wallet_address=str(getattr(paper_order, "wallet_address", "")),
    )


# --------------------------------------------------------------- retry

@dataclass(frozen=True)
class RetryPolicy:
    """Deterministic retry policy. Backoff has NO jitter by design."""

    max_attempts: int = 3
    backoff_base_sec: float = 0.0
    multiplier: float = 2.0
    max_backoff_sec: float = 30.0

    def delay_for(self, attempt: int) -> float:
        """Delay before retry number ``attempt`` (1-based)."""
        delay = self.backoff_base_sec * (self.multiplier ** (attempt - 1))
        return min(delay, self.max_backoff_sec)


class RetryingExchangeClient:
    """
    Wraps an ExchangeClient and retries TRANSIENT errors only.

    Fail-closed guarantees:
      - After exhausting attempts, raises ExchangeTimeoutError; the caller
        must assume the operation did not take effect.
      - Non-transient ExchangeErrors propagate immediately (no retry).
      - submit_order retries are safe because clients enforce idempotency on
        client_order_id; a timed-out submit that actually landed will return
        the same order on retry.
    """

    def __init__(
        self,
        inner: ExchangeClient,
        policy: Optional[RetryPolicy] = None,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
    ) -> None:
        self._inner = inner
        self._policy = policy or RetryPolicy()
        self._sleep = sleep or asyncio.sleep
        self.attempts_made: int = 0

    @property
    def live_trading_enabled(self) -> bool:
        return bool(getattr(self._inner, "live_trading_enabled", False))

    async def _call(self, name: str, *args: Any) -> Any:
        fn = getattr(self._inner, name)
        last: Optional[ExchangeError] = None
        for attempt in range(1, self._policy.max_attempts + 1):
            self.attempts_made += 1
            try:
                return await fn(*args)
            except TRANSIENT_ERRORS as exc:
                last = exc
                if attempt >= self._policy.max_attempts:
                    break
                delay = self._policy.delay_for(attempt)
                if delay > 0:
                    await self._sleep(delay)
        assert last is not None
        raise type(last)(
            f"{name} failed closed after {self._policy.max_attempts} attempts: {last}",
            code=last.code,
        )

    async def get_account(self) -> ExchangeAccountState:
        return await self._call("get_account")

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        return await self._call("validate_symbol", symbol)

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        return await self._call("submit_order", request)

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        return await self._call("get_order_status", client_order_id)

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        return await self._call("cancel_order", client_order_id)

    async def get_positions(self) -> List[ExchangePosition]:
        return await self._call("get_positions")