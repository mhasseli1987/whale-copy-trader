"""
Stage 20 — Execution Gateway.

The single safety point between a Risk-approved decision and execution.

Flow (fail-closed, in fixed order):
  0. Idempotency: same client_order_id (whale-{tid}) -> cached result.
  1. Risk gate: only APPROVED decisions proceed.
  2. Account-state gate: missing/invalid -> FAILED.
  3. Order gate: symbol / direction / size / price -> FAILED.
  4. Route:
       PAPER -> existing PaperExecutionEngine (unchanged accounting).
       LIVE  -> only through ExchangeClient, and ALWAYS rejected while
                live_trading_enabled is false.

Guarantees:
  - No duplicate execution (once-per-tid).
  - Deterministic structured result with stable codes.
  - Strategy/Risk/Replay/Analytics/Paper accounting untouched (duck-typed
    inputs; the paper engine is consumed as-is).
  - No real network/exchange calls.
  - Secrets never logged: every free-text string is sanitized at source.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Dict, Optional, Tuple

from whale_agent.exchange.base import (
    ExchangeClient,
    make_client_order_id,
    order_request_from_risk_decision,
)
from whale_agent.exchange.models import (
    DecimalValidationError,
    ExchangeError,
    sanitize_message,
    to_decimal,
)
from whale_agent.execution.engine import PaperExecutionEngine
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

logger = logging.getLogger(__name__)

_VALID_DIRECTIONS = ("LONG", "SHORT")


class ExecutionGateway:
    """Routes Risk-approved decisions to paper execution or (future) live."""

    def __init__(
        self,
        paper_engine: Optional[PaperExecutionEngine] = None,
        exchange_client: Optional[ExchangeClient] = None,
        mode: Any = None,
    ) -> None:
        self.paper_engine = paper_engine if paper_engine is not None else PaperExecutionEngine()
        self.exchange_client = exchange_client
        self.mode: ExecutionMode = (
            ExecutionMode.parse(mode) if mode is not None else ExecutionMode.PAPER
        )
        self._results: Dict[str, ExecutionResult] = {}

    # ------------------------------------------------------------ public

    async def execute(
        self,
        risk_decision: Any,
        account_state: Any = None,
        *,
        tid: Optional[int] = None,
    ) -> ExecutionResult:
        """Process one Risk decision through the safety gates and route it.

        ``tid`` overrides the idempotency key. Callers whose RiskDecision does
        not carry a per-fill identifier must pass it explicitly — the Strategy
        engine sets ``source_tid`` from the trader's wallet id, so two distinct
        fills from the same wallet would otherwise collide in the cache and the
        second would be silently replayed instead of executed.
        """
        if tid is None:
            tid = int(getattr(risk_decision, "source_tid", 0) or 0)
        tid = int(tid)
        client_order_id = make_client_order_id(tid)
        mode = self.mode

        # Gate 0 — idempotency / no duplicate execution.
        cached = self._results.get(client_order_id)
        if cached is not None:
            duplicate = replace(cached, duplicate=True)
            self._log(duplicate)
            return duplicate

        # Gate 1 — Risk approval is authoritative.
        if not self._is_approved(risk_decision):
            return self._finalize(
                ExecutionResult(
                    tid=tid,
                    client_order_id=client_order_id,
                    mode=mode.value,
                    outcome=GatewayOutcome.REJECTED.value,
                    code=CODE_RISK_REJECTED,
                    reason=self._risk_reasons(risk_decision),
                )
            )

        # Gate 2 — account state (fail closed).
        code, reason = self._validate_account_state(account_state)
        if code is not None:
            return self._finalize(self._fail(tid, client_order_id, mode, code, reason))

        # Gate 3 — order fields (fail closed).
        code, reason = self._validate_order(risk_decision)
        if code is not None:
            return self._finalize(self._fail(tid, client_order_id, mode, code, reason))

        # Gate 4 — route.
        try:
            if mode in (ExecutionMode.LIVE, ExecutionMode.TESTNET):
                result = await self._route_live(risk_decision, tid, client_order_id, mode)
            else:
                result = self._route_paper(risk_decision, tid, client_order_id, mode)
        except Exception as exc:  # noqa: BLE001 — fail closed on anything unexpected
            result = self._fail(
                tid, client_order_id, mode, CODE_INTERNAL_ERROR, sanitize_message(str(exc))
            )
        return self._finalize(result)

    # ------------------------------------------------------------ routing

    def _route_paper(self, risk_decision: Any, tid: int, client_order_id: str, mode: ExecutionMode) -> ExecutionResult:
        order = self.paper_engine.execute(risk_decision)
        if order is None:
            return self._fail(
                tid, client_order_id, mode, CODE_PAPER_UNAVAILABLE,
                "paper engine returned no order (disabled or invalid)",
            )
        # Detect a fill robustly: the Stage 8 PaperOrder carries `status`
        # (PaperOrderStatus.FILLED); `is_filled` is honored when present.
        status = getattr(order, "status", None)
        status_value = str(getattr(status, "value", status)).upper()
        if status_value == "FILLED" or getattr(order, "is_filled", False):
            return ExecutionResult(
                tid=tid,
                client_order_id=client_order_id,
                mode=mode.value,
                outcome=GatewayOutcome.EXECUTED.value,
                code=CODE_PAPER_FILLED,
                reason="paper order filled",
                paper_order_id=getattr(order, "order_id", None),
            )
        return ExecutionResult(
            tid=tid,
            client_order_id=client_order_id,
            mode=mode.value,
            outcome=GatewayOutcome.REJECTED.value,
            code=CODE_PAPER_REJECTED,
            reason=sanitize_message(str(getattr(order, "notes", "") or "paper order rejected")),
        )

    async def _route_live(self, risk_decision: Any, tid: int, client_order_id: str, mode: ExecutionMode) -> ExecutionResult:
        client = self.exchange_client
        if client is None:
            return self._fail(
                tid, client_order_id, mode, CODE_MISSING_EXCHANGE_CLIENT,
                "no exchange client configured for LIVE/TESTNET mode",
            )
        
        # LIVE is ALWAYS rejected while live trading is disabled.
        # TESTNET is allowed if the client supports it (live_trading_enabled is False for testnet clients too, 
        # but we distinguish by mode).
        if mode is ExecutionMode.LIVE:
            if not getattr(client, "live_trading_enabled", False):
                return ExecutionResult(
                    tid=tid,
                    client_order_id=client_order_id,
                    mode=mode.value,
                    outcome=GatewayOutcome.REJECTED.value,
                    code=CODE_LIVE_DISABLED,
                    reason="live trading is disabled; request not routed to exchange",
                )
        
        if not getattr(client, "has_credentials", True):
            return self._fail(
                tid, client_order_id, mode, CODE_MISSING_CREDENTIALS,
                "exchange credentials not configured",
            )
        try:
            await client.validate_symbol(str(getattr(risk_decision, "coin", "")))
            request = order_request_from_risk_decision(risk_decision)
            order = await client.submit_order(request)
        except ExchangeError as exc:
            return ExecutionResult(
                tid=tid,
                client_order_id=client_order_id,
                mode=mode.value,
                outcome=GatewayOutcome.FAILED.value,
                code=CODE_EXCHANGE_ERROR,
                reason=sanitize_message(str(exc)),
                error_code=getattr(exc, "code", None),
            )
        
        outcome_code = (
            CODE_LIVE_SUBMITTED if mode is ExecutionMode.LIVE else CODE_TESTNET_SUBMITTED
        )
        return ExecutionResult(
            tid=tid,
            client_order_id=client_order_id,
            mode=mode.value,
            outcome=GatewayOutcome.EXECUTED.value,
            code=outcome_code,
            reason=f"order submitted via exchange client ({mode.value})",
            exchange_order_id=getattr(order, "exchange_order_id", None),
        )

    # ------------------------------------------------------------ gates

    @staticmethod
    def _is_approved(risk_decision: Any) -> bool:
        decision = getattr(risk_decision, "decision", None)
        value = getattr(decision, "value", decision)
        return str(value).upper() == "APPROVED"

    @staticmethod
    def _risk_reasons(risk_decision: Any) -> str:
        reasons = getattr(risk_decision, "reasons", None) or []
        joined = "; ".join(str(r) for r in reasons) if reasons else "risk decision not approved"
        return sanitize_message(joined)

    @staticmethod
    def _validate_account_state(account_state: Any) -> Tuple[Optional[str], str]:
        if account_state is None:
            return CODE_MISSING_ACCOUNT_STATE, "account state is required"
        equity = getattr(account_state, "equity_usd", None)
        last_ts = getattr(account_state, "last_update_ms", 0)
        try:
            eq = to_decimal(equity, "equity_usd")
        except DecimalValidationError as exc:
            return CODE_INVALID_ACCOUNT_STATE, sanitize_message(str(exc))
        if eq <= 0:
            return CODE_INVALID_ACCOUNT_STATE, "equity_usd must be greater than 0"
        if not isinstance(last_ts, int) or last_ts <= 0:
            return CODE_INVALID_ACCOUNT_STATE, "last_update_ms must be a positive integer"
        return None, ""

    @staticmethod
    def _validate_order(risk_decision: Any) -> Tuple[Optional[str], str]:
        coin = str(getattr(risk_decision, "coin", "") or "").strip()
        if not coin:
            return CODE_INVALID_SYMBOL, "symbol/coin is missing"
        direction = str(getattr(risk_decision, "direction", "") or "").upper()
        if direction not in _VALID_DIRECTIONS:
            return CODE_INVALID_ORDER, f"unknown direction {direction!r}"
        try:
            to_decimal(getattr(risk_decision, "approved_notional", None), "approved_notional", require_positive=True)
        except DecimalValidationError as exc:
            return CODE_INVALID_SIZE, sanitize_message(str(exc))
        try:
            to_decimal(getattr(risk_decision, "source_price", None), "source_price", require_positive=True)
        except DecimalValidationError as exc:
            return CODE_INVALID_PRICE, sanitize_message(str(exc))
        return None, ""

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _fail(tid: int, client_order_id: str, mode: ExecutionMode, code: str, reason: str) -> ExecutionResult:
        return ExecutionResult(
            tid=tid,
            client_order_id=client_order_id,
            mode=mode.value,
            outcome=GatewayOutcome.FAILED.value,
            code=code,
            reason=sanitize_message(reason),
        )

    def _finalize(self, result: ExecutionResult) -> ExecutionResult:
        self._results[result.client_order_id] = result
        self._log(result)
        return result

    @staticmethod
    def _log(result: ExecutionResult) -> None:
        logger.info(
            "[Gateway] tid=%s mode=%s outcome=%s code=%s reason=%s",
            result.tid,
            result.mode,
            result.outcome,
            result.code,
            sanitize_message(result.reason or ""),
        )