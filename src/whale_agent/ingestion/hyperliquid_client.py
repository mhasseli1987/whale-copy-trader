"""
Hyperliquid public API client (read-only).
REST endpoints for markets, trades, orderbook, user state.
WebSocket for real-time trades and orderbook updates.
"""
from __future__ import annotations
import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Dict, List, Optional
import httpx
import websockets
from loguru import logger

from whale_agent.config import get_config


@dataclass
class MarketInfo:
    name: str
    sz_decimals: int
    max_leverage: int
    only_isolated: bool


@dataclass
class Trade:
    coin: str
    side: str  # "B" or "A" (buy/sell)
    px: float
    sz: float
    time: int  # milliseconds
    tid: int
    user: str  # wallet address


@dataclass
class UserState:
    wallet: str
    margin_summary: Dict[str, Any]
    asset_positions: List[Dict[str, Any]]


class HyperliquidClient:
    """Read-only client for Hyperliquid public API."""

    def __init__(self) -> None:
        self.cfg = get_config().hyperliquid
        self._http: Optional[httpx.AsyncClient] = None
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._last_request_time = 0.0
        self._rate_limit_lock = asyncio.Lock()

    async def __aenter__(self) -> HyperliquidClient:
        self._http = httpx.AsyncClient(
            base_url=self.cfg.base_url,
            timeout=httpx.Timeout(30.0),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._http:
            await self._http.aclose()
        if self._ws:
            await self._ws.close()

    async def _rate_limit(self) -> None:
        async with self._rate_limit_lock:
            now = time.time()
            min_interval = 1.0 / self.cfg.rest_rate_limit_rps
            elapsed = now - self._last_request_time
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            self._last_request_time = time.time()

    async def _post(self, endpoint: str, payload: Dict[str, Any]) -> Any:
        await self._rate_limit()
        assert self._http is not None
        resp = await self._http.post(endpoint, json=payload)
        resp.raise_for_status()
        return resp.json()

    # ---------- Public REST endpoints ----------

    async def get_meta(self) -> Dict[str, Any]:
        """Get universe metadata (all perpetuals)."""
        return await self._post("/info", {"type": "meta"})

    async def get_meta_and_asset_ctxs(self) -> Dict[str, Any]:
        """Get meta + asset contexts (funding, oracle px, etc.)."""
        return await self._post("/info", {"type": "metaAndAssetCtxs"})

    async def get_all_mids(self) -> Dict[str, str]:
        """Get all mid prices."""
        return await self._post("/info", {"type": "allMids"})

    async def get_user_state(self, wallet: str) -> UserState:
        """Get user's open positions, margin summary."""
        data = await self._post("/info", {"type": "clearinghouseState", "user": wallet})
        return UserState(
            wallet=wallet,
            margin_summary=data.get("marginSummary", {}),
            asset_positions=data.get("assetPositions", []),
        )

    async def get_user_fills(self, wallet: str, start_time: Optional[int] = None) -> List[Trade]:
        """Get user's fill history (trades)."""
        payload: Dict[str, Any] = {"type": "userFills", "user": wallet}
        if start_time:
            payload["startTime"] = start_time
        data = await self._post("/info", payload)
        trades = []
        for f in data:
            trades.append(Trade(
                coin=f.get("coin", ""),
                side=f.get("side", ""),
                px=float(f.get("px", 0)),
                sz=float(f.get("sz", 0)),
                time=int(f.get("time", 0)),
                tid=int(f.get("tid", 0)),
                user=wallet,
            ))
        return trades

    async def get_l2_book(self, coin: str) -> Dict[str, Any]:
        """Get L2 orderbook for a coin."""
        return await self._post("/info", {"type": "l2Book", "coin": coin})

    async def get_recent_trades(self, coin: str, limit: int = 100) -> List[Trade]:
        """Get recent trades for a coin."""
        data = await self._post("/info", {"type": "recentTrades", "coin": coin, "limit": limit})
        trades = []
        for t in data:
            trades.append(Trade(
                coin=coin,
                side=t.get("side", ""),
                px=float(t.get("px", 0)),
                sz=float(t.get("sz", 0)),
                time=int(t.get("time", 0)),
                tid=int(t.get("tid", 0)),
                user=t.get("user", ""),
            ))
        return trades

    async def get_candle_snapshot(self, coin: str, interval: str, start_time: int, end_time: int) -> List[Dict[str, Any]]:
        """Get candle data (OHLCV)."""
        return await self._post("/info", {
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": interval, "startTime": start_time, "endTime": end_time}
        })

    # ---------- WebSocket ----------

    async def ws_connect(self) -> None:
        """Establish WebSocket connection."""
        self._ws = await websockets.connect(
            self.cfg.ws_url,
            ping_interval=20,
            ping_timeout=10,
            close_timeout=10,
        )
        logger.info("WebSocket connected to Hyperliquid")

    async def ws_subscribe_trades(self, coin: str) -> None:
        """Subscribe to real-time trades for a coin."""
        assert self._ws is not None
        await self._ws.send(json.dumps({
            "method": "subscribe",
            "subscription": {"type": "trades", "coin": coin}
        }))

    async def ws_subscribe_all_mids(self) -> None:
        """Subscribe to all mid prices."""
        assert self._ws is not None
        await self._ws.send(json.dumps({
            "method": "subscribe",
            "subscription": {"type": "allMids"}
        }))

    async def ws_subscribe_user_fills(self, wallet: str) -> None:
        """Subscribe to user fills (trades) for a wallet."""
        assert self._ws is not None
        await self._ws.send(json.dumps({
            "method": "subscribe",
            "subscription": {"type": "userFills", "user": wallet}
        }))

    async def ws_iter_messages(self) -> AsyncGenerator[Dict[str, Any], None]:
        """Iterate over incoming WebSocket messages."""
        assert self._ws is not None
        try:
            async for msg in self._ws:
                try:
                    yield json.loads(msg)
                except json.JSONDecodeError:
                    logger.warning("Failed to parse WS message")
        except websockets.ConnectionClosed:
            logger.info("WebSocket connection closed")
        except Exception as e:
            logger.error(f"WebSocket error: {e}")

    async def ws_reconnect_loop(self, subscriptions: List[Dict[str, Any]]) -> None:
        """Reconnect and resubscribe on disconnect."""
        delay = self.cfg.ws_reconnect_delay_sec
        while True:
            try:
                await self.ws_connect()
                for sub in subscriptions:
                    await self._ws.send(json.dumps(sub))
                delay = self.cfg.ws_reconnect_delay_sec
                async for msg in self.ws_iter_messages():
                    yield msg
            except Exception as e:
                logger.warning(f"WS disconnected: {e}, reconnecting in {delay}s")
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.cfg.ws_max_reconnect_delay_sec)


def parse_markets(meta: Dict[str, Any]) -> List[MarketInfo]:
    """Parse universe metadata into MarketInfo list."""
    universe = meta.get("universe", [])
    markets = []
    for m in universe:
        markets.append(MarketInfo(
            name=m.get("name", ""),
            sz_decimals=int(m.get("szDecimals", 0)),
            max_leverage=int(m.get("maxLeverage", 0)),
            only_isolated=bool(m.get("onlyIsolated", False)),
        ))
    return markets