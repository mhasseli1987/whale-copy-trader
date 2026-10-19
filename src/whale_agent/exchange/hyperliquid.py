"""
Stage 22 — Hyperliquid TESTNET exchange adapter.

Implements the Stage 19 ``ExchangeClient`` protocol against the official
Hyperliquid HTTP API (POST /info, POST /exchange) for the TESTNET host only.

Hard constraints enforced here:
  - TESTNET endpoint only. Any other host (including mainnet) is rejected
    before a single byte leaves the process.
  - Credentials come from the environment only; never hardcoded, never read
    from the YAML config, never logged, never included in an exception.
  - Fail closed: auth / network / API errors raise typed ``ExchangeError``
    subclasses. Transient ones (timeout, 5xx, unavailable) are the only ones
    ``RetryingExchangeClient`` may retry, with bounded attempts.
  - Exchange precision rules respected: size truncated toward zero to the
    symbol's ``szDecimals`` (never rounded up, so exposure can only shrink),
    price quantized to the tick, minimum notional checked.
  - Deterministic client order ids: ``whale-<tid>`` maps to a deterministic
    integer ``cloid`` (<= 2**64, msgpack-safe), so a retried submit is
    idempotent on the exchange.
  - ``live_trading_enabled`` is always False (Stage 19 single source of
    truth). This adapter does not enable the gateway's LIVE route.

Signing follows the official SDK (verified against
``hyperliquid-python-sdk/hyperliquid/utils/signing.py``):
msgpack(action) + nonce(8 BE) + vault tag [+ expiresAfter tag] -> keccak ->
EIP-712 "Agent" phantom agent, chainId 1337, signed by the wallet.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import msgpack
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak, to_hex

from whale_agent.exchange.models import (
    LIVE_TRADING_ENABLED,
    PRICE_DP,
    ExchangeAccountState,
    ExchangeError,
    ExchangeOrder,
    ExchangeOrderRequest,
    ExchangeOrderSide,
    ExchangeOrderStatus,
    ExchangeOrderType,
    ExchangePosition,
    ExchangeSymbol,
    ExchangeTimeoutError,
    ExchangeUnavailableError,
    InvalidOrderError,
    LiveTradingDisabledError,
    OrderNotFoundError,
    OrderRejectedError,
    SymbolInactiveError,
    SymbolNotFoundError,
    q,
    sanitize_message,
    to_decimal,
)

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ endpoints
MAINNET_BASE_URL = "https://api.hyperliquid.xyz"
TESTNET_BASE_URL = "https://api.hyperliquid-testnet.xyz"
TESTNET_HOST = "api.hyperliquid-testnet.xyz"

# ------------------------------------------------------------------ env vars
ENV_PRIVATE_KEY = "WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY"
ENV_WALLET_ADDRESS = "WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS"
ENV_BASE_URL = "WHALE_HYPERLIQUID_TESTNET_BASE_URL"

#: Hyperliquid requires >= $10 notional per order.
DEFAULT_MIN_NOTIONAL_USD = Decimal(10)
#: Prices carry at most 6 decimals minus szDecimals (SDK _slippage_price).
PRICE_WIRE_DECIMALS = 6
#: float_to_wire on the wire supports at most 8 decimals.
WIRE_MAX_DECIMALS = 8

_ZERO = Decimal(0)


# =============================================================== endpoint gate

def assert_testnet_endpoint(base_url: str | None) -> str:
    """Return a validated testnet base URL, or raise fail-closed.

    Rejects: empty, relative, non-https, and ANY host that is not the
    Hyperliquid testnet host — mainnet included.
    """
    text = str(base_url or "").strip().rstrip("/")
    if not text:
        raise LiveTradingDisabledError(
            "no exchange endpoint configured; refusing to default to mainnet"
        )
    if "://" not in text:
        raise LiveTradingDisabledError(
            "exchange endpoint must be an absolute https URL"
        )
    scheme, rest = text.split("://", 1)
    if scheme.lower() != "https":
        raise LiveTradingDisabledError(
            f"exchange endpoint scheme {scheme!r} rejected; https required"
        )
    authority = rest.split("/", 1)[0]
    # strip any userinfo defensively without echoing it
    host_port = authority.rsplit("@", 1)[-1]
    host = host_port.split(":", 1)[0].lower()
    if host != TESTNET_HOST:
        raise LiveTradingDisabledError(
            f"refusing non-testnet exchange host {host!r}; "
            "live/production endpoints are disabled"
        )
    return f"https://{TESTNET_HOST}"


# ==================================================================== signing
# Mirrors hyperliquid/utils/signing.py exactly (key order matters for keccak).

def action_hash(
    action: Mapping[str, Any],
    vault_address: str | None,
    nonce: int,
    expires_after: int | None,
) -> bytes:
    data = msgpack.packb(dict(action))
    data += int(nonce).to_bytes(8, "big")
    if vault_address is None:
        data += b"\x00"
    else:
        data += b"\x01"
        data += _address_to_bytes(str(vault_address))
    if expires_after is not None:
        data += b"\x00"
        data += int(expires_after).to_bytes(8, "big")
    return keccak(data)


def _address_to_bytes(address: str) -> bytes:
    text = address.removeprefix("0x")
    return bytes.fromhex(text)


def phantom_agent(h: bytes, is_mainnet: bool) -> dict[str, Any]:
    return {"source": "a" if is_mainnet else "b", "connectionId": h}


def l1_payload(agent: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "domain": {
            "chainId": 1337,
            "name": "Exchange",
            "verifyingContract": "0x0000000000000000000000000000000000000000",
            "version": "1",
        },
        "types": {
            "Agent": [
                {"name": "source", "type": "string"},
                {"name": "connectionId", "type": "bytes32"},
            ],
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
        },
        "primaryType": "Agent",
        "message": dict(agent),
    }


def sign_l1_action(
    wallet: Any,
    action: Mapping[str, Any],
    vault_address: str | None,
    nonce: int,
    expires_after: int | None,
    is_mainnet: bool,
) -> dict[str, Any]:
    """Sign an L1 action. Testnet-only callers pass is_mainnet=False."""
    h = action_hash(action, vault_address, nonce, expires_after)
    data = l1_payload(phantom_agent(h, is_mainnet))
    structured = encode_typed_data(full_message=data)
    signed = wallet.sign_message(structured)
    return {"r": to_hex(signed.r), "s": to_hex(signed.s), "v": signed.v}


# ============================================================ order-id mapping

def cloid_from_client_order_id(client_order_id: str) -> int:
    """Deterministic integer cloid derived from the internal ``whale-<tid>`` id.

    The exchange wire carries cloids as integers (SDK ``Cloid.to_raw()``);
    capped at 2**64 because msgpack cannot pack wider ints. The literal id
    is preserved (never 'repaired'); an id without a numeric fill-id suffix
    is rejected.
    """
    text = str(client_order_id or "").strip()
    if not text:
        raise InvalidOrderError("client_order_id is required")
    tail = text.rsplit("-", 1)[-1]
    if not tail.isdigit():
        raise InvalidOrderError(
            f"client_order_id {text!r} carries no numeric fill id; cannot map to cloid"
        )
    value = int(tail)
    if value <= 0 or value >= 2**64:
        raise InvalidOrderError(f"fill id {value} out of cloid range")
    return value


def _dec_to_wire(value: Decimal, field: str) -> str:
    """Serialize a Decimal the way the exchange wire expects (<=8 decimals)."""
    d = Decimal(value).normalize()
    if d == _ZERO:
        return "0"
    exponent = d.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -WIRE_MAX_DECIMALS:
        raise InvalidOrderError(
            f"{field}: more than {WIRE_MAX_DECIMALS} decimals not representable"
        )
    return f"{d:f}"


def _api_decimal(value: Any, field: str) -> Decimal:
    """Parse an API numeric field without float precision hazards."""
    if value is None or value == "":
        return _ZERO
    if isinstance(value, bool):
        raise ExchangeError(f"{field}: bool is not numeric", code="bad_response")
    if isinstance(value, float):
        raise ExchangeError(f"{field}: float rejected by API response", code="bad_response")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation as exc:
            raise ExchangeError(
                f"{field}: {value!r} is not a valid decimal", code="bad_response"
            ) from exc
    raise ExchangeError(
        f"{field}: unsupported type {type(value).__name__}", code="bad_response"
    )


_STATUS_MAP = {
    "open": ExchangeOrderStatus.OPEN,
    "triggered": ExchangeOrderStatus.OPEN,
    "o": ExchangeOrderStatus.OPEN,
    "filled": ExchangeOrderStatus.FILLED,
    "f": ExchangeOrderStatus.FILLED,
    "canceled": ExchangeOrderStatus.CANCELED,
    "cancelled": ExchangeOrderStatus.CANCELED,
    "rejected": ExchangeOrderStatus.REJECTED,
    "expired": ExchangeOrderStatus.EXPIRED,
}


def _map_status(raw: Any) -> ExchangeOrderStatus:
    key = str(raw or "").strip().lower()
    return _STATUS_MAP.get(key, ExchangeOrderStatus.OPEN)


# ====================================================================== client

class HyperliquidTestnetClient:
    """Official Hyperliquid API adapter, TESTNET only.

    Implements the ``ExchangeClient`` protocol from Stage 19.
    """

    def __init__(
        self,
        *,
        private_key: str | None = None,
        wallet_address: str | None = None,
        base_url: str | None = None,
        timeout_sec: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], int] | None = None,
        vault_address: str | None = None,
        slippage_bps: Decimal = Decimal(50),
        min_notional_usd: Decimal = DEFAULT_MIN_NOTIONAL_USD,
        expires_after_ms: int | None = None,
    ) -> None:
        # ---- endpoint gate (before anything else)
        self.base_url = assert_testnet_endpoint(base_url or TESTNET_BASE_URL)
        self.is_mainnet = False  # gate above guarantees it

        # ---- credentials: memory only, never logged
        key = private_key if private_key is not None else os.environ.get(ENV_PRIVATE_KEY)
        if not key or not str(key).strip():
            raise LiveTradingDisabledError(
                f"missing {ENV_PRIVATE_KEY}; testnet credentials come from the environment"
            )
        try:
            wallet = Account.from_key(str(key).strip())
        except Exception as exc:  # eth_account raises several types
            raise LiveTradingDisabledError(
                f"invalid {ENV_PRIVATE_KEY}: {type(exc).__name__}"
            ) from exc
        self._wallet = wallet
        self.address = wallet.address

        expected = wallet_address or os.environ.get(ENV_WALLET_ADDRESS)
        if expected and str(expected).strip().lower() != self.address.lower():
            raise LiveTradingDisabledError(
                "configured wallet address does not match the signing key"
            )

        self._vault_address = vault_address
        self._timeout_sec = float(timeout_sec)
        self._slippage_bps = to_decimal(slippage_bps, "slippage_bps", allow_negative=False)
        self._min_notional = to_decimal(
            min_notional_usd, "min_notional_usd", require_positive=True
        )
        self._expires_after_ms = expires_after_ms
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._last_nonce = 0

        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self._timeout_sec),
            transport=transport,
        )
        self._meta_cache: dict[str, Any] | None = None
        self._ctx_cache: list[dict[str, Any]] | None = None
        self._mids_cache: dict[str, str] | None = None

    # ------------------------------------------------------------------ factory
    @classmethod
    def from_config(cls, config: Any = None, **overrides: Any) -> HyperliquidTestnetClient:
        """Build from the project config + environment.

        Only non-secret settings are read from YAML (endpoint, slippage).
        The signing key is read from the environment ONLY — YAML
        ``exchange.*`` credential fields are deliberately ignored, because
        Hyperliquid authenticates with a wallet signature, not an api key.
        """
        if config is None:
            from whale_agent.config import get_config

            config = get_config()

        hl = getattr(config, "hyperliquid", None)
        base_url = (
            overrides.get("base_url")
            or os.environ.get(ENV_BASE_URL)
            or getattr(hl, "testnet_base_url", None)
            or TESTNET_BASE_URL
        )
        risk = getattr(config, "risk", None)
        slippage = overrides.pop("slippage_bps", None)
        if slippage is None:
            slippage = Decimal(str(getattr(risk, "slippage_tolerance_bps", 50) or 50))

        # Never pass YAML credential values through: env only.
        for forbidden in ("private_key",):
            overrides.pop(forbidden, None)

        return cls(
            base_url=base_url,
            slippage_bps=slippage,
            **overrides,
        )

    # -------------------------------------------------------------- introspect
    @property
    def live_trading_enabled(self) -> bool:
        return LIVE_TRADING_ENABLED  # always False

    def __repr__(self) -> str:  # never leaks the key
        return (
            f"HyperliquidTestnetClient(address={self.address}, "
            f"endpoint={self.base_url}, live_trading_enabled=False)"
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------- nonce
    def _next_nonce(self) -> int:
        now = int(self._clock())
        nonce = max(now, self._last_nonce + 1)
        self._last_nonce = nonce
        return nonce

    # -------------------------------------------------------------------- http
    async def _post(self, path: str, payload: Mapping[str, Any]) -> Any:
        try:
            resp = await self._http.post(path, json=dict(payload))
        except httpx.TimeoutException as exc:
            raise ExchangeTimeoutError(
                f"{path} timed out after {self._timeout_sec}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise ExchangeUnavailableError(
                sanitize_message(f"{path} transport error: {type(exc).__name__}")
            ) from exc

        status = resp.status_code
        if status in (401, 403):
            raise ExchangeError(
                f"{path} rejected the signature (HTTP {status})", code="auth_rejected"
            )
        if status >= 500:
            raise ExchangeUnavailableError(f"{path} returned HTTP {status}")
        if status >= 400:
            raise ExchangeError(
                sanitize_message(f"{path} returned HTTP {status}"),
                code=f"http_{status}",
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise ExchangeError(f"{path} returned malformed JSON", code="bad_response") from exc

    async def _info(self, request: Mapping[str, Any]) -> Any:
        data = await self._post("/info", request)
        if isinstance(data, dict) and data.get("status") == "err":
            raise ExchangeError(
                sanitize_message(f"/info {request.get('type')} error: {data.get('error')}"),
                code="info_error",
            )
        return data

    async def _post_action(
        self, action: Mapping[str, Any], nonce: int
    ) -> Any:
        action = dict(action)
        signature = sign_l1_action(
            self._wallet, action, self._vault_address, nonce,
            self._expires_after_ms, self.is_mainnet,
        )
        payload = {
            "action": action,
            "nonce": nonce,
            "signature": signature,
            "vaultAddress": self._vault_address,
            "expiresAfter": self._expires_after_ms,
        }
        data = await self._post("/exchange", payload)
        if not isinstance(data, dict):
            raise ExchangeError("/exchange returned a non-object", code="bad_response")
        if data.get("status") != "ok":
            raise OrderRejectedError(
                sanitize_message(
                    f"/exchange rejected the action: {data.get('error')}"
                ),
                code="action_rejected",
            )
        return data.get("response") or {}

    # --------------------------------------------------------------- metadata
    async def _load_metadata(self, force: bool = False) -> None:
        if self._meta_cache is not None and not force:
            return
        meta = await self._info({"type": "meta"})
        ctxs = await self._info({"type": "metaAndAssetCtxs"})
        universe: list[dict[str, Any]] = []
        asset_ctxs: list[dict[str, Any]] = []
        if isinstance(meta, dict):
            universe = list(meta.get("universe") or [])
        if isinstance(ctxs, list) and len(ctxs) == 2:
            asset_ctxs = list(ctxs[1] or [])
        self._meta_cache = {"universe": universe}
        self._ctx_cache = asset_ctxs

    def _find_asset(self, symbol: str) -> tuple[int, dict[str, Any]]:
        key = str(symbol).strip().upper()
        universe = (self._meta_cache or {}).get("universe") or []
        for i, entry in enumerate(universe):
            if str(entry.get("name", "")).upper() == key:
                return i, entry
        raise SymbolNotFoundError(f"symbol {key!r} is not listed on the exchange")

    async def _mark_price(self, index: int, name: str) -> Decimal:
        ctxs = self._ctx_cache or []
        if index < len(ctxs):
            raw = ctxs[index].get("markPx") or ctxs[index].get("oraclePx")
            if raw not in (None, ""):
                return _api_decimal(raw, "markPx")
        if self._mids_cache is None:
            self._mids_cache = await self._mids()
        mid = self._mids_cache.get(name)
        return _api_decimal(mid, "midPx") if mid is not None else _ZERO

    async def _mids(self) -> dict[str, str]:
        data = await self._info({"type": "allMids"})
        return data if isinstance(data, dict) else {}

    # ---------------------------------------------------------------- protocol
    async def get_account(self) -> ExchangeAccountState:
        state = await self._info({"type": "clearinghouseState", "user": self.address})
        if not isinstance(state, dict):
            raise ExchangeError("clearinghouseState returned a non-object", code="bad_response")
        summary = state.get("marginSummary") or {}
        account_value = _api_decimal(summary.get("accountValue"), "accountValue")
        margin_used = _api_decimal(
            summary.get("summaryTotalInitialMargin")
            or summary.get("totalInitialMargin")
            or summary.get("summaryMarginUsed"),
            "initialMargin",
        )
        positions = self._positions_from_state(state)
        unrealized = sum((p.unrealized_pnl for p in positions), _ZERO)
        # Hyperliquid's accountValue already nets unrealized PnL into equity;
        # split it so the model invariant equity = cash + unrealized holds.
        return ExchangeAccountState(
            account_id=self.address,
            cash_usd=q(account_value - unrealized, PRICE_DP),
            margin_used_usd=q(margin_used, PRICE_DP),
            unrealized_pnl_usd=q(unrealized, PRICE_DP),
            updated_at_ms=int(self._clock()),
        )

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        await self._load_metadata()
        index, entry = self._find_asset(symbol)
        name = str(entry.get("name"))
        if entry.get("isDelisted") is True:
            raise SymbolInactiveError(f"symbol {name!r} is delisted")
        sz_decimals = int(entry.get("szDecimals") or 0)
        if sz_decimals < 0 or sz_decimals > WIRE_MAX_DECIMALS:
            raise ExchangeError(
                f"symbol {name!r}: implausible szDecimals {sz_decimals}",
                code="bad_metadata",
            )
        price_decimals = max(PRICE_WIRE_DECIMALS - sz_decimals, 0)
        mark = await self._mark_price(index, name)
        return ExchangeSymbol(
            symbol=name,
            tick_size=Decimal(1).scaleb(-price_decimals),
            lot_size=Decimal(1).scaleb(-sz_decimals),
            min_notional_usd=self._min_notional,
            mark_price=mark,
            is_active=True,
        )

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        client_id = str(request.client_order_id or "").strip()
        cloid = cloid_from_client_order_id(client_id)

        symbol = await self.validate_symbol(request.symbol)
        index, _entry = self._find_asset(request.symbol)

        try:
            quantity = to_decimal(request.quantity, "quantity", require_positive=True)
        except Exception as exc:
            raise InvalidOrderError(f"quantity: {exc}") from exc

        lot = symbol.lot_size
        # Truncate toward zero: rounding up would silently increase exposure
        # beyond what Risk approved.
        quantity = (quantity // lot) * lot
        if quantity <= _ZERO:
            raise InvalidOrderError(
                f"quantity rounds to zero at {symbol.symbol} precision"
            )

        is_buy = request.side is ExchangeOrderSide.BUY

        if request.order_type is ExchangeOrderType.LIMIT:
            if request.price is None:
                raise InvalidOrderError("limit orders require a price")
            price = to_decimal(request.price, "price", require_positive=True)
            price = q(price, symbol.tick_size)
            tif = "Gtc"
        else:
            mark = symbol.mark_price
            if mark <= _ZERO:
                raise ExchangeUnavailableError(
                    f"no reference price for {symbol.symbol}; cannot price a market order"
                )
            slip = self._slippage_bps / Decimal(10000)
            price = mark * (Decimal(1) + slip) if is_buy else mark * (Decimal(1) - slip)
            price = q(price, symbol.tick_size)
            tif = "Ioc"

        notional = q(quantity * price, PRICE_DP)
        if notional < symbol.min_notional_usd:
            raise InvalidOrderError(
                f"notional {notional} is below the {symbol.min_notional_usd} minimum "
                f"for {symbol.symbol}"
            )

        wire: dict[str, Any] = {
            "a": index,
            "b": is_buy,
            "p": _dec_to_wire(price, "price"),
            "s": _dec_to_wire(quantity, "quantity"),
            "r": bool(request.reduce_only),
            "t": {"limit": {"tif": tif}},
            "c": cloid,
        }
        action = {"type": "order", "orders": [wire], "grouping": "na"}
        nonce = self._next_nonce()
        response = await self._post_action(action, nonce)

        data = response.get("data") or {}
        statuses = data.get("statuses") or []
        if not statuses:
            raise ExchangeError("/exchange order returned no status", code="bad_response")
        first = statuses[0]
        if not isinstance(first, dict):
            raise ExchangeError(
                sanitize_message(f"/exchange order status was not an object: {first}"),
                code="bad_response",
            )
        if "error" in first:
            raise OrderRejectedError(
                sanitize_message(f"order rejected: {first['error']}"),
                code="order_rejected",
            )

        filled = first.get("filled")
        resting = first.get("resting")
        if isinstance(filled, dict):
            status = ExchangeOrderStatus.FILLED
            filled_qty = _api_decimal(filled.get("totalSz"), "totalSz")
            avg_price = _api_decimal(filled.get("avgPx"), "avgPx")
            oid = str(filled.get("oid", ""))
        elif isinstance(resting, dict):
            status = ExchangeOrderStatus.OPEN
            filled_qty = _ZERO
            avg_price = _ZERO
            oid = str(resting.get("oid", ""))
        else:
            raise ExchangeError(
                sanitize_message(f"unrecognized order status: {first}"),
                code="bad_response",
            )

        now = nonce
        return ExchangeOrder(
            client_order_id=client_id,
            exchange_order_id=oid,
            symbol=symbol.symbol,
            side=request.side,
            order_type=request.order_type,
            status=status,
            quantity=quantity,
            filled_quantity=filled_qty,
            avg_price=avg_price,
            price=price,
            reduce_only=bool(request.reduce_only),
            created_at_ms=now,
            updated_at_ms=now,
            source_tid=request.source_tid,
            wallet_address=request.wallet_address,
        )

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        cloid = cloid_from_client_order_id(client_order_id)
        data = await self._info(
            {"type": "orderStatus", "user": self.address, "oid": cloid}
        )
        order = data.get("order") if isinstance(data, dict) else None
        if not isinstance(order, dict):
            raise OrderNotFoundError(
                f"no open order for client_order_id {client_order_id!r}"
            )
        return self._wire_to_order(order, client_order_id)

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        # Look the order up first: gives the asset index, keeps the returned
        # record authoritative, and makes cancelling a terminal order a no-op.
        current = await self.get_order_status(client_order_id)
        if current.is_terminal:
            return current

        await self._load_metadata()
        index, _entry = self._find_asset(current.symbol)
        cloid = cloid_from_client_order_id(client_order_id)
        action = {
            "type": "cancelByCloid",
            "cancels": [{"asset": index, "cloid": cloid}],
        }
        nonce = self._next_nonce()
        response = await self._post_action(action, nonce)
        data = response.get("data") or {}
        statuses = data.get("statuses") or []
        first = statuses[0] if statuses else None
        if first == "success":
            return ExchangeOrder(
                client_order_id=client_order_id,
                exchange_order_id=current.exchange_order_id,
                symbol=current.symbol,
                side=current.side,
                order_type=current.order_type,
                status=ExchangeOrderStatus.CANCELED,
                quantity=current.quantity,
                filled_quantity=current.filled_quantity,
                avg_price=current.avg_price,
                price=current.price,
                reduce_only=current.reduce_only,
                created_at_ms=current.created_at_ms,
                updated_at_ms=nonce,
                source_tid=current.source_tid,
                wallet_address=current.wallet_address,
            )
        raise OrderRejectedError(
            sanitize_message(f"cancel rejected: {first}"), code="cancel_rejected"
        )

    async def get_positions(self) -> list[ExchangePosition]:
        state = await self._info({"type": "clearinghouseState", "user": self.address})
        if not isinstance(state, dict):
            raise ExchangeError("clearinghouseState returned a non-object", code="bad_response")
        positions = self._positions_from_state(state)
        return sorted(positions, key=lambda p: p.symbol)

    # -------------------------------------------------------------- internals
    @staticmethod
    def _positions_from_state(state: Mapping[str, Any]) -> list[ExchangePosition]:
        out: list[ExchangePosition] = []
        for row in state.get("assetPositions") or []:
            pos = row.get("position") if isinstance(row, dict) else None
            if not isinstance(pos, dict):
                continue
            quantity = _api_decimal(pos.get("szi"), "szi")
            if quantity == _ZERO:
                continue
            out.append(
                ExchangePosition(
                    symbol=str(pos.get("coin", "")),
                    quantity=quantity,
                    avg_entry_price=_api_decimal(pos.get("entryPx"), "entryPx"),
                    mark_price=_api_decimal(
                        pos.get("markPx") or pos.get("entryPx"), "markPx"
                    ),
                    realized_pnl=_api_decimal(pos.get("closedPnl"), "closedPnl"),
                )
            )
        return out

    def _wire_to_order(self, order: Mapping[str, Any], client_order_id: str) -> ExchangeOrder:
        side_raw = str(order.get("side", "")).upper()
        side = ExchangeOrderSide.BUY if side_raw in ("B", "BUY") else ExchangeOrderSide.SELL
        reduce_only = order.get("reduceOnly")
        if isinstance(reduce_only, str):
            reduce_only = reduce_only.strip().lower() == "true"
        type_raw = str(order.get("orderType", "")).lower()
        order_type = (
            ExchangeOrderType.MARKET if "market" in type_raw else ExchangeOrderType.LIMIT
        )
        price = _api_decimal(order.get("limitPx"), "limitPx")
        return ExchangeOrder(
            client_order_id=client_order_id,
            exchange_order_id=str(order.get("oid", "")),
            symbol=str(order.get("coin", "")),
            side=side,
            order_type=order_type,
            status=_map_status(order.get("status")),
            quantity=_api_decimal(order.get("sz"), "sz"),
            filled_quantity=_ZERO,
            avg_price=_ZERO,
            price=price if price > _ZERO else None,
            reduce_only=bool(reduce_only),
            created_at_ms=int(_api_decimal(order.get("timestamp"), "timestamp")),
            updated_at_ms=int(_api_decimal(order.get("timestamp"), "timestamp")),
        )


__all__ = [
    "DEFAULT_MIN_NOTIONAL_USD",
    "ENV_BASE_URL",
    "ENV_PRIVATE_KEY",
    "ENV_WALLET_ADDRESS",
    "MAINNET_BASE_URL",
    "TESTNET_BASE_URL",
    "TESTNET_HOST",
    "HyperliquidTestnetClient",
    "action_hash",
    "assert_testnet_endpoint",
    "cloid_from_client_order_id",
    "l1_payload",
    "phantom_agent",
    "sign_l1_action",
]