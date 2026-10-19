"""
Stage 20 — Execution Gateway package (single safety point; live trading OFF).
"""
from __future__ import annotations

from whale_agent.gateway.models import (
    CODE_EXCHANGE_ERROR,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_ACCOUNT_STATE,
    CODE_INVALID_ORDER,
    CODE_INVALID_PRICE,
    CODE_INVALID_SIZE,
    CODE_INVALID_SYMBOL,
    CODE_LIVE_DISABLED,
    CODE_LIVE_SUBMITTED,
    CODE_TESTNET_SUBMITTED,
    CODE_MISSING_ACCOUNT_STATE,
    CODE_MISSING_CREDENTIALS,
    CODE_MISSING_EXCHANGE_CLIENT,
    CODE_PAPER_FILLED,
    CODE_PAPER_REJECTED,
    CODE_PAPER_UNAVAILABLE,
    CODE_RISK_REJECTED,
    ExecutionMode,
    ExecutionResult,
    GatewayOutcome,
)
from whale_agent.gateway.gateway import ExecutionGateway

__all__ = [
    "ExecutionGateway",
    "ExecutionMode",
    "ExecutionResult",
    "GatewayOutcome",
    "CODE_RISK_REJECTED",
    "CODE_MISSING_ACCOUNT_STATE",
    "CODE_INVALID_ACCOUNT_STATE",
    "CODE_INVALID_SYMBOL",
    "CODE_INVALID_ORDER",
    "CODE_INVALID_SIZE",
    "CODE_INVALID_PRICE",
    "CODE_LIVE_DISABLED",
    "CODE_MISSING_EXCHANGE_CLIENT",
    "CODE_MISSING_CREDENTIALS",
    "CODE_EXCHANGE_ERROR",
    "CODE_PAPER_FILLED",
    "CODE_PAPER_REJECTED",
    "CODE_PAPER_UNAVAILABLE",
    "CODE_LIVE_SUBMITTED",
    "CODE_TESTNET_SUBMITTED",
    "CODE_INTERNAL_ERROR",
]