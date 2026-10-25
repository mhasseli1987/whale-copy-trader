"""
Stage 11 — Hyperliquid WebSocket Listener.
Connects Hyperliquid WebSocket to the LiveSignalPipeline.

Flow:
  Hyperliquid WebSocket
  → fill event
  → normalization
  → persistent tid deduplication
  → Strategy → Risk → Paper Execution
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING
import websockets

from whale_agent.ingestion.hyperliquid_client import HyperliquidClient, Trade
from whale_agent.config import get_config, reset_config

if TYPE_CHECKING:
    from whale_agent.pipeline.service import LiveSignalPipeline

logger = logging.getLogger(__name__)


class WebSocketListener:
    """
    WebSocket listener for Hyperliquid real-time fills.
    
    Subscribes to userFills or trades stream, normalizes events,
    and forwards to the LiveSignalPipeline for processing.
    
    Features:
    - Automatic reconnection with exponential backoff
    - Bounded retry delays
    - Malformed message handling
    - Graceful shutdown
    - Configurable via config.yaml
    - Health monitoring support (Stage 12)
    """

    def __init__(
        self,
        pipeline: Optional["LiveSignalPipeline"] = None,
        wallets: Optional[List[str]] = None,
        coins: Optional[List[str]] = None,
        subscription_mode: str = "userFills",
    ) -> None:
        """
        Initialize the WebSocket listener.
        
        Args:
            pipeline: LiveSignalPipeline instance (creates new if None)
            wallets: List of wallet addresses to track (for userFills mode)
            coins: List of coins to track (for trades mode)
            subscription_mode: "userFills" or "trades"
        """
        self.cfg = get_config()
        self.pipeline = pipeline or LiveSignalPipeline()
        self.wallets = wallets or self.cfg.pipeline.tracked_wallets
        self.coins = coins or self.cfg.pipeline.subscribed_coins
        self.subscription_mode = subscription_mode
        self.client = HyperliquidClient()
        self._running = False
        self._listen_task: Optional[asyncio.Task] = None
        self._reconnect_delay = self.cfg.hyperliquid.ws_reconnect_delay_sec
        self._max_reconnect_delay = self.cfg.hyperliquid.ws_max_reconnect_delay_sec
        
        # Health monitoring fields (Stage 12)
        self._last_message_ts: Optional[int] = None
        self._reconnect_count: int = 0

    async def start(self) -> None:
        """Start the WebSocket listener."""
        if self._running:
            logger.warning("WebSocket listener already running")
            return
        
        self._running = True
        logger.info(f"Starting WebSocket listener (mode={self.subscription_mode})")
        self._listen_task = asyncio.create_task(self._listen_loop())

    async def stop(self) -> None:
        """Gracefully stop the WebSocket listener."""
        if not self._running:
            return
        
        logger.info("Stopping WebSocket listener...")
        self._running = False
        
        if self._listen_task:
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass
        
        if self.client._ws:
            await self.client._ws.close()
        
        logger.info("WebSocket listener stopped")

    async def _listen_loop(self) -> None:
            """Main listen loop with automatic reconnection."""
            subscriptions = self._build_subscriptions()
        
            while self._running:
                try:
                    await self.client.ws_connect()
                
                    # Subscribe to streams
                    for sub in subscriptions:
                        await self._send_subscription(sub)
                
                    logger.info("WebSocket connected and subscribed")
                    self._reconnect_delay = self.cfg.hyperliquid.ws_reconnect_delay_sec
                
                    # Process messages
                    async for msg in self.client.ws_iter_messages():
                        if not self._running:
                            break
                        # Track last message timestamp for health
                        self._last_message_ts = int(time.time() * 1000)
                        await self._process_message(msg)
                   
                except websockets.ConnectionClosed:
                    logger.info("WebSocket connection closed")
                except Exception as e:
                    logger.error(f"WebSocket error: {e}")
            
                if not self._running:
                    break
            
                # Increment reconnect counter for health
                self._reconnect_count += 1
            
                # Exponential backoff reconnection
                logger.warning(
                    f"Reconnecting in {self._reconnect_delay}s "
                    f"(max={self._max_reconnect_delay}s)..."
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    self._max_reconnect_delay
                )

    def _build_subscriptions(self) -> List[Dict[str, Any]]:
        """Build subscription messages based on config."""
        subs = []
        
        if self.subscription_mode == "userFills":
            for wallet in self.wallets:
                subs.append({
                    "method": "subscribe",
                    "subscription": {"type": "userFills", "user": wallet}
                })
        elif self.subscription_mode == "trades":
            for coin in self.coins:
                subs.append({
                    "method": "subscribe",
                    "subscription": {"type": "trades", "coin": coin}
                })
        else:
            logger.warning(f"Unknown subscription_mode: {self.subscription_mode}")
        
        return subs

    async def _send_subscription(self, sub: Dict[str, Any]) -> None:
        """Send a subscription message."""
        try:
            await self.client._ws.send(json.dumps(sub))
            logger.debug(f"Subscribed: {sub}")
        except Exception as e:
            logger.error(f"Failed to send subscription: {e}")
            raise

    async def _process_message(self, msg: Dict[str, Any]) -> None:
        """Process incoming WebSocket message."""
        try:
            # Hyperliquid WS messages have format: {"channel": "...", "data": {...}}
            channel = msg.get("channel", "")
            data = msg.get("data", {})
            
            if channel == "userFills" or channel == "trades":
                if channel == "userFills" and isinstance(data, dict):
                    # userFills payload: {"isSnapshot": bool, "user": "0x...", "fills": [...]}
                    ws_user = data.get("user", "")
                    raw_fills = data.get("fills") or []
                    fills = [dict(f, user=ws_user) for f in raw_fills] if ws_user else raw_fills
                else:
                    # "trades" channel: data is a list of fills
                    fills = data if isinstance(data, list) else [data]
                for fill in fills:
                    trade = self._normalize_fill(fill)
                    if trade:
                        await self.pipeline.process_fill(trade)
            elif channel == "subscriptionResponse":
                logger.debug(f"Subscription confirmed: {data}")
            else:
                logger.debug(f"Unhandled channel: {channel}")
                
        except Exception as e:
            logger.error(f"Error processing message: {e}")

    def _normalize_fill(self, fill: Dict[str, Any]) -> Optional[Trade]:
        """Normalize Hyperliquid fill to Trade model."""
        try:
            # Required fields
            coin = fill.get("coin", "")
            side = fill.get("side", "")  # "B" or "A"
            px = float(fill.get("px", 0))
            sz = float(fill.get("sz", 0))
            time_ms = int(fill.get("time", 0))
            tid = int(fill.get("tid", 0))
            # "trades" channel sends users: [taker, maker] (list),
            # "userFills" channel sends user: "0x..." (string)
            user = fill.get("user", "")
            if not user:
                users = fill.get("users")
                if isinstance(users, list) and users:
                    user = users[0]
            
            if not all([coin, side, time_ms, tid, user]):
                logger.warning(f"Incomplete fill data: {fill}")
                return None
            
            if px <= 0 or sz <= 0:
                logger.warning(f"Invalid price/size: px={px}, sz={sz}")
                return None
            
            return Trade(
                coin=coin,
                side=side,
                px=px,
                sz=sz,
                time=time_ms,
                tid=tid,
                user=user,
            )
        except (ValueError, TypeError) as e:
            logger.error(f"Failed to normalize fill: {e}")
            return None


async def run_websocket_listener(
    pipeline: Optional["LiveSignalPipeline"] = None,
    wallets: Optional[List[str]] = None,
    coins: Optional[List[str]] = None,
    subscription_mode: Optional[str] = None,
) -> None:
    """
    Convenience function to run the WebSocket listener.
    
    Args:
        pipeline: Pipeline instance (creates new if None)
        wallets: Wallets to track (uses config if None)
        coins: Coins to track (uses config if None)
        subscription_mode: Override subscription mode
    """
    cfg = get_config()
    listener = WebSocketListener(
        pipeline=pipeline,
        wallets=wallets or cfg.pipeline.tracked_wallets,
        coins=coins or cfg.pipeline.subscribed_coins,
        subscription_mode=subscription_mode or cfg.pipeline.subscription_mode,
    )
    
    try:
        await listener.start()
        # Keep running until cancelled
        while True:
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        logger.info("WebSocket listener cancelled")
    finally:
        await listener.stop()
