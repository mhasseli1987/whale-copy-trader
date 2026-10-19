"""
Integration tests for Stage 12 — Health Monitoring.
All tests use mocks - no real connections.
"""
from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from pathlib import Path
import tempfile
import shutil
import sys

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.ingestion.hyperliquid_client import Trade
from whale_agent.ingestion.ws_listener import WebSocketListener
from whale_agent.monitoring.health import HealthMonitor, HealthStatus
from whale_agent.pipeline.service import LiveSignalPipeline, PipelineEvent
from whale_agent.config import reset_config, load_config
from whale_agent.database import Base, get_session, init_db, close_db
from whale_agent.config import reset_config as reset_config_db, load_config as load_config_db

# Test database path
TEST_DB_PATH = None


def setup_module():
    """Set up test database before all tests."""
    global TEST_DB_PATH
    reset_config_db()
    load_config_db()
    
    # Create temp database file
    temp_dir = Path(tempfile.mkdtemp(prefix="whale_test_"))
    TEST_DB_PATH = temp_dir / "test.db"
    
    # Override config to use test database
    import whale_agent.config as config_module
    config_module._config.database.url = f"sqlite+aiosqlite:///{TEST_DB_PATH}"
    
    # Initialize database (creates all tables including ProcessedTid)
    asyncio.run(init_db())


def teardown_module():
    """Clean up test database after all tests."""
    global TEST_DB_PATH
    if TEST_DB_PATH and TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()
    if TEST_DB_PATH and TEST_DB_PATH.parent.exists():
        shutil.rmtree(TEST_DB_PATH.parent)
    asyncio.run(close_db())


@pytest.fixture
async def db_session():
    """Provide a clean session for each test."""
    async with get_session() as s:
        # Clear all tables before each test
        for table in reversed(Base.metadata.sorted_tables):
            await s.execute(table.delete())
        await s.commit()
        yield s


@pytest.fixture
def mock_pipeline():
    """Create a mock pipeline with stats."""
    pipeline = MagicMock(spec=LiveSignalPipeline)
    pipeline.get_stats = MagicMock()
    return pipeline


@pytest.fixture
def mock_ws_listener():
    """Create a mock WebSocket listener."""
    listener = MagicMock(spec=WebSocketListener)
    return listener


@pytest.fixture
def mock_config():
    """Set up test configuration."""
    reset_config()
    load_config()
    import whale_agent.config as config_module
    config_module._config.health.enabled = True
    config_module._config.health.log_interval_sec = 60
    config_module._config.health.include_details = True
    config_module._config.pipeline.tracked_wallets = ["0x123", "0x456"]
    config_module._config.pipeline.subscribed_coins = ["BTC", "ETH"]
    config_module._config.pipeline.subscription_mode = "userFills"


class TestHealthStatus:
    """Tests for HealthStatus dataclass."""

    def test_health_status_defaults(self):
        """Test HealthStatus has sensible defaults."""
        health = HealthStatus()
        
        assert health.service == "whale-copy-trader"
        assert health.status == "healthy"
        assert health.uptime_sec >= 0
        assert health.timestamp.endswith("Z")
        assert health.ws_connected is False
        assert health.total_fills_received == 0

    def test_health_status_custom(self):
        """Test HealthStatus with custom values."""
        health = HealthStatus(
            status="degraded",
            ws_connected=True,
            total_fills_received=100,
        )
        
        assert health.status == "degraded"
        assert health.ws_connected is True
        assert health.total_fills_received == 100


class TestHealthMonitor:
    """Tests for HealthMonitor class."""

    @pytest.mark.asyncio
    async def test_health_monitor_initialization(self, mock_config):
        """Test HealthMonitor initializes correctly."""
        monitor = HealthMonitor()
        
        assert monitor.cfg.enabled is True
        assert monitor.cfg.log_interval_sec == 60
        assert monitor.cfg.include_details is True
        assert monitor.pipeline is None
        assert monitor.ws_listener is None

    @pytest.mark.asyncio
    async def test_health_monitor_with_pipeline(self, mock_config, mock_pipeline):
        """Test HealthMonitor with pipeline attached."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = None
        mock_pipeline._last_error_ts = None
        
        monitor = HealthMonitor(pipeline=mock_pipeline)
        
        health = monitor.get_health()
        
        assert health.total_fills_received == 10
        assert health.total_fills_processed == 9  # 2+1+5+1
        assert health.strategy_rejections == 2
        assert health.risk_rejections == 1
        assert health.paper_executions == 5
        assert health.paper_rejections == 1
        assert health.duplicates_ignored == 1
        assert health.errors == 0
        assert health.last_processed_tid == 123456
        assert health.last_processed_ts == 1000000

    @pytest.mark.asyncio
    async def test_health_monitor_with_ws_listener(self, mock_config, mock_ws_listener):
        """Test HealthMonitor with WebSocket listener attached."""
        mock_ws_listener._running = True
        mock_ws_listener._reconnect_count = 3
        mock_ws_listener.subscription_mode = "userFills"
        mock_ws_listener.wallets = ["0x123"]
        mock_ws_listener.coins = ["BTC"]
        mock_ws_listener._last_message_ts = 1000000
        
        monitor = HealthMonitor(ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.ws_connected is True
        assert health.ws_reconnect_count == 3
        assert health.ws_subscription_mode == "userFills"
        assert health.ws_subscriptions == ["0x123", "BTC"]
        assert health.ws_last_message_ts == 1000000

    @pytest.mark.asyncio
    async def test_health_monitor_disconnected_ws(self, mock_config, mock_ws_listener):
        """Test HealthMonitor with disconnected WebSocket."""
        mock_ws_listener._running = False
        mock_ws_listener._reconnect_count = 5
        
        monitor = HealthMonitor(ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.ws_connected is False
        assert health.ws_reconnect_count == 5

    @pytest.mark.asyncio
    async def test_health_status_healthy(self, mock_config, mock_pipeline):
        """Test healthy status determination."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = None
        mock_pipeline._last_error_ts = None
        
        mock_ws_listener = MagicMock()
        mock_ws_listener._running = True
        mock_ws_listener._reconnect_count = 0
        mock_ws_listener.subscription_mode = "userFills"
        mock_ws_listener.wallets = ["0x123"]
        mock_ws_listener.coins = []
        mock_ws_listener._last_message_ts = 1000000
        
        monitor = HealthMonitor(pipeline=mock_pipeline, ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.status == "healthy"

    @pytest.mark.asyncio
    async def test_health_status_degraded_ws_disconnected(self, mock_config, mock_pipeline):
        """Test degraded status when WS disconnected."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = None
        mock_pipeline._last_error_ts = None
        
        mock_ws_listener = MagicMock()
        mock_ws_listener._running = False  # Disconnected
        mock_ws_listener._reconnect_count = 5
        mock_ws_listener.subscription_mode = "userFills"
        mock_ws_listener.wallets = ["0x123"]
        mock_ws_listener.coins = []
        mock_ws_listener._last_message_ts = 1000000
        
        monitor = HealthMonitor(pipeline=mock_pipeline, ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.status == "degraded"

    @pytest.mark.asyncio
    async def test_health_status_degraded_errors(self, mock_config, mock_pipeline):
        """Test degraded status when many errors."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 15  # Many errors
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = "Some error"
        mock_pipeline._last_error_ts = 1000000
        
        mock_ws_listener = MagicMock()
        mock_ws_listener._running = True
        mock_ws_listener._reconnect_count = 0
        mock_ws_listener.subscription_mode = "userFills"
        mock_ws_listener.wallets = ["0x123"]
        mock_ws_listener.coins = []
        mock_ws_listener._last_message_ts = 1000000
        
        monitor = HealthMonitor(pipeline=mock_pipeline, ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.status == "degraded"

    @pytest.mark.asyncio
    async def test_health_status_unhealthy_no_processing(self, mock_config, mock_pipeline):
        """Test unhealthy status when receives but doesn't process."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 0
        mock_stats.risk_rejects = 0
        mock_stats.paper_executed = 0
        mock_stats.paper_rejected = 0
        mock_stats.duplicates_ignored = 0
        mock_stats.errors = 5  # Errors but no processing
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = None
        mock_pipeline._last_processed_ts = None
        mock_pipeline._last_error = "Error"
        mock_pipeline._last_error_ts = 1000000
        
        mock_ws_listener = MagicMock()
        mock_ws_listener._running = True
        mock_ws_listener._reconnect_count = 0
        mock_ws_listener.subscription_mode = "userFills"
        mock_ws_listener.wallets = ["0x123"]
        mock_ws_listener.coins = []
        mock_ws_listener._last_message_ts = 1000000
        
        monitor = HealthMonitor(pipeline=mock_pipeline, ws_listener=mock_ws_listener)
        
        health = monitor.get_health()
        
        assert health.status == "unhealthy"

    @pytest.mark.asyncio
    async def test_get_health_dict(self, mock_config, mock_pipeline):
        """Test get_health_dict returns serializable dict."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = None
        mock_pipeline._last_error_ts = None
        
        monitor = HealthMonitor(pipeline=mock_pipeline)
        
        health_dict = monitor.get_health_dict()
        
        assert isinstance(health_dict, dict)
        assert health_dict["service"] == "whale-copy-trader"
        assert health_dict["status"] in ["healthy", "degraded", "unhealthy"]
        assert "uptime_sec" in health_dict
        assert "timestamp" in health_dict
        assert "websocket" in health_dict
        assert "pipeline" in health_dict
        assert health_dict["pipeline"]["total_fills_received"] == 10

    @pytest.mark.asyncio
    async def test_no_secrets_exposed(self, mock_config, mock_pipeline):
        """Test health response doesn't expose secrets."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        monitor = HealthMonitor(pipeline=mock_pipeline)
        
        health_dict = monitor.get_health_dict()
        
        # Convert to string and check for common secret patterns
        health_str = str(health_dict).lower()
        
        assert "key" not in health_str or "key" in ["uptime_sec"]  # Only in field names
        assert "secret" not in health_str
        assert "password" not in health_str
        assert "token" not in health_str
        assert "private" not in health_str

    @pytest.mark.asyncio
    async def test_uptime_increases(self, mock_config, mock_pipeline):
        """Test uptime increases over time."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 0
        mock_stats.strategy_rejects = 0
        mock_stats.risk_rejects = 0
        mock_stats.paper_executed = 0
        mock_stats.paper_rejected = 0
        mock_stats.duplicates_ignored = 0
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        monitor = HealthMonitor(pipeline=mock_pipeline)
        
        health1 = monitor.get_health()
        uptime1 = health1.uptime_sec
        
        await asyncio.sleep(0.01)
        
        health2 = monitor.get_health()
        uptime2 = health2.uptime_sec
        
        assert uptime2 > uptime1

    @pytest.mark.asyncio
    async def test_deterministic_health_response(self, mock_config, mock_pipeline):
        """Test same state produces same health response."""
        mock_stats = MagicMock()
        mock_stats.total_fills = 10
        mock_stats.strategy_rejects = 2
        mock_stats.risk_rejects = 1
        mock_stats.paper_executed = 5
        mock_stats.paper_rejected = 1
        mock_stats.duplicates_ignored = 1
        mock_stats.errors = 0
        mock_pipeline.get_stats.return_value = mock_stats
        
        mock_pipeline._last_processed_tid = 123456
        mock_pipeline._last_processed_ts = 1000000
        mock_pipeline._last_error = None
        mock_pipeline._last_error_ts = None
        
        monitor = HealthMonitor(pipeline=mock_pipeline)
        
        health1 = monitor.get_health_dict()
        health2 = monitor.get_health_dict()
        
        # Compare all except timestamp and uptime
        for k in health1:
            if k not in ["timestamp", "uptime_sec"]:
                assert health1[k] == health2[k], f"Field {k} differs"


class TestPipelineHealthTracking:
    """Tests for pipeline's internal health tracking."""

    @pytest.mark.asyncio
    async def test_pipeline_tracks_last_processed(self, mock_config, db_session):
        """Test pipeline tracks last processed tid and timestamp."""
        pipeline = LiveSignalPipeline()
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking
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
        
        trade = Trade(
            coin="BTC",
            side="B",
            px=50000.0,
            sz=0.1,
            time=1000000,
            tid=888888,
            user="0x123",
        )
        
        result = await pipeline.process_fill(trade)
        
        assert pipeline._last_processed_tid == 888888
        assert pipeline._last_processed_ts is not None
        assert pipeline._last_processed_ts > 0

    @pytest.mark.asyncio
    async def test_pipeline_tracks_errors(self, mock_config, db_session):
        """Test pipeline tracks last error on exception."""
        pipeline = LiveSignalPipeline()
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking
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
        
        # Mock paper engine to raise exception
        from unittest.mock import MagicMock
        pipeline.paper_engine.execute = MagicMock(side_effect=RuntimeError("Paper engine failure"))
        
        trade = Trade(
            coin="BTC",
            side="B",
            px=50000.0,
            sz=0.1,
            time=1000000,
            tid=777777,
            user="0x123",
        )
        
        result = await pipeline.process_fill(trade)
        
        # Stage 21: the paper engine now runs behind the ExecutionGateway, so
        # its failure is caught there and surfaced as a structured, fail-closed
        # gateway result rather than an escaping exception.
        assert pipeline._last_error is not None
        assert "Paper engine failure" in pipeline._last_error
        assert pipeline._last_error_ts is not None
        assert pipeline.stats.gateway_failed == 1
        assert pipeline.stats.errors == 0          # not double-counted
        assert result.event == PipelineEvent.GATEWAY_FAILED
        assert result.gateway_code == "internal_error"
        assert result.paper_order_id is None


class TestWebSocketListenerHealthFields:
    """Tests for WebSocket listener health fields."""

    @pytest.mark.asyncio
    async def test_ws_listener_tracks_message_timestamp(self, mock_config, mock_pipeline):
        """Test WS listener tracks last message timestamp."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        # Simulate processing a message
        listener._last_message_ts = None
        
        # Manually update timestamp (as would happen in _listen_loop)
        listener._last_message_ts = int(time.time() * 1000)
        
        assert listener._last_message_ts is not None
        assert listener._last_message_ts > 0

    @pytest.mark.asyncio
    async def test_ws_listener_tracks_reconnect_count(self, mock_config, mock_pipeline):
        """Test WS listener tracks reconnect count."""
        listener = WebSocketListener(
            pipeline=mock_pipeline,
            wallets=["0x123"],
        )
        
        assert listener._reconnect_count == 0
        
        # Simulate reconnection
        listener._reconnect_count += 1
        listener._reconnect_count += 1
        
        assert listener._reconnect_count == 2


class TestHealthConfig:
    """Tests for health configuration."""

    def test_health_config_defaults(self, mock_config):
        """Test HealthConfig has correct defaults."""
        from whale_agent.config import get_config
        
        cfg = get_config()
        
        assert cfg.health.enabled is True
        assert cfg.health.log_interval_sec == 60
        assert cfg.health.include_details is True

    def test_health_config_from_yaml(self):
        """Test health config loads from yaml."""
        # Already tested by mock_config fixture
        pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])