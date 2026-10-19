"""
Stage 20 — Execution Gateway models.

A single safety layer sitting between Risk-approved decisions and the
exchange adapter. Defines the explicit execution mode, the structured
(deterministic) result, and the stable reason/error codes.

No network access, no live trading, no secrets.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional


class ExecutionMode(str, Enum):
    """Explicit execution mode. Default is PAPER."""

    PAPER = "PAPER"
    LIVE = "LIVE"
    TESTNET = "TESTNET"

    @classmethod
    def parse(cls, value: Any) -> "ExecutionMode":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().upper())
        except ValueError as exc:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(
                f"unknown execution mode {value!r}; expected one of: {valid}"
            ) from exc


class GatewayOutcome(str, Enum):
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


# ------------------------------------------------------- stable codes
# Deterministic reason/error codes. Never prose-only.

CODE_RISK_REJECTED = "risk_rejected"
CODE_MISSING_ACCOUNT_STATE = "missing_account_state"
CODE_INVALID_ACCOUNT_STATE = "invalid_account_state"
CODE_INVALID_SYMBOL = "invalid_symbol"
CODE_INVALID_ORDER = "invalid_order"
CODE_INVALID_SIZE = "invalid_size"
CODE_INVALID_PRICE = "invalid_price"
CODE_LIVE_DISABLED = "live_trading_disabled"
CODE_MISSING_EXCHANGE_CLIENT = "missing_exchange_client"
CODE_MISSING_CREDENTIALS = "missing_credentials"
CODE_EXCHANGE_ERROR = "exchange_error"
CODE_PAPER_FILLED = "paper_filled"
CODE_PAPER_REJECTED = "paper_rejected"
CODE_PAPER_UNAVAILABLE = "paper_unavailable"
CODE_LIVE_SUBMITTED = "live_submitted"
# Stage 24 — TESTNET routing reports its own stable code so observers can
# distinguish a testnet submission from a live one without parsing the mode.
CODE_TESTNET_SUBMITTED = "testnet_submitted"
CODE_INTERNAL_ERROR = "internal_error"


@dataclass
class ExecutionResult:
    """Structured, deterministic outcome of one gateway execution."""

    tid: int
    client_order_id: str
    mode: str                      # ExecutionMode value
    outcome: str                   # GatewayOutcome value
    code: str                      # stable reason/error code
    reason: str = ""
    paper_order_id: Optional[str] = None
    exchange_order_id: Optional[str] = None
    error_code: Optional[str] = None   # exchange error .code, when applicable
    duplicate: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tid": self.tid,
            "client_order_id": self.client_order_id,
            "mode": self.mode,
            "outcome": self.outcome,
            "code": self.code,
            "reason": self.reason,
            "paper_order_id": self.paper_order_id,
            "exchange_order_id": self.exchange_order_id,
            "error_code": self.error_code,
            "duplicate": self.duplicate,
        }