"""
Stage 20 — Execution Gateway tests.

Covers: paper routing, live rejection, risk rejection, missing/invalid account
state, invalid order, exchange error, idempotency, duplicate prevention,
deterministic results, secret redaction, no network calls, default PAPER mode.
"""
import logging
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.config import reset_config
from whale_agent.exchange.models import (
    ExchangeOrder,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangeSymbol,
    ExchangeTimeoutError,
    SymbolNotFoundError,
)
from whale_agent.gateway import (
    CODE_EXCHANGE_ERROR,
    CODE_INVALID_ACCOUNT_STATE,
    CODE_INVALID_ORDER,
    CODE_INVALID_PRICE,
    CODE_INVALID_SIZE,
    CODE_INVALID_SYMBOL,
    CODE_LIVE_DISABLED,
    CODE_LIVE_SUBMITTED,
    CODE_MISSING_ACCOUNT_STATE,
    CODE_MISSING_EXCHANGE_CLIENT,
    CODE_PAPER_FILLED,
    CODE_RISK_REJECTED,
    ExecutionGateway,
    ExecutionMode,
    GatewayOutcome,
)
from whale_agent.risk.models import AccountState, RiskDecision, RiskDecisionType, SizingMode


FORBIDDEN_NETWORK_TOKENS = (
    "import requests", "import httpx", "import aiohttp", "import socket",
    "import websockets", "urllib.request", "http.client",
    "import hyperliquid", "from hyperliquid",
)


# --------------------------------------------------------------- helpers

def make_risk_decision(**over):
    base = dict(
        decision=RiskDecisionType.APPROVED,
        source_tid=501,
        wallet_address="0xabc",
        coin="BTC",
        direction="LONG",
        requested_notional=Decimal("1000"),
        approved_notional=Decimal("1000"),
        risk_checks=[],
        reasons=[],
        warnings=[],
        sizing_mode=SizingMode.FIXED_NOTIONAL,
        source_price=Decimal("50000"),
        timestamp=1000,
    )
    base.update(over)
    return RiskDecision(**base)


def valid_account():
    return AccountState(
        equity_usd=Decimal("10000"),
        total_exposure_usd=Decimal("0"),
        daily_pnl_usd=Decimal("0"),
        current_drawdown_pct=Decimal("0"),
        open_positions={},
        trader_exposures={},
        position_count=0,
        available_leverage=3,
        last_update_ms=1000,
    )


def paper_gateway(equity: str = "10000"):
    reset_config()
    from whale_agent.execution.engine import PaperExecutionEngine

    engine = PaperExecutionEngine()
    # این تست به سرمایهٔ ۱۰٬۰۰۰ دلاری نیاز دارد و نباید به عدد داخل
    # config.yaml (که برای کاربر ۱۰۰ دلار است) وابسته باشد.
    engine.portfolio.equity_usd = Decimal(equity)
    engine.portfolio.starting_equity_usd = Decimal(equity)
    engine.portfolio.cash_usd = Decimal(equity)
    return ExecutionGateway(paper_engine=engine)


class StubLiveClient:
    """Test-only client that reports live trading ENABLED, to exercise the
    live routing/error mapping. Never used for real execution."""

    def __init__(self, *, creds=True, symbol_ok=True, submit_error=None):
        self._creds = creds
        self._symbol_ok = symbol_ok
        self._submit_error = submit_error
        self.submitted = []

    @property
    def live_trading_enabled(self):
        return True

    @property
    def has_credentials(self):
        return self._creds

    async def validate_symbol(self, symbol):
        if not self._symbol_ok:
            raise SymbolNotFoundError(f"unknown symbol {symbol!r}")
        return ExchangeSymbol(symbol=str(symbol).upper())

    async def submit_order(self, request):
        self.submitted.append(request)
        if self._submit_error is not None:
            raise self._submit_error
        return ExchangeOrder(
            client_order_id=request.client_order_id,
            exchange_order_id="stub-000001",
            symbol=request.symbol,
            side=request.side,
            order_type=request.order_type,
            status=ExchangeOrderStatus.FILLED,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            avg_price=Decimal("50000"),
        )


# --------------------------------------------------------------- defaults

class TestDefaults:
    def test_default_mode_is_paper(self):
        gw = ExecutionGateway(paper_engine=MagicMock())
        assert gw.mode is ExecutionMode.PAPER

    def test_mode_parse(self):
        assert ExecutionMode.parse("live") is ExecutionMode.LIVE
        assert ExecutionMode.parse("PAPER") is ExecutionMode.PAPER
        with pytest.raises(ValueError):
            ExecutionMode.parse("bogus")


# --------------------------------------------------------------- routing

class TestPaperRouting:
    async def test_paper_executes_via_engine(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.outcome == GatewayOutcome.EXECUTED.value
        assert res.code == CODE_PAPER_FILLED
        assert res.mode == ExecutionMode.PAPER.value
        assert res.paper_order_id and res.paper_order_id.startswith("paper_")

    async def test_paper_engine_receives_decision(self):
        spy = MagicMock()
        spy.execute.return_value = MagicMock(is_filled=True, order_id="paper_x", notes="")
        gw = ExecutionGateway(paper_engine=spy)
        rd = make_risk_decision()
        res = await gw.execute(rd, valid_account())
        assert res.code == CODE_PAPER_FILLED
        spy.execute.assert_called_once_with(rd)


class TestLiveRejection:
    async def test_live_rejected_while_disabled(self):
        from whale_agent.exchange.mock import MockExchangeClient
        gw = ExecutionGateway(paper_engine=MagicMock(), exchange_client=MockExchangeClient(), mode="LIVE")
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.outcome == GatewayOutcome.REJECTED.value
        assert res.code == CODE_LIVE_DISABLED
        assert res.exchange_order_id is None

    async def test_live_without_client_fails_closed(self):
        gw = ExecutionGateway(paper_engine=MagicMock(), exchange_client=None, mode="LIVE")
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.outcome == GatewayOutcome.FAILED.value
        assert res.code == CODE_MISSING_EXCHANGE_CLIENT


class TestExchangeErrorMapping:
    async def test_live_submit_error(self):
        stub = StubLiveClient(submit_error=ExchangeTimeoutError("api_key=SuperSecret99 timed out"))
        gw = ExecutionGateway(paper_engine=MagicMock(), exchange_client=stub, mode="LIVE")
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.outcome == GatewayOutcome.FAILED.value
        assert res.code == CODE_EXCHANGE_ERROR
        assert res.error_code == "timeout"
        assert "SuperSecret99" not in res.reason

    async def test_live_symbol_error(self):
        stub = StubLiveClient(symbol_ok=False)
        gw = ExecutionGateway(paper_engine=MagicMock(), exchange_client=stub, mode="LIVE")
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.code == CODE_EXCHANGE_ERROR
        assert res.error_code == "symbol_not_found"

    async def test_live_success_path_mapping(self):
        stub = StubLiveClient()
        gw = ExecutionGateway(paper_engine=MagicMock(), exchange_client=stub, mode="LIVE")
        res = await gw.execute(make_risk_decision(), valid_account())
        assert res.outcome == GatewayOutcome.EXECUTED.value
        assert res.code == CODE_LIVE_SUBMITTED
        assert res.exchange_order_id == "stub-000001"
        assert len(stub.submitted) == 1


# --------------------------------------------------------------- gates

class TestRiskGate:
    async def test_rejected_decision_not_executed(self):
        spy = MagicMock()
        gw = ExecutionGateway(paper_engine=spy)
        res = await gw.execute(make_risk_decision(decision=RiskDecisionType.REJECTED, reasons=["kill switch"]), valid_account())
        assert res.outcome == GatewayOutcome.REJECTED.value
        assert res.code == CODE_RISK_REJECTED
        spy.execute.assert_not_called()


class TestAccountStateGate:
    async def test_missing_account_state(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(), None)
        assert res.outcome == GatewayOutcome.FAILED.value
        assert res.code == CODE_MISSING_ACCOUNT_STATE

    async def test_invalid_equity(self):
        gw = paper_gateway()
        acct = valid_account()
        acct.equity_usd = Decimal("0")
        res = await gw.execute(make_risk_decision(), acct)
        assert res.code == CODE_INVALID_ACCOUNT_STATE

    async def test_invalid_timestamp(self):
        gw = paper_gateway()
        acct = valid_account()
        acct.last_update_ms = 0
        res = await gw.execute(make_risk_decision(), acct)
        assert res.code == CODE_INVALID_ACCOUNT_STATE


class TestOrderGate:
    async def test_empty_symbol(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(coin="  "), valid_account())
        assert res.code == CODE_INVALID_SYMBOL

    async def test_bad_direction(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(direction="SIDEWAYS"), valid_account())
        assert res.code == CODE_INVALID_ORDER

    async def test_zero_notional(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(approved_notional=Decimal("0")), valid_account())
        assert res.code == CODE_INVALID_SIZE

    async def test_float_price(self):
        gw = paper_gateway()
        res = await gw.execute(make_risk_decision(source_price=50000.0), valid_account())
        assert res.code == CODE_INVALID_PRICE


# --------------------------------------------------------------- idempotency

class TestIdempotency:
    async def test_duplicate_returns_cached_and_executes_once(self):
        spy = MagicMock()
        spy.execute.return_value = MagicMock(is_filled=True, order_id="paper_dup", notes="")
        gw = ExecutionGateway(paper_engine=spy)
        first = await gw.execute(make_risk_decision(source_tid=777), valid_account())
        second = await gw.execute(make_risk_decision(source_tid=777), valid_account())
        assert first.duplicate is False
        assert second.duplicate is True
        assert second.code == first.code
        assert second.paper_order_id == first.paper_order_id
        assert spy.execute.call_count == 1

    async def test_rejected_decision_also_idempotent(self):
        spy = MagicMock()
        gw = ExecutionGateway(paper_engine=spy)
        rd = make_risk_decision(source_tid=888, decision=RiskDecisionType.REJECTED)
        a = await gw.execute(rd, valid_account())
        b = await gw.execute(rd, valid_account())
        assert a.code == CODE_RISK_REJECTED
        assert b.duplicate is True and b.code == CODE_RISK_REJECTED
        spy.execute.assert_not_called()


class TestDeterminism:
    async def test_two_fresh_gateways_agree(self):
        # Gateway-controlled fields must be identical. paper_order_id is
        # uuid-based inside the UNCHANGED Stage 8 engine, so it is compared
        # only for shape/presence, not value.
        rd = make_risk_decision(source_tid=999)
        r1 = await paper_gateway().execute(rd, valid_account())
        r2 = await paper_gateway().execute(make_risk_decision(source_tid=999), valid_account())
        d1, d2 = r1.to_dict(), r2.to_dict()
        for key in d1:
            if key in ("paper_order_id", "exchange_order_id"):
                continue
            assert d1[key] == d2[key], key
        assert d1["duplicate"] is False
        assert d1["paper_order_id"].startswith("paper_")
        assert d2["paper_order_id"].startswith("paper_")


# --------------------------------------------------------------- redaction & safety

class TestSecretRedaction:
    async def test_reason_redacted_in_result_and_log(self, caplog):
        gw = paper_gateway()
        rd = make_risk_decision(
            decision=RiskDecisionType.REJECTED,
            reasons=["auth failed api_key=SuperSecret99"],
        )
        with caplog.at_level(logging.INFO):
            res = await gw.execute(rd, valid_account())
        assert "SuperSecret99" not in res.reason
        assert "***" in res.reason
        assert "SuperSecret99" not in caplog.text
        assert "***" in caplog.text


class TestNoNetwork:
    def test_gateway_package_has_no_network_imports(self):
        pkg = Path(__file__).parent.parent / "src" / "whale_agent" / "gateway"
        files = sorted(pkg.glob("*.py"))
        assert files
        for f in files:
            text = f.read_text(encoding="utf-8")
            for token in FORBIDDEN_NETWORK_TOKENS:
                assert token not in text, f"{f.name}: {token}"

    def test_live_trading_never_enabled(self):
        from whale_agent.exchange.models import LIVE_TRADING_ENABLED
        assert LIVE_TRADING_ENABLED is False


class TestEnginesUntouched:
    def test_upstream_modules_present(self):
        root = Path(__file__).parent.parent / "src" / "whale_agent"
        for rel in (
            "strategy/engine.py", "risk/engine.py", "execution/engine.py",
            "execution/replay.py", "analytics/metrics.py",
        ):
            assert (root / rel).exists()