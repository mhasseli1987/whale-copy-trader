"""
Stage 22 — Hyperliquid TESTNET adapter tests.

Every HTTP interaction is faked with ``httpx.MockTransport``; no test ever
opens a socket, and no test submits a real order. The suite proves:

  * the endpoint gate accepts only the testnet host and rejects mainnet,
  * credentials come from the environment only and never leak into logs,
    reprs, or exception messages,
  * auth / account / symbol / order-lifecycle / cancel mapping,
  * fail-closed behaviour on 4xx/5xx/timeout/transport errors,
  * bounded retries via the Stage 19 ``RetryingExchangeClient``,
  * exchange precision (lot truncation) and minimum-notional enforcement,
  * secret redaction,
  * deterministic client-order-id -> cloid mapping.
"""
from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from eth_account import Account

from whale_agent.exchange.base import (
    ExchangeClient,
    RetryingExchangeClient,
    RetryPolicy,
)
from whale_agent.exchange.hyperliquid import (
    ENV_BASE_URL,
    ENV_PRIVATE_KEY,
    MAINNET_BASE_URL,
    TESTNET_BASE_URL,
    TESTNET_HOST,
    HyperliquidTestnetClient,
    assert_testnet_endpoint,
    cloid_from_client_order_id,
)
from whale_agent.exchange.models import (
    ExchangeError,
    ExchangeOrderRequest,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangeTimeoutError,
    ExchangeUnavailableError,
    InvalidOrderError,
    LiveTradingDisabledError,
    OrderNotFoundError,
    OrderRejectedError,
    SymbolInactiveError,
    SymbolNotFoundError,
    sanitize_message,
)

# A well-known, throwaway developer private key (Hardhat account #0). It is a
# public fixture, not a secret; the adapter must never print it.
TEST_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_ADDRESS = Account.from_key(TEST_KEY).address


# ------------------------------------------------------------------ fixtures
META = {
    "universe": [
        {"name": "BTC", "szDecimals": 5, "maxLeverage": 50, "isDelisted": False},
        {"name": "ETH", "szDecimals": 4, "maxLeverage": 50, "isDelisted": False},
        {"name": "DOGE", "szDecimals": 1, "maxLeverage": 10, "isDelisted": True},
    ]
}
CTXS = [
    {},
    [
        {"markPx": "50000.0", "oraclePx": "50000.0"},   # BTC  index 0
        {"markPx": "3000.0", "oraclePx": "3000.0"},     # ETH  index 1
        {"markPx": "0.15", "oraclePx": "0.15"},         # DOGE index 2
    ],
]
CH_STATE = {
    "marginSummary": {
        "accountValue": "10500.0",
        "summaryTotalInitialMargin": "1000.0",
    },
    "assetPositions": [
        {
            "position": {
                "coin": "BTC",
                "szi": "0.01",
                "entryPx": "50000.0",
                "markPx": "51000.0",
                "closedPnl": "0.0",
            }
        }
    ],
}
ORDER_STATUS = {
    "order": {
        "coin": "BTC",
        "side": "B",
        "sz": "0.001",
        "limitPx": "50000.0",
        "oid": 12345,
        "timestamp": 1700000000000,
        "status": "open",
        "orderType": "limit",
        "reduceOnly": False,
    }
}
EXCHANGE_FILLED = {
    "status": "ok",
    "response": {
        "type": "order",
        "data": {"statuses": [{"filled": {"totalSz": "0.001", "avgPx": "50010.0", "oid": 999}}]},
    },
}
EXCHANGE_RESTING = {
    "status": "ok",
    "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 888}}]}},
}
EXCHANGE_CANCEL_OK = {
    "status": "ok",
    "response": {"type": "cancel", "data": {"statuses": ["success"]}},
}
EXCHANGE_REJECT = {
    "status": "ok",
    "response": {"type": "order", "data": {"statuses": [{"error": "order was rejected"}]}},
}


class Recorder:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []

    def paths(self) -> list[str]:
        return [p for (p, _b) in self.requests]

    def bodies(self, path: str) -> list[dict]:
        return [b for (p, b) in self.requests if p == path]


def _default_info() -> dict:
    return {
        "meta": META,
        "metaAndAssetCtxs": CTXS,
        "clearinghouseState": CH_STATE,
        "orderStatus": ORDER_STATUS,
        "allMids": {"BTC": "50000.0", "ETH": "3000.0", "DOGE": "0.15"},
    }


def _make_transport(rec: Recorder, info: dict, exchange):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        rec.requests.append((request.url.path, body))
        if request.url.path == "/info":
            value = info.get(body.get("type"))
            if isinstance(value, Exception):
                raise value
            if value is None:
                return httpx.Response(
                    200, json={"status": "err", "error": f"no mock: {body.get('type')}"}
                )
            return httpx.Response(200, json=value)
        if request.url.path == "/exchange":
            if isinstance(exchange, Exception):
                raise exchange
            if isinstance(exchange, int):
                return httpx.Response(exchange, json={"error": "boom"})
            return httpx.Response(200, json=exchange)
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


def _client(
    rec: Recorder,
    *,
    info: dict | None = None,
    exchange=EXCHANGE_FILLED,
    private_key: str | None = TEST_KEY,
    base_url: str = TESTNET_BASE_URL,
) -> HyperliquidTestnetClient:
    merged = _default_info()
    if info:
        merged.update(info)
    return HyperliquidTestnetClient(
        private_key=private_key,
        base_url=base_url,
        transport=_make_transport(rec, merged, exchange),
        clock=lambda: 1700000000000,
    )


def _order_request(
    *,
    client_order_id: str = "whale-111",
    symbol: str = "BTC",
    side: ExchangeOrderSide = ExchangeOrderSide.BUY,
    quantity: Decimal = Decimal("0.001"),
    order_type: ExchangeOrderType = ExchangeOrderType.MARKET,
    price: Decimal | None = None,
    reduce_only: bool = False,
) -> ExchangeOrderRequest:
    return ExchangeOrderRequest(
        client_order_id=client_order_id,
        symbol=symbol,
        side=side,
        quantity=quantity,
        order_type=order_type,
        price=price,
        reduce_only=reduce_only,
        source_tid=111,
        wallet_address="0xabc",
    )


# ============================================================ endpoint gate
def test_endpoint_gate_accepts_testnet():
    assert assert_testnet_endpoint(TESTNET_BASE_URL) == TESTNET_BASE_URL
    assert assert_testnet_endpoint(TESTNET_BASE_URL + "/") == TESTNET_BASE_URL


@pytest.mark.parametrize(
    "bad",
    [
        MAINNET_BASE_URL,
        "https://api.hyperliquid.xyz/info",
        "http://api.hyperliquid-testnet.xyz",      # non-https
        "api.hyperliquid-testnet.xyz",             # relative / no scheme
        "",                                        # empty
        "https://api.hyperliquid-testnet.xyz.evil.com",  # suffix trick
        "https://hyperliquid.xyz",                 # lookalike mainnet
    ],
)
def test_endpoint_gate_rejects_non_testnet(bad):
    with pytest.raises(LiveTradingDisabledError):
        assert_testnet_endpoint(bad)


def test_client_construction_rejects_mainnet_endpoint():
    rec = Recorder()
    with pytest.raises(LiveTradingDisabledError):
        _client(rec, base_url=MAINNET_BASE_URL)
    # nothing was ever sent
    assert rec.requests == []


# ================================================================ auth/env
def test_missing_private_key_fails_closed(monkeypatch):
    monkeypatch.delenv(ENV_PRIVATE_KEY, raising=False)
    with pytest.raises(LiveTradingDisabledError):
        HyperliquidTestnetClient(base_url=TESTNET_BASE_URL)


def test_invalid_key_error_does_not_leak_value():
    bad = "definitely-not-a-valid-private-key"
    with pytest.raises(LiveTradingDisabledError) as ei:
        HyperliquidTestnetClient(private_key=bad, base_url=TESTNET_BASE_URL)
    assert bad not in str(ei.value)


def test_wallet_address_mismatch_fails_closed():
    rec = Recorder()
    with pytest.raises(LiveTradingDisabledError):
        HyperliquidTestnetClient(
            private_key=TEST_KEY,
            wallet_address="0x000000000000000000000000000000000000dEaD",
            base_url=TESTNET_BASE_URL,
            transport=_make_transport(rec, _default_info(), EXCHANGE_FILLED),
        )


def test_repr_and_live_flag_never_leak_key():
    rec = Recorder()
    client = _client(rec)
    text = repr(client)
    assert TEST_KEY not in text
    assert TEST_KEY[2:18] not in text
    assert "live_trading_enabled=False" in text
    assert client.live_trading_enabled is False
    assert client.address == TEST_ADDRESS


def test_from_config_reads_env_only_and_gates_endpoint(monkeypatch):
    from whale_agent.config import reset_config

    reset_config()
    monkeypatch.setenv(ENV_PRIVATE_KEY, TEST_KEY)
    monkeypatch.setenv(ENV_BASE_URL, MAINNET_BASE_URL)
    with pytest.raises(LiveTradingDisabledError):
        HyperliquidTestnetClient.from_config()
    monkeypatch.setenv(ENV_BASE_URL, TESTNET_BASE_URL)
    client = HyperliquidTestnetClient.from_config()
    assert client.base_url == TESTNET_BASE_URL
    assert client.address == TEST_ADDRESS


def test_implements_exchange_client_protocol():
    rec = Recorder()
    client = _client(rec)
    assert isinstance(client, ExchangeClient)


# ============================================================== cloid map
def test_cloid_is_deterministic_integer():
    a = cloid_from_client_order_id("whale-111")
    b = cloid_from_client_order_id("whale-111")
    assert a == b == 111
    assert isinstance(a, int)
    assert cloid_from_client_order_id("whale-222") != a


@pytest.mark.parametrize("bad", ["", "   ", "whale-abc", "nope", "whale-"])
def test_cloid_rejects_unmapped_ids(bad):
    with pytest.raises(InvalidOrderError):
        cloid_from_client_order_id(bad)


# ================================================================ account
@pytest.mark.asyncio
async def test_get_account_maps_clearinghouse_state():
    rec = Recorder()
    client = _client(rec)
    acct = await client.get_account()
    assert acct.account_id == TEST_ADDRESS
    # accountValue 10500, unrealized (51000-50000)*0.01 = 10.0
    assert acct.equity_usd == Decimal("10500.00")
    assert acct.cash_usd == Decimal("10490.00")
    assert acct.unrealized_pnl_usd == Decimal("10.00")
    assert acct.available_usd == Decimal("9490.00")
    assert acct.margin_used_usd == Decimal("1000.00")
    assert rec.bodies("/info")[0]["type"] == "clearinghouseState"
    assert rec.bodies("/info")[0]["user"] == TEST_ADDRESS


@pytest.mark.asyncio
async def test_get_positions_sorted_and_signed():
    rec = Recorder()
    client = _client(rec)
    positions = await client.get_positions()
    assert [p.symbol for p in positions] == ["BTC"]
    assert positions[0].quantity == Decimal("0.01")
    assert positions[0].direction == "LONG"


# ====================================================== symbol validation
@pytest.mark.asyncio
async def test_validate_symbol_unknown_raises():
    rec = Recorder()
    client = _client(rec)
    with pytest.raises(SymbolNotFoundError):
        await client.validate_symbol("NOPE")


@pytest.mark.asyncio
async def test_validate_symbol_delisted_raises_inactive():
    rec = Recorder()
    client = _client(rec)
    with pytest.raises(SymbolInactiveError):
        await client.validate_symbol("DOGE")


@pytest.mark.asyncio
async def test_validate_symbol_precision_and_mark():
    rec = Recorder()
    client = _client(rec)
    sym = await client.validate_symbol("BTC")
    assert sym.lot_size == Decimal("0.00001")   # 10^-szDecimals(5)
    assert sym.tick_size == Decimal("0.1")      # 10^-(6-5)
    assert sym.mark_price == Decimal("50000.0")
    assert sym.min_notional_usd == Decimal(10)
    assert sym.is_active is True


# ======================================================== order lifecycle
@pytest.mark.asyncio
async def test_market_order_signs_and_posts_to_exchange():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    order = await client.submit_order(_order_request())

    ex = rec.bodies("/exchange")
    assert len(ex) == 1, "exactly one /exchange call"
    body = ex[0]
    assert body["action"]["type"] == "order"
    assert isinstance(body["nonce"], int) and body["nonce"] > 0
    sig = body["signature"]
    assert set(sig) >= {"r", "s", "v"}
    assert sig["r"].startswith("0x") and sig["s"].startswith("0x")
    assert isinstance(sig["v"], int)

    assert order.status is ExchangeOrderStatus.FILLED
    assert order.exchange_order_id == "999"
    assert order.filled_quantity == Decimal("0.001")
    assert order.avg_price == Decimal("50010.0")
    assert order.client_order_id == "whale-111"


@pytest.mark.asyncio
async def test_market_order_wire_carries_cloid_and_precision():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    await client.submit_order(_order_request(quantity=Decimal("0.00123456")))
    wire = rec.bodies("/exchange")[0]["action"]["orders"][0]
    assert wire["a"] == 0          # BTC asset index
    assert wire["b"] is True       # is_buy
    assert wire["c"] == 111        # deterministic integer cloid
    assert wire["s"] == "0.00123"  # truncated toward zero to the lot
    assert wire["t"] == {"limit": {"tif": "Ioc"}}  # market = aggressive IoC
    assert wire["r"] is False


@pytest.mark.asyncio
async def test_limit_order_rests_open():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_RESTING)
    order = await client.submit_order(
        _order_request(order_type=ExchangeOrderType.LIMIT, price=Decimal("49000.0"))
    )
    assert order.status is ExchangeOrderStatus.OPEN
    assert order.exchange_order_id == "888"
    wire = rec.bodies("/exchange")[0]["action"]["orders"][0]
    assert wire["t"] == {"limit": {"tif": "Gtc"}}
    assert wire["p"] == "49000"


@pytest.mark.asyncio
async def test_get_order_status_maps_open_order():
    rec = Recorder()
    client = _client(rec)
    order = await client.get_order_status("whale-111")
    assert order.status is ExchangeOrderStatus.OPEN
    assert order.symbol == "BTC"
    assert order.side is ExchangeOrderSide.BUY
    assert order.quantity == Decimal("0.001")
    assert rec.bodies("/info")[0] == {
        "type": "orderStatus",
        "user": TEST_ADDRESS,
        "oid": 111,
    }


@pytest.mark.asyncio
async def test_get_order_status_unknown_raises():
    rec = Recorder()
    client = _client(rec, info={"orderStatus": {"order": None}})
    with pytest.raises(OrderNotFoundError):
        await client.get_order_status("whale-111")


@pytest.mark.asyncio
async def test_cancel_open_order_posts_cancel_by_cloid():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_CANCEL_OK)
    order = await client.cancel_order("whale-111")
    assert order.status is ExchangeOrderStatus.CANCELED
    assert order.client_order_id == "whale-111"
    action = rec.bodies("/exchange")[0]["action"]
    assert action["type"] == "cancelByCloid"
    assert action["cancels"] == [{"asset": 0, "cloid": 111}]


@pytest.mark.asyncio
async def test_cancel_terminal_order_is_idempotent_no_exchange_call():
    rec = Recorder()
    filled_status = dict(ORDER_STATUS)
    filled_status["order"] = dict(ORDER_STATUS["order"], status="filled")
    client = _client(rec, info={"orderStatus": filled_status})
    order = await client.cancel_order("whale-111")
    assert order.status is ExchangeOrderStatus.FILLED
    assert rec.paths().count("/exchange") == 0  # never touches the exchange


@pytest.mark.asyncio
async def test_exchange_order_rejection_is_typed():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_REJECT)
    with pytest.raises(OrderRejectedError):
        await client.submit_order(_order_request())


# ============================================================ fail-closed
@pytest.mark.asyncio
async def test_auth_401_is_fail_closed_non_transient():
    rec = Recorder()
    client = _client(rec, exchange=401)
    with pytest.raises(ExchangeError) as ei:
        await client.submit_order(_order_request())
    assert ei.value.code == "auth_rejected"
    assert ei.value.fail_closed is True
    retry = RetryingExchangeClient(client, RetryPolicy(max_attempts=3))
    with pytest.raises(ExchangeError):
        await retry.submit_order(_order_request())
    assert retry.attempts_made == 1  # non-transient: no retry


@pytest.mark.asyncio
async def test_server_5xx_is_transient():
    rec = Recorder()
    client = _client(rec, exchange=503)
    with pytest.raises(ExchangeUnavailableError):
        await client.submit_order(_order_request())
    retry = RetryingExchangeClient(client, RetryPolicy(max_attempts=3, backoff_base_sec=0))
    with pytest.raises(ExchangeUnavailableError):
        await retry.submit_order(_order_request())
    assert retry.attempts_made == 3  # bounded retries, then fail closed


@pytest.mark.asyncio
async def test_timeout_is_transient_and_bounded():
    rec = Recorder()
    client = _client(rec, info={"clearinghouseState": httpx.ReadTimeout("slow")})
    with pytest.raises(ExchangeTimeoutError):
        await client.get_account()
    retry = RetryingExchangeClient(client, RetryPolicy(max_attempts=2, backoff_base_sec=0))
    with pytest.raises(ExchangeTimeoutError):
        await retry.get_account()
    assert retry.attempts_made == 2


@pytest.mark.asyncio
async def test_transport_error_is_transient_unavailable():
    rec = Recorder()
    client = _client(rec, info={"clearinghouseState": httpx.ConnectError("down")})
    with pytest.raises(ExchangeUnavailableError):
        await client.get_account()


@pytest.mark.asyncio
async def test_info_error_payload_is_typed():
    rec = Recorder()
    client = _client(rec, info={"clearinghouseState": {"status": "err", "error": "nope"}})
    with pytest.raises(ExchangeError) as ei:
        await client.get_account()
    assert ei.value.code == "info_error"


@pytest.mark.asyncio
async def test_malformed_json_is_fail_closed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json", headers={"content-type": "application/json"})

    client = HyperliquidTestnetClient(
        private_key=TEST_KEY,
        base_url=TESTNET_BASE_URL,
        transport=httpx.MockTransport(handler),
        clock=lambda: 1700000000000,
    )
    with pytest.raises(ExchangeError) as ei:
        await client.get_account()
    assert ei.value.code == "bad_response"


# ============================================== precision / minimums
@pytest.mark.asyncio
async def test_quantity_truncated_toward_zero_never_rounds_up():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    order = await client.submit_order(_order_request(quantity=Decimal("0.00123456")))
    # lot = 0.00001 -> 0.00123456 truncates to 0.00123 (NOT 0.00124)
    assert order.quantity == Decimal("0.00123")
    assert rec.bodies("/exchange")[0]["action"]["orders"][0]["s"] == "0.00123"


@pytest.mark.asyncio
async def test_quantity_that_rounds_to_zero_is_rejected_before_exchange():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    with pytest.raises(InvalidOrderError):
        await client.submit_order(_order_request(quantity=Decimal("0.000001")))
    assert rec.paths().count("/exchange") == 0


@pytest.mark.asyncio
async def test_below_min_notional_rejected_before_exchange():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    # one lot (0.00001) * ~50250 = ~0.5 USD < 10 USD minimum
    with pytest.raises(InvalidOrderError):
        await client.submit_order(_order_request(quantity=Decimal("0.00001")))
    assert rec.paths().count("/exchange") == 0


@pytest.mark.asyncio
async def test_limit_without_price_rejected():
    rec = Recorder()
    client = _client(rec)
    with pytest.raises(InvalidOrderError):
        await client.submit_order(
            _order_request(order_type=ExchangeOrderType.LIMIT, price=None)
        )


# ==================================================== secret redaction
def test_sanitize_strips_key_shaped_secrets_and_long_hex():
    msg = sanitize_message(
        f"auth failed api_key={TEST_KEY} passphrase=hunter2 0xdeadbeefcafebabe1234567890abcdef"
    )
    assert TEST_KEY not in msg
    assert "hunter2" not in msg
    assert "0xdeadbeef" not in msg
    assert "api_key=***" in msg


@pytest.mark.asyncio
async def test_exception_messages_never_contain_the_private_key():
    rec = Recorder()
    client = _client(rec, exchange=401)
    with pytest.raises(ExchangeError) as ei:
        await client.submit_order(_order_request())
    assert TEST_KEY not in str(ei.value)
    assert TEST_KEY[2:18] not in str(ei.value)


# ====================================================== no real network
@pytest.mark.asyncio
async def test_every_outbound_call_targets_the_testnet_host_only():
    rec = Recorder()
    client = _client(rec, exchange=EXCHANGE_FILLED)
    await client.submit_order(_order_request())
    await client.get_account()
    await client.get_positions()
    assert rec.requests, "expected mocked traffic"
    # The mock transport is bound to base_url; assert the gate held.
    assert client.base_url == f"https://{TESTNET_HOST}"
    assert MAINNET_BASE_URL not in client.base_url

