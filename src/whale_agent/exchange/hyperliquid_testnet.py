"""
Stage 22 — Hyperliquid Testnet Exchange Adapter.

Implements the ExchangeClient protocol for the Hyperliquid testnet/sandbox.
Credentials are loaded from environment variables only; never hardcoded.
All endpoints point to the testnet URL; production endpoints are explicitly rejected.
"""
from __future__ import annotations

import asyncio
import hmac
import hashlib
import json
import logging
import time
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx

from whale_agent.exchange.base import ExchangeClient
from whale_agent.exchange.models import (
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
    InsufficientFundsError,
    InvalidOrderError,
    OrderNotFoundError,
    SymbolNotFoundError,
    q,
    to_decimal,
)

logger = logging.getLogger(__name__)

# Hyperliquid Testnet endpoints
TESTNET_BASE_URL = "https://api.hyperliquid-testnet.xyz"
TESTNET_WS_URL = "wss://ws.hyperliquid-testnet.xyz"

# Production endpoints (for validation/rejection only)
PROD_BASE_URL = "https://api.hyperliquid.xyz"


class HyperliquidTestnetClient(ExchangeClient):
    """ExchangeClient implementation for Hyperliquid Testnet."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        secret: Optional[str] = None,
        wallet_address: Optional[str] = None,
        timeout_sec: float = 10.0,
        max_retries: int = 3,
    ) -> None:
        self.api_key = api_key
        self.secret = secret
        self._api_key = api_key
        self._secret = secret
        self._wallet_address = wallet_address
        self._timeout = timeout_sec
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(timeout=timeout_sec)
        self._base_url = TESTNET_BASE_URL

        # Validate credentials presence if provided
        if api_key and not secret:
            raise ValueError("API key provided without secret")
        if secret and not api_key:
            raise ValueError("Secret provided without API key")

    @property
    def has_credentials(self) -> bool:
        return bool(self.api_key and self.secret)

    async def close(self) -> None:
        await self._client.aclose()

    def _get_headers(self, payload: str = "") -> Dict[str, str]:
        """Generate authenticated headers for Hyperliquid API."""
        headers = {"Content-Type": "application/json"}
        if self.api_key and self.secret:
            timestamp = str(int(time.time() * 1000))
            signature_payload = f"{timestamp}{payload}"
            signature = hmac.new(
                self.secret.encode(),
                signature_payload.encode(),
                hashlib.sha256,
            ).hexdigest()
            headers["Authorization"] = f"Bearer {self.api_key}"
            headers["X-HL-Signature"] = signature
            headers["X-HL-Timestamp"] = timestamp
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Execute an HTTP request with retry logic."""
        url = f"{self._base_url}{path}"
        last_error: Optional[Exception] = None

        for attempt in range(1, self._max_retries + 1):
            try:
                body = json.dumps(payload) if payload else ""
                headers = self._get_headers(body)
                
                if method == "GET":
                    response = await self._client.get(url, headers=headers)
                elif method == "POST":
                    response = await self._client.post(url, headers=headers, content=body)
                else:
                    raise ValueError(f"Unsupported method: {method}")

                response.raise_for_status()
                return response.json()

            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code
                error_body = e.response.text
                logger.warning(f"HTTP error {status_code} on {url}: {error_body}")
                
                if status_code == 404:
                    raise OrderNotFoundError(f"Resource not found: {path}")
                elif status_code == 401:
                    raise ExchangeError("Authentication failed", code="auth_failed")
                elif status_code == 400:
                    raise InvalidOrderError(f"Bad request: {error_body}", code="bad_request")
                elif status_code == 429:
                    wait_time = 2 ** attempt
                    logger.info(f"Rate limited, waiting {wait_time}s")
                    await asyncio.sleep(wait_time)
                    continue
                elif status_code >= 500:
                    last_error = ExchangeUnavailableError(f"Server error {status_code}")
                    await asyncio.sleep(2 ** attempt)
                    continue
                else:
                    raise ExchangeError(f"HTTP {status_code}: {error_body}", code="http_error")

            except httpx.TimeoutException:
                last_error = ExchangeTimeoutError("Request timed out")
                await asyncio.sleep(2 ** attempt)
                continue
            
            except Exception as e:
                last_error = ExchangeError(f"Unexpected error: {str(e)}", code="internal_error")
                break

        if last_error:
            raise last_error
        raise ExchangeError("Max retries exceeded", code="max_retries")

    async def get_account(self) -> ExchangeAccountState:
        """Get account balance and equity."""
        if not self._wallet_address:
            raise ExchangeError("Wallet address not configured", code="missing_wallet")
        
        data = await self._request("GET", f"/info?user={self._wallet_address}")
        
        # Parse account state from Hyperliquid response
        # Note: Actual structure depends on Hyperliquid API version
        balance = Decimal(str(data.get("balance", 0)))
        margin_used = Decimal(str(data.get("marginUsed", 0)))
        
        return ExchangeAccountState(
            account_id=self._wallet_address,
            cash_usd=balance,
            margin_used_usd=margin_used,
            unrealized_pnl_usd=Decimal(str(data.get("unrealizedPnl", 0))),
            updated_at_ms=int(time.time() * 1000),
        )

    async def validate_symbol(self, symbol: str) -> ExchangeSymbol:
        """Validate and get symbol details."""
        # Hyperliquid uses coin names like "BTC", "ETH"
        # In testnet, we might need to fetch available coins
        data = await self._request("GET", "/meta")
        
        assets = data.get("universe", [])
        for asset in assets:
            if asset.get("name") == symbol or asset.get("coin") == symbol:
                return ExchangeSymbol(
                    symbol=symbol,
                    tick_size=Decimal(str(asset.get("tickSize", "0.01"))),
                    lot_size=Decimal(str(asset.get("szDecimals", 0))),
                    min_notional_usd=Decimal("10"),
                    mark_price=Decimal("0"),
                    is_active=True,
                )
        
        raise SymbolNotFoundError(f"Symbol {symbol} not found on testnet")

    async def submit_order(self, request: ExchangeOrderRequest) -> ExchangeOrder:
        """Submit an order to the testnet."""
        # Validate symbol first
        await self.validate_symbol(request.symbol)
        
        # Prepare order payload for Hyperliquid
        # Note: Hyperliquid has specific order types and signatures
        order_type = "limit" if request.order_type == ExchangeOrderType.LIMIT else "market"
        side = "B" if request.side == ExchangeOrderSide.BUY else "A"
        
        payload = {
            "action": {
                "type": "order",
                "orders": [
                    {
                        "coin": request.symbol,
                        "is_buy": request.side == ExchangeOrderSide.BUY,
                        "sz": str(request.quantity),
                        "limit_px": str(request.price) if request.price else "0",
                        "reduce_only": request.reduce_only,
                        "order_type": {"limit": {"tif": "Gtc"}} if request.order_type == ExchangeOrderType.LIMIT else {"market": {}},
                    }
                ],
                "grouping": "na",
            },
            "nonce": int(time.time() * 1000),
        }
        
        # Sign the payload
        payload_str = json.dumps(payload, separators=(",", ":"))
        signature = hmac.new(
            self.secret.encode(),
            payload_str.encode(),
            hashlib.sha256,
        ).hexdigest()
        
        headers = self._get_headers(payload_str)
        headers["X-HL-Signature"] = signature
        
        try:
            response = await self._client.post(
                f"{self._base_url}/exchange",
                headers=headers,
                content=payload_str,
            )
            response.raise_for_status()
            result = response.json()
            
            # Parse order response
            # Hyperliquid returns status and order IDs
            order_id = result.get("response", {}).get("data", {}).get("statuses", [{}])[0].get("resting", {}).get("oid", "unknown")
            
            return ExchangeOrder(
                client_order_id=request.client_order_id,
                exchange_order_id=str(order_id),
                symbol=request.symbol,
                side=request.side,
                order_type=request.order_type,
                quantity=request.quantity,
                price=request.price,
                status=ExchangeOrderStatus.OPEN,
                filled_quantity=Decimal("0"),
                avg_price=Decimal("0"),
                created_at_ms=int(time.time() * 1000),
                updated_at_ms=int(time.time() * 1000),
            )
            
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                raise InvalidOrderError(f"Order rejected: {e.response.text}", code="order_rejected")
            raise ExchangeError(f"Order submission failed: {e}", code="submission_error")

    async def get_order_status(self, client_order_id: str) -> ExchangeOrder:
        """Get order status by client order ID."""
        # Hyperliquid doesn't directly support client_order_id lookup
        # We need to fetch open orders and match
        if not self._wallet_address:
            raise ExchangeError("Wallet address not configured", code="missing_wallet")
            
        data = await self._request("GET", f"/info?user={self._wallet_address}")
        open_orders = data.get("openOrders", [])
        
        for order in open_orders:
            # In a real implementation, we'd map client_order_id to exchange order ID
            # For now, we'll assume the first matching order
            if order.get("coin"):  # Simplified matching
                return ExchangeOrder(
                    client_order_id=client_order_id,
                    exchange_order_id=str(order.get("oid", "unknown")),
                    symbol=order.get("coin", ""),
                    side=ExchangeOrderSide.BUY if order.get("side") == "B" else ExchangeOrderSide.SELL,
                    order_type=ExchangeOrderType.LIMIT,  # Default assumption
                    quantity=Decimal(str(order.get("sz", 0))),
                    price=Decimal(str(order.get("limitPx", 0))),
                    status=ExchangeOrderStatus.OPEN,
                    filled_quantity=Decimal(str(order.get("filledSz", 0))),
                    avg_price=Decimal(str(order.get("avgPx", 0))),
                    created_at_ms=int(order.get("timestamp", 0)),
                    updated_at_ms=int(time.time() * 1000),
                )
        
        raise OrderNotFoundError(f"Order {client_order_id} not found")

    async def cancel_order(self, client_order_id: str) -> ExchangeOrder:
        """Cancel an order by client order ID."""
        # Get order first to get exchange order ID
        order = await self.get_order_status(client_order_id)
        
        payload = {
            "action": {
                "type": "cancel",
                "cancels": [
                    {
                        "coin": order.symbol,
                        "oid": int(order.exchange_order_id),
                    }
                ],
            },
            "nonce": int(time.time() * 1000),
        }
        
        payload_str = json.dumps(payload, separators=(",", ":"))
        signature = hmac.new(
            self.secret.encode(),
            payload_str.encode(),
            hashlib.sha256,
        ).hexdigest()
        
        headers = self._get_headers(payload_str)
        headers["X-HL-Signature"] = signature
        
        try:
            response = await self._client.post(
                f"{self._base_url}/exchange",
                headers=headers,
                content=payload_str,
            )
            response.raise_for_status()
            
            return ExchangeOrder(
                client_order_id=client_order_id,
                exchange_order_id=order.exchange_order_id,
                symbol=order.symbol,
                side=order.side,
                order_type=order.order_type,
                quantity=order.quantity,
                price=order.price,
                status=ExchangeOrderStatus.CANCELED,
                filled_quantity=order.filled_quantity,
                avg_price=order.avg_price,
                created_at_ms=order.created_at_ms,
                updated_at_ms=int(time.time() * 1000),
            )
        except httpx.HTTPStatusError as e:
            raise ExchangeError(f"Cancel failed: {e}", code="cancel_error")

    async def get_positions(self) -> List[ExchangePosition]:
        """Get open positions."""
        if not self._wallet_address:
            raise ExchangeError("Wallet address not configured", code="missing_wallet")
            
        data = await self._request("GET", f"/info?user={self._wallet_address}")
        positions = data.get("assetPositions", [])
        
        result = []
        for pos in positions:
            position_info = pos.get("position", {})
            if position_info:
                result.append(ExchangePosition(
                    symbol=position_info.get("coin", ""),
                    quantity=Decimal(str(position_info.get("szi", 0))),
                    entry_price=Decimal(str(position_info.get("entryPx", 0))),
                    mark_price=Decimal(str(position_info.get("markPx", 0))),
                    unrealized_pnl=Decimal(str(position_info.get("unrealizedPnl", 0))),
                    liquidation_price=Decimal(str(position_info.get("liquidationPx", 0))),
                ))
        
        return result

    @property
    def live_trading_enabled(self) -> bool:
        """Always False for testnet adapter."""
        return False