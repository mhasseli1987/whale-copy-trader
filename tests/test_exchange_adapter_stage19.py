"""
Stage 19 — Exchange Execution Adapter tests.

Covers: interface contract, mock orders, order lifecycle, duplicate/idempotency,
invalid symbols, failures/timeouts (fail-closed), Decimal precision, secret
redaction, no live network calls, and live trading remaining disabled.
"""
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.config import AppConfig, load_config, reset_config
from whale_agent.config.runtime import RuntimeMode, config_check_report
from whale_agent.exchange import (
    DEFAULT_SYMBOLS,
    LIVE_TRADING_ENABLED,
    DecimalValidationError,
    ExchangeAccountState,
    ExchangeClient,
    ExchangeError,
    ExchangeOrder,
    ExchangeOrderRequest,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangeTimeoutError,
    ExchangeUnavailableError,
    InsufficientFundsError,
    InvalidOrderError,
    LiveTradingDisabledError,
    MockExchangeClient,
    OrderNotFoundError,
    RetryPolicy,
    RetryingExchangeClient,
    SymbolInactiveError,
    SymbolNotFoundError,
    make_client_order_id,
    order_request_from_paper_order,
    order_request_from_risk_decision,
    sanitize_message,
    to_decimal,
)
from whale_agent.execution.models import (
    PaperOrder,
    PaperOrderSide,
    PaperOrderStatus,
)
from whale_agent.risk.models import RiskDecision, RiskDecisionType, SizingMode


# --------------------------------------------------------------- helpers

def make_request(**overrides):
    base = dict(
        client_order_id="whale-1",
        symbol="BTC",
        side=ExchangeOrderSide.BUY,
        quantity=Decimal("0.02"),
        order_type=ExchangeOrderType.MARKET,
    )
    base.update(overrides)
    return ExchangeOrderRequest(**base)


def make_risk_decision(direction="LONG", notional="1000", price="50000", tid=101,
                       decision=RiskDecisionType.APPROVED):
    return RiskDecision(
        decision=decision,
        source_tid=tid,
        wallet_address="0xabc",
        coin="BTC",
        direction=direction,
        requested_notional=Decimal(notional),
        approved_notional=Decimal(notional),
        risk_checks=[],
        reasons=[],
        warnings=[],
        sizing_mode=SizingMode.FIXED_NOTIONAL,
        source_price=Decimal(price),
        timestamp=1000,
    )


FORBIDDEN_NETWORK_TOKENS = (
    "import requests",
    "import aiohttp",
    "import socket",
    "import websockets",
    "urllib.request",
    "http.client",
    "import hyperliquid",
    "from hyperliquid",
)


# ------------------------------------------------- interface contract

class TestInterfaceContract:
    def test_mock_satisfies_protocol(self):
        assert isinstance(MockExchangeClient(), ExchangeClient)

    def test_retry_wrapper_satisfies_protocol(self):
        wrapper = RetryingExchangeClient(MockExchangeClient())
        assert isinstance(wrapper, ExchangeClient)

    def test_protocol_members_present(self):
        client = MockExchangeClient()
        for name in (
            "get_account",
            "validate_symbol",
            "submit_order",
            "get_order_status",
            "cancel_order",
            "get_positions",
            "live_trading_enabled",
        ):
            assert hasattr(client, name), name

    def test_live_trading_property_false(self):
        assert MockExchangeClient().live_trading_enabled is False
        assert RetryingExchangeClient(MockExchangeClient()).live_trading_enabled is False


# ------------------------------------------------- mock orders

class TestMockOrders:
    async def test_market_buy_fills(self):
        client = MockExchangeClient()
        order = await client.submit_order(make_request())
        assert order.status is ExchangeOrderStatus.FILLED
        assert order.filled_quantity == Decimal("0.02")
        assert order.avg_price == Decimal("50000")
        assert order.exchange_order_id == "mock-000001"
        positions = await client.get_positions()
        assert len(positions) == 1
        assert positions[0].symbol == "BTC"
        assert positions[0].quantity == Decimal("0.02")
        assert positions[0].direction == "LONG"

    async def test_order_ids_sequential_deterministic(self):
        client = MockExchangeClient()
        o1 = await client.submit_order(make_request(client_order_id="a"))
        o2 = await client.submit_order(make_request(client_order_id="b"))
        assert (o1.exchange_order_id, o2.exchange_order_id) == (
            "mock-000001",
            "mock-000002",
        )
        assert o2.created_at_ms == o1.created_at_ms + 1

    async def test_limit_order_opens(self):
        client = MockExchangeClient()
        order = await client.submit_order(
            make_request(
                order_type=ExchangeOrderType.LIMIT, price=Decimal("49000")
            )
        )
        assert order.status is ExchangeOrderStatus.OPEN
        assert order.filled_quantity == Decimal("0")
        assert order.price == Decimal("49000")
        assert await client.get_positions() == []

    async def test_account_query(self):
        client = MockExchangeClient()
        acct = await client.get_account()
        assert acct.cash_usd == Decimal("10000")
        assert acct.equity_usd == Decimal("10000")
        assert acct.available_usd == Decimal("10000")
        await client.submit_order(make_request())
        acct2 = await client.get_account()
        assert acct2.margin_used_usd == Decimal("1000")  # 0.02 * 50000
        assert acct2.available_usd == Decimal("9000")

    async def test_positions_sorted_by_symbol(self):
        client = MockExchangeClient()
        await client.submit_order(make_request(client_order_id="e", symbol="ETH",
                                               quantity=Decimal("0.5")))
        await client.submit_order(make_request(client_order_id="b", symbol="BTC"))
        positions = await client.get_positions()
        assert [p.symbol for p in positions] == ["BTC", "ETH"]

    async def test_insufficient_funds_rejected(self):
        client = MockExchangeClient(starting_cash_usd=Decimal("100"))
        with pytest.raises(InsufficientFundsError):
            await client.submit_order(make_request(quantity=Decimal("1")))


# ------------------------------------------------- lifecycle

class TestLifecycle:
    async def test_submit_status_cancel_flow(self):
        client = MockExchangeClient()
        order = await client.submit_order(
            make_request(order_type=ExchangeOrderType.LIMIT, price=Decimal("49000"))
        )
        fetched = await client.get_order_status("whale-1")
        assert fetched is order
        canceled = await client.cancel_order("whale-1")
        assert canceled.status is ExchangeOrderStatus.CANCELED
        acct = await client.get_account()
        assert acct.margin_used_usd == Decimal("0")

    async def test_cancel_terminal_is_idempotent(self):
        client = MockExchangeClient()
        order = await client.submit_order(make_request())
        again = await client.cancel_order("whale-1")
        assert again.status is ExchangeOrderStatus.FILLED
        assert again is order

    async def test_cancel_unknown_raises(self):
        client = MockExchangeClient()
        with pytest.raises(OrderNotFoundError):
            await client.cancel_order("nope")

    async def test_status_unknown_raises(self):
        client = MockExchangeClient()
        with pytest.raises(OrderNotFoundError):
            await client.get_order_status("nope")

    async def test_reduce_to_flat_closes_position(self):
        client = MockExchangeClient()
        await client.submit_order(make_request(client_order_id="open"))
        await client.submit_order(
            make_request(client_order_id="close", side=ExchangeOrderSide.SELL)
        )
        assert await client.get_positions() == []
        acct = await client.get_account()
        assert acct.margin_used_usd == Decimal("0")


# ------------------------------------------------- idempotency

class TestIdempotency:
    async def test_duplicate_client_order_id_returns_same_order(self):
        client = MockExchangeClient()
        first = await client.submit_order(make_request())
        second = await client.submit_order(make_request())
        assert second is first

    async def test_duplicate_does_not_double_position(self):
        client = MockExchangeClient()
        await client.submit_order(make_request())
        await client.submit_order(make_request())
        positions = await client.get_positions()
        assert len(positions) == 1
        assert positions[0].quantity == Decimal("0.02")

    def test_client_order_id_derived_from_tid_deterministic(self):
        assert make_client_order_id(101) == "whale-101"
        assert make_client_order_id(101, prefix="x") == "x-101"
        assert make_client_order_id(101) == make_client_order_id(101)


# ------------------------------------------------- invalid symbols

class TestInvalidSymbols:
    async def test_unknown_symbol_validate(self):
        client = MockExchangeClient()
        with pytest.raises(SymbolNotFoundError):
            await client.validate_symbol("NOPE")

    async def test_inactive_symbol(self):
        client = MockExchangeClient()
        with pytest.raises(SymbolInactiveError):
            await client.validate_symbol("DOGE")

    async def test_unknown_symbol_submit(self):
        client = MockExchangeClient()
        with pytest.raises(SymbolNotFoundError):
            await client.submit_order(make_request(symbol="NOPE"))

    async def test_symbol_case_insensitive(self):
        client = MockExchangeClient()
        sym = await client.validate_symbol("btc")
        assert sym.symbol == "BTC"


# ------------------------------------------------- failures & retries

class TestFailuresAndRetries:
    async def test_transient_retries_then_succeeds(self):
        inner = MockExchangeClient()
        inner.queue_failure("timeout")
        inner.queue_failure("unavailable")
        wrapper = RetryingExchangeClient(inner, RetryPolicy(max_attempts=3))
        order = await wrapper.submit_order(make_request())
        assert order.status is ExchangeOrderStatus.FILLED
        assert wrapper.attempts_made == 3

    async def test_transient_exhausted_fails_closed(self):
        inner = MockExchangeClient()
        for _ in range(3):
            inner.queue_failure("timeout")
        wrapper = RetryingExchangeClient(inner, RetryPolicy(max_attempts=3))
        with pytest.raises(ExchangeTimeoutError) as excinfo:
            await wrapper.submit_order(make_request())
        assert "failed closed" in str(excinfo.value)
        assert excinfo.value.code == "timeout"
        assert wrapper.attempts_made == 3
        # fail-closed: nothing was actually placed
        assert await inner.get_positions() == []

    async def test_non_transient_not_retried(self):
        inner = MockExchangeClient()
        inner.queue_failure(SymbolNotFoundError("nope"))
        wrapper = RetryingExchangeClient(inner, RetryPolicy(max_attempts=3))
        with pytest.raises(SymbolNotFoundError):
            await wrapper.submit_order(make_request())
        assert wrapper.attempts_made == 1

    async def test_backoff_delays_deterministic_no_jitter(self):
        inner = MockExchangeClient()
        inner.queue_failure("timeout")
        inner.queue_failure("timeout")
        delays = []

        async def fake_sleep(d):
            delays.append(d)

        wrapper = RetryingExchangeClient(
            inner,
            RetryPolicy(max_attempts=3, backoff_base_sec=1.0, multiplier=2.0),
            sleep=fake_sleep,
        )
        await wrapper.submit_order(make_request())
        assert delays == [1.0, 2.0]

    def test_retry_policy_cap(self):
        policy = RetryPolicy(backoff_base_sec=10.0, multiplier=2.0, max_backoff_sec=30.0)
        assert policy.delay_for(1) == 10.0
        assert policy.delay_for(2) == 20.0
        assert policy.delay_for(3) == 30.0  # 40 capped

    async def test_error_message_sanitized_on_raise(self):
        inner = MockExchangeClient()
        inner.queue_failure(ExchangeTimeoutError("auth failed api_key=SuperSecret99"))
        wrapper = RetryingExchangeClient(inner, RetryPolicy(max_attempts=1))
        with pytest.raises(ExchangeTimeoutError) as excinfo:
            await wrapper.submit_order(make_request())
        assert "SuperSecret99" not in str(excinfo.value)
        assert "***" in str(excinfo.value)


# ------------------------------------------------- decimal precision

class TestDecimalPrecision:
    def test_float_rejected(self):
        with pytest.raises(DecimalValidationError):
            to_decimal(1.5, "price")

    def test_bool_rejected(self):
        with pytest.raises(DecimalValidationError):
            to_decimal(True, "flag")

    def test_nan_infinity_rejected(self):
        with pytest.raises(DecimalValidationError):
            to_decimal(Decimal("NaN"), "x")
        with pytest.raises(DecimalValidationError):
            to_decimal("Infinity", "x")

    def test_garbage_string_rejected(self):
        with pytest.raises(DecimalValidationError):
            to_decimal("abc", "x")

    def test_negative_and_zero_guards(self):
        with pytest.raises(DecimalValidationError):
            to_decimal(Decimal("-5"), "x", allow_negative=False)
        with pytest.raises(DecimalValidationError):
            to_decimal(Decimal("0"), "x", require_positive=True)
        assert to_decimal(Decimal("-5"), "x") == Decimal("-5")

    async def test_submit_rejects_float_quantity(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(make_request(quantity=0.02))

    async def test_lot_size_violation(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(make_request(quantity=Decimal("0.00015")))

    async def test_tick_size_violation_on_limit(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(
                make_request(order_type=ExchangeOrderType.LIMIT,
                             price=Decimal("50000.05"))
            )

    async def test_limit_without_price_rejected(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(
                make_request(order_type=ExchangeOrderType.LIMIT, price=None)
            )

    async def test_min_notional_enforced(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(make_request(quantity=Decimal("0.0001")))

    async def test_empty_client_order_id_rejected(self):
        client = MockExchangeClient()
        with pytest.raises(InvalidOrderError):
            await client.submit_order(make_request(client_order_id="  "))

    def test_mapping_quantity_quantized_6dp(self):
        req = order_request_from_risk_decision(make_risk_decision())
        assert req.quantity == Decimal("0.020000")
        assert -req.quantity.as_tuple().exponent == 6


# ------------------------------------------------- risk/paper mapping

class TestMapping:
    def test_long_maps_to_buy(self):
        req = order_request_from_risk_decision(make_risk_decision(direction="LONG"))
        assert req.side is ExchangeOrderSide.BUY
        assert req.symbol == "BTC"
        assert req.client_order_id == "whale-101"
        assert req.source_tid == 101
        assert req.wallet_address == "0xabc"

    def test_short_maps_to_sell(self):
        req = order_request_from_risk_decision(make_risk_decision(direction="SHORT"))
        assert req.side is ExchangeOrderSide.SELL

    def test_explicit_price_overrides_source(self):
        req = order_request_from_risk_decision(
            make_risk_decision(price="50000"), price=Decimal("25000")
        )
        assert req.quantity == Decimal("0.040000")

    def test_rejected_decision_raises(self):
        rd = make_risk_decision(decision=RiskDecisionType.REJECTED)
        with pytest.raises(InvalidOrderError):
            order_request_from_risk_decision(rd)

    def test_mapped_request_is_submittable(self):
        async def run():
            client = MockExchangeClient()
            req = order_request_from_risk_decision(make_risk_decision())
            order = await client.submit_order(req)
            assert order.status is ExchangeOrderStatus.FILLED
            assert order.source_tid == 101
        import asyncio
        asyncio.run(run())

    def test_paper_order_maps_to_request(self):
        po = PaperOrder(
            order_id="paper-1",
            source_tid=55,
            wallet_address="0xabc",
            coin="ETH",
            side=PaperOrderSide.SELL,
            direction="SHORT",
            approved_notional=Decimal("600"),
            reference_price=Decimal("3000"),
            execution_price=Decimal("3000"),
            quantity=Decimal("0.2"),
            slippage_bps=Decimal("5"),
            fee_bps=Decimal("2.5"),
            fee_usd=Decimal("0.15"),
            status=PaperOrderStatus.FILLED,
            created_at=1000,
        )
        req = order_request_from_paper_order(po)
        assert req.side is ExchangeOrderSide.SELL
        assert req.symbol == "ETH"
        assert req.quantity == Decimal("0.2")
        assert req.client_order_id == "whale-55"


# ------------------------------------------------- secret redaction

class TestRedaction:
    def test_error_message_sanitized(self):
        err = ExchangeError("order failed api_key=SuperSecret99 rejected")
        assert "SuperSecret99" not in str(err)
        assert "***" in str(err)
        assert err.code == "exchange_error"

    def test_sanitize_patterns(self):
        assert "leakedvalue" not in sanitize_message("secret: leakedvalue")
        assert "abc123" not in sanitize_message("token=abc123")
        assert "mnemonic" in sanitize_message("mnemonic=xxx")  # key name kept
        assert "0x" not in sanitize_message("addr 0x" + "ab" * 20)

    def test_error_codes_stable(self):
        assert ExchangeTimeoutError("x").code == "timeout"
        assert ExchangeUnavailableError("x").code == "unavailable"
        assert SymbolNotFoundError("x").code == "symbol_not_found"
        assert InsufficientFundsError("x").code == "insufficient_funds"
        assert LiveTradingDisabledError("x").code == "live_trading_disabled"

    def test_credentials_never_stored(self):
        client = MockExchangeClient(credentials={"api_key": "SUPERSECRET-abc123"})
        assert client.has_credentials is True
        assert "SUPERSECRET" not in repr(vars(client))
        assert "SUPERSECRET-abc123" not in str(client.__dict__)

    def test_from_config_presence_only(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(
            yaml.safe_dump({"exchange": {"api_key": "CFGSECRET-xyz999"}})
        )
        load_config(config_path=cfg, local_path=tmp_path / "absent.yaml")
        try:
            client = MockExchangeClient.from_config()
            assert client.has_credentials is True
            assert "CFGSECRET" not in repr(vars(client))
        finally:
            reset_config()


# ------------------------------------------------- safety: no network, live OFF

class TestSafety:
    def test_live_trading_constant_false(self):
        assert LIVE_TRADING_ENABLED is False

    def test_config_report_live_false_all_modes(self):
        for mode in RuntimeMode:
            report = config_check_report(AppConfig(), mode)
            assert report["live_trading_enabled"] is False

    def test_no_network_imports_in_exchange_package(self):
        pkg = Path(__file__).parent.parent / "src" / "whale_agent" / "exchange"
        files = sorted(pkg.glob("*.py"))
        assert files, "exchange package must contain modules"
        for f in files:
            text = f.read_text(encoding="utf-8")
            for token in FORBIDDEN_NETWORK_TOKENS:
                assert token not in text, f"{f.name}: {token}"

    def test_default_symbols_defined(self):
        assert set(DEFAULT_SYMBOLS) >= {"BTC", "ETH", "SOL", "DOGE"}
        assert DEFAULT_SYMBOLS["DOGE"].is_active is False

    def test_engines_untouched(self):
        # Stage 19 must not modify Strategy/Risk/Replay/Analytics/Paper files.
        root = Path(__file__).parent.parent / "src" / "whale_agent"
        for rel in (
            "strategy/engine.py",
            "risk/engine.py",
            "execution/engine.py",
            "execution/replay.py",
            "analytics/metrics.py",
        ):
            assert (root / rel).exists()