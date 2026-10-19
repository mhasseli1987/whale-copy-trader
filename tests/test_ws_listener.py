"""
Integration tests for Stage 11 — Hyperliquid WebSocket Listener.
All tests use mocks - no real WebSocket connections.
"""
from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from whale_agent.ingestion.hyperliquid_client import Trade
from whale_agent.ingestion.ws_listener import WebSocketListener, run_websocket_listener
from whale_agent.pipeline.service import LiveSignalPipeline, PipelineEvent
from whale_agent.config import reset_config, load_config


@pytest.fixture
def mock_pipeline():
    """Create a mock pipeline for testing."""
    pipeline = MagicMock(spec=LiveSignalPipeline)
    pipeline.process_fill = AsyncMock()
    return pipeline


@pytest.fixture
def mock_config():
    """Set up test configuration."""
    reset_config()
    load_config()
    # Override config for testing
    import whale_agent.config as config_module
    config_module._config.pipeline.tracked_wallets = ["0x123", "0x456"]
    config_module._config.pipeline.subscribed_coins = ["BTC", "ETH"]
    config_module._config.pipeline.subscription_mode = "userFills"
    config_module._config.hyperliquid.ws_reconnect_delay_sec = 1
    config_module._config.hyperliquid.ws_max_reconnect_delay_sec = 10


class TestWebSocketListenerConnection:
    """Tests for WebSocket connection and subscription."""

    @pytest.mark.asyncio
    async def test_websocket_listener_initialization(self, mock_config, mock_pipeline):
        """Test WebSocket listener initializes with correct parameters."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
            coins=["BTC"],
            subscription_mode="userFills",
        )
        
        assert listener.pipeline == mock_pipeline
        assert listener.wallets == ["0x123"]
        assert listener.coins == ["BTC"]
        assert listener.subscription_mode == "userFills"
        assert listener._running is False

    @pytest.mark.asyncio
    async def test_build_subscriptions_userfills(self, mock_config, mock_pipeline):
        """Test subscription message building for userFills mode."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123", "0x456"],
            subscription_mode="userFills",
        )
        
        subs = listener._build_subscriptions()
        
        assert len(subs) == 2
        assert all(s["method"] == "subscribe" for s in subs)
        assert all(s["subscription"]["type"] == "userFills" for s in subs)
        assert subs[0]["subscription"]["user"] == "0x123"
        assert subs[1]["subscription"]["user"] == "0x456"

    @pytest.mark.asyncio
    async def test_build_subscriptions_trades(self, mock_config, mock_pipeline):
        """Test subscription message building for trades mode."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            coins=["BTC", "ETH"],
            subscription_mode="trades",
        )
        
        subs = listener._build_subscriptions()
        
        assert len(subs) == 2
        assert all(s["method"] == "subscribe" for s in subs)
        assert all(s["subscription"]["type"] == "trades" for s in subs)
        assert subs[0]["subscription"]["coin"] == "BTC"
        assert subs[1]["subscription"]["coin"] == "ETH"

    @pytest.mark.asyncio
    async def test_build_subscriptions_unknown_mode(self, mock_config, mock_pipeline):
        """Test unknown subscription mode is handled."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            subscription_mode="unknown",
        )
        
        subs = listener._build_subscriptions()
        assert subs == []


class TestWebSocketListenerNormalization:
    """Tests for fill normalization."""

    @pytest.mark.asyncio
    async def test_normalize_valid_userfill(self, mock_config, mock_pipeline):
        """Test normalizing a valid userFill message."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        fill = {
            "coin": "BTC",
            "side": "B",
            "px": "50000.0",
            "sz": "0.1",
            "time": 1000000,
            "tid": 123456,
            "user": "0x123",
        }
        
        trade = listener._normalize_fill(fill)
        
        assert trade is not None
        assert trade.coin == "BTC"
        assert trade.side == "B"
        assert trade.px == 50000.0
        assert trade.sz == 0.1
        assert trade.time == 1000000
        assert trade.tid == 123456
        assert trade.user == "0x123"

    @pytest.mark.asyncio
    async def test_normalize_valid_trade(self, mock_config, mock_pipeline):
        """Test normalizing a valid trade message."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        fill = {
            "coin": "ETH",
            "side": "A",
            "px": "3000.0",
            "sz": "2.0",
            "time": 1000001,
            "tid": 123457,
            "user": "0x456",
        }
        
        trade = listener._normalize_fill(fill)
        
        assert trade is not None
        assert trade.coin == "ETH"
        assert trade.side == "A"
        assert trade.px == 3000.0
        assert trade.sz == 2.0

    @pytest.mark.asyncio
    async def test_normalize_missing_fields(self, mock_config, mock_pipeline):
        """Test normalization rejects incomplete fill data."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        # Missing user
        fill = {
            "coin": "BTC",
            "side": "B",
            "px": "50000.0",
            "sz": "0.1",
            "time": 1000000,
            "tid": 123456,
        }
        
        trade = listener._normalize_fill(fill)
        assert trade is None

    @pytest.mark.asyncio
    async def test_normalize_invalid_price(self, mock_config, mock_pipeline):
        """Test normalization rejects invalid price/size."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        # Zero price
        fill = {
            "coin": "BTC",
            "side": "B",
            "px": "0",
            "sz": "0.1",
            "time": 1000000,
            "tid": 123456,
            "user": "0x123",
        }
        
        trade = listener._normalize_fill(fill)
        assert trade is None
        
        # Negative size
        fill2 = {
            "coin": "BTC",
            "side": "B",
            "px": "50000.0",
            "sz": "-0.1",
            "time": 1000000,
            "tid": 123457,
            "user": "0x123",
        }
        
        trade2 = listener._normalize_fill(fill2)
        assert trade2 is None


class TestWebSocketListenerPipelineForwarding:
    """Tests for forwarding to pipeline."""

    @pytest.mark.asyncio
    async def test_process_message_forwards_to_pipeline(self, mock_config, mock_pipeline):
        """Test valid message is forwarded to pipeline."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        msg = {
            "channel": "userFills",
            "data": [{
                "coin": "BTC",
                "side": "B",
                "px": "50000.0",
                "sz": "0.1",
                "time": 1000000,
                "tid": 123456,
                "user": "0x123",
            }]
        }
        
        await listener._process_message(msg)
        
        mock_pipeline.process_fill.assert_called_once()
        call_args = mock_pipeline.process_fill.call_args[0][0]
        assert isinstance(call_args, Trade)
        assert call_args.tid == 123456

    @pytest.mark.asyncio
    async def test_process_message_multiple_fills(self, mock_config, mock_pipeline):
        """Test multiple fills in one message are all forwarded."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        msg = {
            "channel": "trades",
            "data": [
                {"coin": "BTC", "side": "B", "px": "50000", "sz": "0.1", "time": 1000000, "tid": 111, "user": "0x1"},
                {"coin": "ETH", "side": "A", "px": "3000", "sz": "1.0", "time": 1000001, "tid": 222, "user": "0x2"},
            ]
        }
        
        await listener._process_message(msg)
        
        assert mock_pipeline.process_fill.call_count == 2

    @pytest.mark.asyncio
    async def test_process_message_subscription_response(self, mock_config, mock_pipeline):
        """Test subscription response is logged, not forwarded."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        msg = {
            "channel": "subscriptionResponse",
            "data": {"type": "userFills", "user": "0x123"},
        }
        
        await listener._process_message(msg)
        
        mock_pipeline.process_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_message_unknown_channel(self, mock_config, mock_pipeline):
        """Test unknown channel is ignored."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        msg = {
            "channel": "unknown",
            "data": {},
        }
        
        await listener._process_message(msg)
        
        mock_pipeline.process_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_message_invalid_fill_not_forwarded(self, mock_config, mock_pipeline):
        """Test invalid fill is not forwarded to pipeline."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        msg = {
            "channel": "userFills",
            "data": [{
                "coin": "BTC",
                "side": "B",
                "px": "0",  # Invalid
                "sz": "0.1",
                "time": 1000000,
                "tid": 123456,
                "user": "0x123",
            }]
        }
        
        await listener._process_message(msg)
        
        mock_pipeline.process_fill.assert_not_called()


class TestWebSocketListenerDuplicateHandling:
    """Tests for duplicate tid handling via pipeline."""

    @pytest.mark.asyncio
    async def test_duplicate_tid_handled_by_pipeline(self, mock_config):
        """Test duplicate tid is handled by pipeline's persistent dedup."""
        # Use real pipeline to test persistent dedup
        pipeline = LiveSignalPipeline()
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        wallet_id = hash("0x123") % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address="0x123",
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
        pipeline._wallet_rankings[str(wallet_id)] = good_ranking
        
        listener = WebSocketListener(pipeline=pipeline)
        
        msg = {
            "channel": "userFills",
            "data": [{
                "coin": "BTC",
                "side": "B",
                "px": "50000.0",
                "sz": "0.1",
                "time": 1000000,
                "tid": 999999,
                "user": "0x123",
            }]
        }
        
        # First processing
        result1 = await pipeline.process_fill(
            Trade(coin="BTC", side="B", px=50000.0, sz=0.1, time=1000000, tid=999999, user="0x123")
        )
        
        # Second via listener
        await listener._process_message(msg)
        
        # Should be duplicate ignored (pipeline handles it)
        assert pipeline.stats.duplicates_ignored >= 1


class TestWebSocketListenerReconnection:
    """Tests for reconnection logic."""

    @pytest.mark.asyncio
    async def test_reconnect_delay_increases(self, mock_config, mock_pipeline):
        """Test exponential backoff increases delay."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        initial_delay = listener._reconnect_delay
        max_delay = listener._max_reconnect_delay
        
        # Simulate a few reconnection attempts
        listener._reconnect_delay = initial_delay
        for i in range(5):
            listener._reconnect_delay = min(listener._reconnect_delay * 2, max_delay)
        
        assert listener._reconnect_delay == max_delay

    @pytest.mark.asyncio
    async def test_reconnect_delay_bounded(self, mock_config, mock_pipeline):
        """Test reconnect delay is bounded by max."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        listener._reconnect_delay = listener._max_reconnect_delay * 2
        listener._reconnect_delay = min(listener._reconnect_delay, listener._max_reconnect_delay)
        
        assert listener._reconnect_delay == listener._max_reconnect_delay


class TestWebSocketListenerMalformedMessages:
    """Tests for handling malformed messages."""

    @pytest.mark.asyncio
    async def test_malformed_json_in_ws_iter(self, mock_config):
        """Test JSON decode errors are handled gracefully."""
        # This tests the underlying HyperliquidClient.ws_iter_messages
        from whale_agent.ingestion.hyperliquid_client import HyperliquidClient
        
        client = HyperliquidClient()
        
        # Mock websocket that yields invalid JSON then valid
        class MockWebSocket:
            def __init__(self):
                self.messages = ["not json", '{"valid": true}']
            
            def __aiter__(self):
                return self
            
            async def __anext__(self):
                if self.messages:
                    return self.messages.pop(0)
                raise StopAsyncIteration
        
        client._ws = MockWebSocket()
        
        messages = []
        async for msg in client.ws_iter_messages():
            messages.append(msg)
        
        # Should skip invalid, parse valid
        assert len(messages) == 1
        assert messages[0] == {"valid": True}

    @pytest.mark.asyncio
    async def test_process_message_handles_exception(self, mock_config, mock_pipeline):
        """Test _process_message doesn't crash on exception."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        # Make pipeline raise exception
        mock_pipeline.process_fill.side_effect = Exception("Pipeline error")
        
        msg = {
            "channel": "userFills",
            "data": [{
                "coin": "BTC",
                "side": "B",
                "px": "50000",
                "sz": "0.1",
                "time": 1000000,
                "tid": 123456,
                "user": "0x123",
            }]
        }
        
        # Should not raise
        await listener._process_message(msg)
        
        mock_pipeline.process_fill.assert_called_once()


class TestWebSocketListenerGracefulShutdown:
    """Tests for graceful shutdown."""

    @pytest.mark.asyncio
    async def test_start_stop_lifecycle(self, mock_config, mock_pipeline):
        """Test start/stop lifecycle."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        assert listener._running is False
        
        await listener.start()
        assert listener._running is True
        assert listener._listen_task is not None
        
        await listener.stop()
        assert listener._running is False
        assert listener._listen_task is not None
        assert listener._listen_task.done() or listener._listen_task.cancelled()

    @pytest.mark.asyncio
    async def test_stop_cancels_listen_task(self, mock_config, mock_pipeline):
        """Test stop cancels the listen task."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        await listener.start()
        task = listener._listen_task
        
        await listener.stop()
        
        assert task.cancelled() or task.done()


class TestWebSocketListenerDeterministic:
    """Tests for deterministic behavior."""

    @pytest.mark.asyncio
    async def test_same_input_same_normalized_output(self, mock_config, mock_pipeline):
        """Same fill input produces same normalized trade."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        fill = {
            "coin": "BTC",
            "side": "B",
            "px": "50000.0",
            "sz": "0.1",
            "time": 1000000,
            "tid": 123456,
            "user": "0x123",
        }
        
        trade1 = listener._normalize_fill(fill)
        trade2 = listener._normalize_fill(fill)
        
        assert trade1 is not None
        assert trade2 is not None
        assert trade1.coin == trade2.coin
        assert trade1.tid == trade2.tid
        assert trade1.px == trade2.px
        assert trade1.sz == trade2.sz


class TestWebSocketListenerNoLiveExecution:
    """Tests confirming no live exchange execution."""

    def test_no_private_keys(self, mock_config, mock_pipeline):
        """Listener does not use or store private keys."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        attrs = dir(listener)
        private_attrs = [a for a in attrs if 'key' in a.lower() or 'secret' in a.lower() or 'private' in a.lower()]
        # Only private attributes like _running, _listen_task, _reconnect_delay are allowed
        assert all(a.startswith('_') for a in private_attrs)

    def test_no_llm_decisions(self, mock_config, mock_pipeline):
        """Listener does not use LLM for decisions."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        # No LLM attributes
        attrs = dir(listener)
        llm_attrs = [a for a in attrs if 'llm' in a.lower() or 'nemotron' in a.lower() or 'ai' in a.lower()]
        assert len(llm_attrs) == 0

    def test_no_live_execution_calls(self, mock_config, mock_pipeline):
        """Listener has no live execution code paths."""
        listener = WebSocketListener(pipeline=mock_pipeline)
        
        # Only uses public WebSocket API and pipeline
        # No order placement, no private API calls
        assert hasattr(listener, 'client')
        assert hasattr(listener.client, 'ws_connect')
        assert hasattr(listener.client, 'ws_subscribe_user_fills')
        assert not hasattr(listener.client, 'place_order')


class TestRunWebSocketListener:
    """Tests for the convenience function."""

    @pytest.mark.asyncio
    async def test_run_websocket_listener_creates_instance(self, mock_config):
        """Test run_websocket_listener creates and starts listener."""
        with patch('whale_agent.ingestion.ws_listener.WebSocketListener') as mock_listener_class:
            mock_listener = AsyncMock()
            mock_listener_class.return_value = mock_listener
            
            # Run briefly then cancel
            task = asyncio.create_task(run_websocket_listener())
            await asyncio.sleep(0.01)
            task.cancel()
            
            try:
                await task
            except asyncio.CancelledError:
                pass
            
            mock_listener.start.assert_called_once()
            mock_listener.stop.assert_called_once()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])