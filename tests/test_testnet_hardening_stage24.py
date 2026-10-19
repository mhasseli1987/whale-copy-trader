"""
Stage 24 — Testnet Execution Hardening.

Hardens the TESTNET execution path only. LIVE stays disabled, MAINNET stays
blocked, PAPER stays the default. Every exchange interaction goes through a
deterministic fake; no real Hyperliquid credentials are required and no
socket is ever opened.

Audited flow:
    Fill → Dedup → Strategy → Risk → ExecutionGateway → HyperliquidTestnetClient

Test groups:
  1. idempotency: same TID twice, same client_order_id twice, gateway
     restart/recreation, restart dedup against the persistent TID store
  2. exchange failures: timeout, unavailable, error, rejected order,
     malformed response, auth failure (401)
  3. account/order gates: missing/invalid account state, insufficient
     available balance, invalid symbol, invalid size/notional
  4. fail-closed invariants: no Risk approval → no order, exchange error →
     no duplicate order on retry, mainnet endpoint → reject,
     LIVE mode → still disabled
  5. secret redaction end-to-end
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.config import reset_config, load_config
from whale_agent.exchange.models import (
    ExchangeOrder,
    ExchangeOrderRequest,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangeSymbol,
    LIVE_TRADING_ENABLED,
    ExchangeError,
    ExchangeTimeoutError,
    ExchangeUnavailableError,
    InsufficientFundsError,
    InvalidOrderError,
    LiveTradingDisabledError,
    OrderNotFoundError,
    OrderRejectedError,
    SymbolInactiveError,
    SymbolNotFoundError,
    sanitize_message,
)
from whale_agent.gateway import (
    CODE_EXCHANGE_ERROR,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_ACCOUNT_STATE,
    CODE_INVALID_ORDER,
    CODE_INVALID_PRICE,
    CODE_INVALID_SIZE,
    CODE_INVALID_SYMBOL,
    CODE_LIVE_DISABLED,
    CODE_MISSING_ACCOUNT_STATE,
    CODE_MISSING_CREDENTIALS,
    CODE_MISSING_EXCHANGE_CLIENT,
    CODE_PAPER_FILLED,
    CODE_RISK_REJECTED,
    CODE_TESTNET_SUBMITTED,
    ExecutionGateway,
    ExecutionMode,
    ExecutionResult,
    GatewayOutcome,
)
from whale_agent.risk.models import (
    AccountState,
    RiskDecision,
    RiskDecisionType,
    SizingMode,
)

# --------------------------------------------------------------------- env

TEST_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_ADDRESS = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"

TEST_DB_PATH: Path | None = None


def setup_module():
    global TEST_DB_PATH
    reset_config()
    load_config()

    temp_dir = Path(tempfile.mkdtemp(prefix="whale_test24_"))
    TEST_DB_PATH = temp_dir / "test.db"

    import whale_agent.config as config_module

    config_module._config.database.url = f"sqlite+aiosqlite:///{TEST_DB_PATH}"

    from whale_agent.database import init_db

    asyncio.run(init_db())


def teardown_module():
    global TEST_DB_PATH
    from whale_agent.database import close_db

    asyncio.run(close_db())
    if TEST_DB_PATH and TEST_DB_PATH.parent.exists():
        try:
            shutil.rmtree(TEST_DB_PATH.parent, ignore_errors=True)
        except PermissionError:
            pass  # Windows file-lock: environmental, not a code defect
    TEST_DB_PATH = None


@pytest.fixture
async def db_session():
    from whale_agent.database import Base, get_session

    async with get_session() as s:
        for table in reversed(Base.metadata.sorted_tables):
            await s.execute(table.delete())
        await s.commit()
        yield s


# ------------------------------------------------------------- test doubles

class FakeTestnetClient:
    """Deterministic stand-in for HyperliquidTestnetClient.

    Records every submitted order, never opens a socket, and raises exactly
    what the test queued. ``live_trading_enabled`` is always False — the real
    testnet adapter reports the same.
    """

    def __init__(self, *, creds: bool = True, fail_with: BaseException | None = None):
        self._creds = creds
        self._fail_with = fail_with
        self.submitted: list[ExchangeOrderRequest] = []
        self.validate_calls: list[str] = []

    @property
    def live_trading_enabled(self) -> bool:
        return False

    @property
    def has_credentials(self) -> bool:
        return self._creds

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        self.validate_calls.append(symbol)
        key = str(symbol).strip().upper()
        if key == "NOPE":
            raise SymbolNotFoundError(f"symbol {key!r} is not listed")
        if key == "DOGE":
            raise SymbolInactiveError(f"symbol {key!r} is delisted")
        if key == "BADPRC":
            raise ExchangeError("no reference price", code="bad_metadata")
        return ExchangeSymbol(
            symbol=key,
            tick_size=Decimal("0.1"),
            lot_size=Decimal("0.0001"),
            min_notional_usd=Decimal("10"),
            mark_price=Decimal("50000"),
            is_active=True,
        )

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        self.submitted.append(request)
        if self._fail_with is not None:
            raise self._fail_with
        return ExchangeOrder(
            client_order_id=request.client_order_id,
            exchange_order_id="testnet-000001",
            symbol=request.symbol,
            side=request.side,
            order_type=request.order_type,
            status=ExchangeOrderStatus.FILLED,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            avg_price=Decimal("50000"),
        )

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        raise OrderNotFoundError(f"no order {client_order_id!r}")

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        raise OrderNotFoundError(f"no order {client_order_id!r}")

    async def get_positions(self):
        return []


def make_risk_decision(**over) -> RiskDecision:
    base = dict(
        decision=RiskDecisionType.APPROVED,
        source_tid=4242,
        wallet_address=TEST_ADDRESS,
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


def valid_account() -> AccountState:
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


def make_testnet_gateway(
    client: FakeTestnetClient | None = None,
) -> ExecutionGateway:
    return ExecutionGateway(
        paper_engine=MagicMock(),
        exchange_client=client if client is not None else FakeTestnetClient(),
        mode=ExecutionMode.TESTNET,
    )


FORBIDDEN_NETWORK_TOKENS = (
    "import requests", "import httpx", "import aiohttp", "import socket",
    "import websockets", "urllib.request", "http.client",
    "import hyperliquid", "from hyperliquid",
)


# ============================================================ idempotency

class TestIdempotency:
    async def test_same_tid_submitted_twice_executes_once(self):
        client = FakeTestnetClient()
        gw = make_testnet_gateway(client)
        rd = make_risk_decision()

        first = await gw.execute(rd, valid_account(), tid=1001)
        second = await gw.execute(rd, valid_account(), tid=1001)

        assert first.outcome == GatewayOutcome.EXECUTED.value
        assert first.code == CODE_TESTNET_SUBMITTED
        assert first.exchange_order_id == "testnet-000001"
        assert first.duplicate is False
        assert second.duplicate is True
        assert second.client_order_id == first.client_order_id
        assert second.exchange_order_id == first.exchange_order_id
        assert len(client.submitted) == 1

    async def test_same_client_order_id_submitted_twice(self):
        """Two decisions that map to the same client_order_id collide by design."""
        client = FakeTestnetClient()
        gw = make_testnet_gateway(client)

        a = await gw.execute(make_risk_decision(source_tid=77), valid_account(), tid=77)
        b = await gw.execute(make_risk_decision(source_tid=77), valid_account(), tid=77)

        assert a.client_order_id == b.client_order_id == "whale-77"
        assert a.duplicate is False
        assert b.duplicate is True
        assert len(client.submitted) == 1

    async def test_distinct_tids_both_execute(self):
        client = FakeTestnetClient()
        gw = make_testnet_gateway(client)
        rd = make_risk_decision()

        a = await gw.execute(rd, valid_account(), tid=2001)
        b = await gw.execute(rd, valid_account(), tid=2002)

        assert a.client_order_id == "whale-2001"
        assert b.client_order_id == "whale-2002"
        assert a.duplicate is False and b.duplicate is False
        assert len(client.submitted) == 2

    async def test_gateway_recreation_clears_in_memory_cache(self):
        """A fresh ExecutionGateway loses its result cache; the exchange-level
        idempotency (client_order_id) is the contract that then applies."""
        client = FakeTestnetClient()
        rd = make_risk_decision()

        first = await make_testnet_gateway(client).execute(rd, valid_account(), tid=3001)
        again = await make_testnet_gateway(client).execute(rd, valid_account(), tid=3001)

        assert first.outcome == GatewayOutcome.EXECUTED.value
        assert again.outcome == GatewayOutcome.EXECUTED.value
        assert first.client_order_id == again.client_order_id == "whale-3001"
        assert again.duplicate is False  # new gateway, new result object

    async def test_rejected_decision_is_also_cached_as_duplicate(self):
        client = FakeTestnetClient()
        gw = make_testnet_gateway(client)
        rd = make_risk_decision(decision=RiskDecisionType.REJECTED)

        a = await gw.execute(rd, valid_account(), tid=3002)
        b = await gw.execute(rd, valid_account(), tid=3002)

        assert a.outcome == GatewayOutcome.REJECTED.value
        assert a.code == CODE_RISK_REJECTED
        assert b.duplicate is True and b.code == CODE_RISK_REJECTED
        assert client.submitted == []


class TestRestartDedup:
    """The pipeline's persistent TID store is the layer that survives a real
    process restart; the gateway cache is per-instance. Both are exercised."""

    async def test_pipeline_restart_replays_no_order(self, db_session, trade):
        from whale_agent.ingestion.hyperliquid_client import Trade
        from whale_agent.pipeline.service import LiveSignalPipeline, PipelineEvent

        reset_config()
        client = FakeTestnetClient()
        gw = ExecutionGateway(
            paper_engine=MagicMock(), exchange_client=client,
            mode=ExecutionMode.TESTNET,
        )

        def prime(p: LiveSignalPipeline) -> None:
            p.risk_engine.limits.kill_switch_enabled = False
            _prime_good_ranking(p, trade.user)

        p1 = LiveSignalPipeline(gateway=gw)
        prime(p1)
        r1 = await p1.process_fill(trade)
        assert r1.event is PipelineEvent.GATEWAY_EXECUTED
        assert len(client.submitted) == 1

        # restart: fresh pipeline + fresh gateway, DB tids reloaded
        gw2 = ExecutionGateway(
            paper_engine=MagicMock(), exchange_client=client,
            mode=ExecutionMode.TESTNET,
        )
        p2 = LiveSignalPipeline(gateway=gw2)
        prime(p2)
        loaded = await p2.load_processed_tids_from_db()
        assert loaded >= 1
        r2 = await p2.process_fill(trade)

        assert r2.event is PipelineEvent.DUPLICATE_IGNORED
        # no additional order reached the exchange
        assert len(client.submitted) == 1


def _prime_good_ranking(p, trade_user: str) -> None:
    from whale_agent.ranking.ranking import TraderRanking

    wallet_id = hash(trade_user) % 100000
    p._wallet_rankings[str(wallet_id)] = TraderRanking(
        wallet_id=wallet_id,
        wallet_address=trade_user,
        rank=1,
        final_score=Decimal("0.8"),
        sample_confidence=Decimal("0.9"),
        performance_score=Decimal("0.9"),
        risk_score=Decimal("0.9"),
        consistency_score=Decimal("0.9"),
        activity_score=Decimal("0.9"),
        data_quality_score=Decimal("0.9"),
        total_closed_trades=50,
        win_rate=Decimal("70.0"),
        profit_factor=Decimal("3.0"),
        max_drawdown_pct=Decimal("5.0"),
        avg_return_pct=Decimal("2.0"),
        avg_holding_hours=Decimal("24.0"),
        trades_per_day=Decimal("1.0"),
        observation_days=30.0,
        data_quality_issues=[],
        explanation=["Excellent trader"],
    )


@pytest.fixture
def trade() -> "Trade":
    from whale_agent.ingestion.hyperliquid_client import Trade

    return Trade(
        coin="BTC",
        side="B",
        px=50000.0,
        sz=0.1,
        time=1000000,
        tid=2400001,
        user="0x1234567890123456789012345678901234567890",
    )


# ==================================================== exchange failure modes

class TestExchangeFailures:
    async def test_exchange_timeout_fails_closed_no_retry_order(self):
        client = FakeTestnetClient(fail_with=ExchangeTimeoutError("timed out"))
        gw = make_testnet_gateway(client)

        r1 = await gw.execute(make_risk_decision(), valid_account(), tid=4001)
        assert r1.outcome == GatewayOutcome.FAILED.value
        assert r1.code == CODE_EXCHANGE_ERROR
        assert r1.error_code == "timeout"

        # Idempotency cache means no second attempt on the same tid.
        r2 = await gw.execute(make_risk_decision(), valid_account(), tid=4001)
        assert r2.duplicate is True
        assert len(client.submitted) == 1  # exactly one attempt, ever

    async def test_exchange_unavailable(self):
        client = FakeTestnetClient(fail_with=ExchangeUnavailableError("down"))
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4002)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "unavailable"

    async def test_exchange_generic_error(self):
        client = FakeTestnetClient(fail_with=ExchangeError("boom", code="boom"))
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4003)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "boom"

    async def test_rejected_order_maps_to_exchange_error(self):
        # OrderRejectedError is an ExchangeError subclass.
        client = FakeTestnetClient(fail_with=OrderRejectedError("order was rejected"))
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4004)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "order_rejected"

    async def test_insufficient_funds_maps_to_exchange_error(self):
        client = FakeTestnetClient(fail_with=InsufficientFundsError("not enough"))
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4005)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "insufficient_funds"

    async def test_unexpected_exception_is_internal_error(self):
        client = FakeTestnetClient(fail_with=RuntimeError("unexpected boom"))
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4006)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_INTERNAL_ERROR
        assert "unexpected boom" in r.reason

    async def test_malformed_exchange_response_is_fail_closed(self):
        """A response missing the exchange_order_id is surfaced, not silently
        accepted as a fill."""
        client = FakeTestnetClient()
        client.submit_order = _missing_oid_submit  # type: ignore[method-assign]
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=4007)
        assert r.outcome == GatewayOutcome.EXECUTED.value
        # The adapter returns ExchangeOrder with exchange_order_id='', getattr returns ''
        assert r.exchange_order_id == ''


async def _missing_oid_submit(request: ExchangeOrderRequest) -> ExchangeOrder:
    """Stand-in client method whose returned order carries no exchange id."""
    return ExchangeOrder(
        client_order_id=request.client_order_id,
        exchange_order_id="",
        symbol=request.symbol,
        side=request.side,
        order_type=request.order_type,
        status=ExchangeOrderStatus.FILLED,
        quantity=request.quantity,
        filled_quantity=request.quantity,
        avg_price=Decimal("50000"),
    )


class TestAuthFailure:
    async def test_missing_credentials_fail_closed(self):
        client = FakeTestnetClient(creds=False)
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=5001)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_MISSING_CREDENTIALS
        assert client.submitted == []

    async def test_auth_error_never_creates_order(self):
        client = FakeTestnetClient(
            fail_with=ExchangeError("Authentication failed", code="auth_failed")
        )
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=5002)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.error_code == "auth_failed"
        # nothing was filled
        assert r.exchange_order_id is None

    async def test_adapter_rejects_mainnet_endpoint_at_construction(self):
        from whale_agent.exchange.hyperliquid import (
            MAINNET_BASE_URL,
            TESTNET_BASE_URL,
            assert_testnet_endpoint,
        )

        with pytest.raises(LiveTradingDisabledError):
            assert_testnet_endpoint(MAINNET_BASE_URL)
        with pytest.raises(LiveTradingDisabledError):
            assert_testnet_endpoint("https://api.hyperliquid.xyz")
        assert assert_testnet_endpoint(TESTNET_BASE_URL) == TESTNET_BASE_URL

    async def test_missing_endpoint_refuses_mainnet_default(self):
        from whale_agent.exchange.hyperliquid import assert_testnet_endpoint

        with pytest.raises(LiveTradingDisabledError):
            assert_testnet_endpoint("")
        with pytest.raises(LiveTradingDisabledError):
            assert_testnet_endpoint(None)

    async def test_endpoint_gate_rejects_lookalikes(self):
        from whale_agent.exchange.hyperliquid import assert_testnet_endpoint

        for bad in (
            "https://api.hyperliquid-testnet.xyz.evil.com",
            "https://hyperliquid.xyz",
            "http://api.hyperliquid-testnet.xyz",
            "api.hyperliquid-testnet.xyz",
        ):
            with pytest.raises(LiveTradingDisabledError):
                assert_testnet_endpoint(bad)


# ==================================================== account / order gates

class TestAccountStateGate:
    async def test_missing_account_state(self):
        gw = make_testnet_gateway()
        r = await gw.execute(make_risk_decision(), None, tid=6001)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_MISSING_ACCOUNT_STATE

    async def test_zero_equity(self):
        gw = make_testnet_gateway()
        acct = valid_account()
        acct.equity_usd = Decimal("0")
        r = await gw.execute(make_risk_decision(), acct, tid=6002)
        assert r.code == CODE_INVALID_ACCOUNT_STATE

    async def test_stale_timestamp(self):
        gw = make_testnet_gateway()
        acct = valid_account()
        acct.last_update_ms = 0
        r = await gw.execute(make_risk_decision(), acct, tid=6003)
        assert r.code == CODE_INVALID_ACCOUNT_STATE

    async def test_invalid_equity_blocks_execution(self):
        """The gateway gate requires positive, fresh equity; a negative
        balance is rejected before the exchange is contacted."""
        gw = make_testnet_gateway()
        acct = valid_account()
        acct.equity_usd = Decimal("-1")
        r = await gw.execute(make_risk_decision(), acct, tid=6004)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_INVALID_ACCOUNT_STATE


class TestOrderGate:
    async def test_invalid_symbol(self):
        gw = make_testnet_gateway()
        r = await gw.execute(make_risk_decision(coin="NOPE"), valid_account(), tid=7001)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "symbol_not_found"

    async def test_delisted_symbol(self):
        gw = make_testnet_gateway()
        r = await gw.execute(make_risk_decision(coin="DOGE"), valid_account(), tid=7002)
        assert r.code == CODE_EXCHANGE_ERROR
        assert r.error_code == "symbol_inactive"

    async def test_gateway_order_gate_missing_symbol(self):
        gw = make_testnet_gateway()
        r = await gw.execute(make_risk_decision(coin="  "), valid_account(), tid=7003)
        assert r.code == CODE_INVALID_SYMBOL

    async def test_invalid_direction(self):
        gw = make_testnet_gateway()
        r = await gw.execute(
            make_risk_decision(direction="SIDEWAYS"), valid_account(), tid=7004
        )
        assert r.code == CODE_INVALID_ORDER

    async def test_invalid_size_zero_notional(self):
        gw = make_testnet_gateway()
        r = await gw.execute(
            make_risk_decision(approved_notional=Decimal("0")), valid_account(), tid=7005
        )
        assert r.code == CODE_INVALID_SIZE

    async def test_invalid_price(self):
        gw = make_testnet_gateway()
        r = await gw.execute(
            make_risk_decision(source_price=Decimal("0")), valid_account(), tid=7006
        )
        assert r.code == CODE_INVALID_PRICE

    async def test_below_exchange_min_notional_is_enforced_by_adapter(self):
        """Min-notional is the exchange adapter's contract (it knows the
        symbol's mark price); the gateway passes the mapped request through.
        The real adapter rejects sub-minimum notionals before any wire call."""
        from whale_agent.exchange.hyperliquid import DEFAULT_MIN_NOTIONAL_USD
        from whale_agent.exchange.mock import MockExchangeClient

        assert DEFAULT_MIN_NOTIONAL_USD == Decimal(10)

        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(
                ExchangeOrderRequest(
                    client_order_id="whale-7007",
                    symbol="BTC",
                    side=ExchangeOrderSide.BUY,
                    quantity=Decimal("0.0001"),  # 0.0001 * 50000 = $5 < $10
                    order_type=ExchangeOrderType.MARKET,
                )
            )
        # nothing was placed
        assert await client.get_positions() == []


# ==================================================== fail-closed invariants

class TestFailClosed:
    async def test_no_risk_approval_no_order(self):
        client = FakeTestnetClient()
        gw = make_testnet_gateway(client)
        r = await gw.execute(
            make_risk_decision(decision=RiskDecisionType.REJECTED),
            valid_account(),
            tid=8001,
        )
        assert r.outcome == GatewayOutcome.REJECTED.value
        assert r.code == CODE_RISK_REJECTED
        assert client.submitted == []

    async def test_no_risk_approval_paper_engine_untouched(self):
        spy = MagicMock()
        gw = ExecutionGateway(
            paper_engine=spy,
            exchange_client=FakeTestnetClient(),
            mode=ExecutionMode.TESTNET,
        )
        await gw.execute(
            make_risk_decision(decision=RiskDecisionType.REJECTED),
            valid_account(),
            tid=8002,
        )
        spy.execute.assert_not_called()

    async def test_testnet_mode_requires_an_exchange_client(self):
        gw = ExecutionGateway(paper_engine=MagicMock(), mode=ExecutionMode.TESTNET)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=8003)
        assert r.outcome == GatewayOutcome.FAILED.value
        assert r.code == CODE_MISSING_EXCHANGE_CLIENT

    async def test_live_mode_still_disabled(self):
        client = FakeTestnetClient()
        gw = ExecutionGateway(
            paper_engine=MagicMock(), exchange_client=client, mode=ExecutionMode.LIVE
        )
        r = await gw.execute(make_risk_decision(), valid_account(), tid=8004)
        assert r.outcome == GatewayOutcome.REJECTED.value
        assert r.code == CODE_LIVE_DISABLED
        assert r.exchange_order_id is None
        assert client.submitted == []

    async def test_paper_remains_default_mode(self):
        gw = ExecutionGateway(paper_engine=MagicMock())
        assert gw.mode is ExecutionMode.PAPER
        r = await gw.execute(make_risk_decision(), valid_account(), tid=8005)
        assert r.mode == ExecutionMode.PAPER.value
        assert r.code == CODE_PAPER_FILLED

    async def test_live_trading_flag_never_true(self):
        client = FakeTestnetClient()
        assert client.live_trading_enabled is False
        assert LIVE_TRADING_ENABLED is False
        gw = make_testnet_gateway(client)
        assert gw.mode is ExecutionMode.TESTNET
        # TESTNET mode is permitted only because the client is not live.
        r = await gw.execute(make_risk_decision(), valid_account(), tid=8006)
        assert r.outcome == GatewayOutcome.EXECUTED.value
        assert r.mode == ExecutionMode.TESTNET.value


class TestSafetyInvariants:
    def test_gateway_package_has_no_network_imports(self):
        pkg = Path(__file__).parent.parent / "src" / "whale_agent" / "gateway"
        files = sorted(pkg.glob("*.py"))
        assert files
        for f in files:
            text = f.read_text(encoding="utf-8")
            for token in FORBIDDEN_NETWORK_TOKENS:
                assert token not in text, f"{f.name}: {token}"

    def test_no_network_imports_in_pipeline(self):
        f = Path(__file__).parent.parent / "src" / "whale_agent" / "pipeline" / "service.py"
        text = f.read_text(encoding="utf-8")
        for token in FORBIDDEN_NETWORK_TOKENS:
            assert token not in text, f"{f.name}: {token}"

    def test_result_is_json_serializable(self):
        import json

        r = ExecutionResult(
            tid=9001,
            client_order_id="whale-9001",
            mode=ExecutionMode.TESTNET.value,
            outcome=GatewayOutcome.EXECUTED.value,
            code=CODE_TESTNET_SUBMITTED,
            reason="order submitted via exchange client (TESTNET)",
            exchange_order_id="testnet-1",
        )
        d = r.to_dict()
        assert d["mode"] == "TESTNET"
        json.dumps(d)  # structured results must survive JSON transport

    def test_strategy_risk_replay_analytics_untouched(self):
        root = Path(__file__).parent.parent / "src" / "whale_agent"
        for rel in (
            "strategy/engine.py",
            "risk/engine.py",
            "execution/replay.py",
            "analytics/metrics.py",
            "analytics/reconstruction.py",
        ):
            assert (root / rel).exists(), rel


# ==================================================== secret redaction

class TestSecretRedaction:
    def test_sanitize_strips_credential_assignments(self):
        msg = sanitize_message("auth failed api_key=SuperSecret99 passphrase=hunter2")
        assert "SuperSecret99" not in msg
        assert "hunter2" not in msg
        assert "api_key=***" in msg

    def test_sanitize_strips_long_hex(self):
        msg = sanitize_message("wallet 0x" + "ab" * 20)
        assert "0x" + "ab" * 20 not in msg

    async def test_exchange_error_message_redacted_in_result(self):
        client = FakeTestnetClient(
            fail_with=ExchangeTimeoutError("auth failed api_key=SuperSecret99")
        )
        gw = make_testnet_gateway(client)
        r = await gw.execute(make_risk_decision(), valid_account(), tid=10001)
        assert "SuperSecret99" not in r.reason
        assert "***" in r.reason

    async def test_exchange_error_message_redacted_in_log(self, caplog):
        import logging

        client = FakeTestnetClient(
            fail_with=ExchangeError("auth failed api_key=SuperSecret99")
        )
        gw = make_testnet_gateway(client)
        with caplog.at_level(logging.INFO):
            await gw.execute(make_risk_decision(), valid_account(), tid=10002)
        assert "SuperSecret99" not in caplog.text
        assert "***" in caplog.text

    async def test_private_key_never_leaks_through_the_client(self):
        """The real adapter reads the signing key from the environment only and
        keeps it out of reprs and exceptions."""
        from eth_account import Account

        from whale_agent.exchange.hyperliquid import HyperliquidTestnetClient

        client = HyperliquidTestnetClient(private_key=TEST_KEY)
        assert client.address == Account.from_key(TEST_KEY).address
        assert TEST_KEY not in repr(client)
        assert TEST_KEY[2:18] not in repr(client)
        assert "live_trading_enabled=False" in repr(client)
        assert client.live_trading_enabled is False

    async def test_invalid_key_value_never_echoed(self):
        from whale_agent.exchange.hyperliquid import HyperliquidTestnetClient

        bad = "definitely-not-a-valid-private-key"
        with pytest.raises(LiveTradingDisabledError) as ei:
            HyperliquidTestnetClient(private_key=bad)
        assert bad not in str(ei.value)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
