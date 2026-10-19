"""
Stage 19 — exchange-neutral order models, strict Decimal handling, and
deterministic error types for the exchange execution adapter.

No network access, no credentials use, no live trading.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any, Optional

#: Live trading is deliberately NOT enabled at Stage 19. This is the single
#: source of truth; no configuration value can flip it.
LIVE_TRADING_ENABLED = False

PRICE_DP = Decimal("0.000001")  # 6 decimal places
QTY_DP = Decimal("0.000001")  # 6 decimal places
USD_DP = Decimal("0.01")  # cents


# --------------------------------------------------------------- Decimal

class DecimalValidationError(ValueError):
    """Raised when a value cannot be represented as a safe Decimal."""


def to_decimal(
    value: Any,
    field_name: str,
    *,
    allow_negative: bool = True,
    require_positive: bool = False,
) -> Decimal:
    """
    Strict Decimal conversion.

    Rejects: bool, float (precision hazards), NaN, Infinity, non-numeric
    types, negative values (unless allowed), and non-positive values when
    require_positive is set. Accepts int, Decimal, and numeric strings.
    """
    if isinstance(value, bool):
        raise DecimalValidationError(f"{field_name}: bool is not a numeric value")
    if isinstance(value, float):
        raise DecimalValidationError(
            f"{field_name}: float rejected; pass a Decimal or numeric string"
        )
    if isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, Decimal):
        dec = value
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except InvalidOperation as exc:
            raise DecimalValidationError(
                f"{field_name}: {value!r} is not a valid decimal"
            ) from exc
    else:
        raise DecimalValidationError(
            f"{field_name}: unsupported type {type(value).__name__}"
        )

    if not dec.is_finite():
        raise DecimalValidationError(f"{field_name}: NaN/Infinity rejected")
    if not allow_negative and dec < 0:
        raise DecimalValidationError(f"{field_name}: negative value rejected")
    if require_positive and dec <= 0:
        raise DecimalValidationError(f"{field_name}: value must be > 0")
    return dec


def q(value: Decimal, exp: Decimal) -> Decimal:
    """Quantize with ROUND_HALF_UP (project convention)."""
    return value.quantize(exp, rounding=ROUND_HALF_UP)


# --------------------------------------------------------------- enums

class ExchangeOrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class ExchangeOrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class ExchangeOrderStatus(str, Enum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


TERMINAL_STATUSES = frozenset(
    {
        ExchangeOrderStatus.FILLED,
        ExchangeOrderStatus.CANCELED,
        ExchangeOrderStatus.REJECTED,
        ExchangeOrderStatus.EXPIRED,
    }
)


# --------------------------------------------------------------- errors

#: Substrings that must never appear in a log line or exception message.
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_\-]?key|api[_\-]?secret|secret|passphrase|token|password|"
    r"passwd|private[_\-]?key|mnemonic|seed)\b\s*[:=]\s*\S+"
)
_LONG_HEX = re.compile(r"0x[0-9a-fA-F]{20,}")


def sanitize_message(message: str) -> str:
    """Strip credential-shaped assignments and long hex blobs from a message."""
    text = str(message)
    text = _SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}=***", text)
    text = _LONG_HEX.sub("***", text)
    return text


class ExchangeError(Exception):
    """Base exchange error. Stable ``code``; message is always sanitized."""

    code: str = "exchange_error"

    #: True means the caller must assume the operation did NOT happen.
    fail_closed: bool = True

    def __init__(self, message: str = "", *, code: Optional[str] = None) -> None:
        super().__init__(sanitize_message(message) or self.code)
        if code:
            self.code = code


class SymbolNotFoundError(ExchangeError):
    code = "symbol_not_found"


class SymbolInactiveError(ExchangeError):
    code = "symbol_inactive"


class InvalidOrderError(ExchangeError):
    code = "invalid_order"


class InsufficientFundsError(ExchangeError):
    code = "insufficient_funds"


class OrderNotFoundError(ExchangeError):
    code = "order_not_found"


class OrderRejectedError(ExchangeError):
    code = "order_rejected"


class ExchangeTimeoutError(ExchangeError):
    code = "timeout"


class ExchangeUnavailableError(ExchangeError):
    code = "unavailable"


class LiveTradingDisabledError(ExchangeError):
    code = "live_trading_disabled"


TRANSIENT_ERRORS = (ExchangeTimeoutError, ExchangeUnavailableError)


# --------------------------------------------------------------- models

@dataclass(frozen=True)
class ExchangeSymbol:
    """Market/symbol metadata used for validation."""

    symbol: str
    tick_size: Decimal = Decimal("0.01")
    lot_size: Decimal = Decimal("0.0001")
    min_notional_usd: Decimal = Decimal("10")
    mark_price: Decimal = Decimal("0")
    is_active: bool = True


@dataclass
class ExchangeAccountState:
    """Account/equity snapshot (exchange-neutral)."""

    account_id: str = "mock-account"
    cash_usd: Decimal = Decimal("10000")
    margin_used_usd: Decimal = Decimal("0")
    unrealized_pnl_usd: Decimal = Decimal("0")
    updated_at_ms: int = 0

    @property
    def equity_usd(self) -> Decimal:
        return self.cash_usd + self.unrealized_pnl_usd

    @property
    def available_usd(self) -> Decimal:
        return max(Decimal("0"), self.cash_usd - self.margin_used_usd)


@dataclass
class ExchangePosition:
    """Open position; quantity is signed (positive=long, negative=short)."""

    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    mark_price: Decimal
    realized_pnl: Decimal = Decimal("0")

    @property
    def direction(self) -> str:
        if self.quantity > 0:
            return "LONG"
        if self.quantity < 0:
            return "SHORT"
        return "FLAT"

    @property
    def notional(self) -> Decimal:
        return abs(self.quantity) * self.mark_price

    @property
    def unrealized_pnl(self) -> Decimal:
        if self.quantity > 0:
            return (self.mark_price - self.avg_entry_price) * self.quantity
        if self.quantity < 0:
            return (self.avg_entry_price - self.mark_price) * abs(self.quantity)
        return Decimal("0")


@dataclass
class ExchangeOrderRequest:
    """Exchange-neutral order intent, produced from Risk/Paper concepts."""

    client_order_id: str
    symbol: str
    side: ExchangeOrderSide
    quantity: Decimal
    order_type: ExchangeOrderType = ExchangeOrderType.MARKET
    price: Optional[Decimal] = None
    reduce_only: bool = False
    source_tid: Optional[int] = None
    wallet_address: str = ""


@dataclass
class ExchangeOrder:
    """Authoritative order record returned by the client."""

    client_order_id: str
    exchange_order_id: str
    symbol: str
    side: ExchangeOrderSide
    order_type: ExchangeOrderType
    status: ExchangeOrderStatus
    quantity: Decimal
    filled_quantity: Decimal = Decimal("0")
    avg_price: Decimal = Decimal("0")
    price: Optional[Decimal] = None
    reduce_only: bool = False
    created_at_ms: int = 0
    updated_at_ms: int = 0
    source_tid: Optional[int] = None
    wallet_address: str = ""
    error_code: Optional[str] = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES