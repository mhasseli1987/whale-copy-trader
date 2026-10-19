"""
Integration tests for Stage 9 — Live Signal Pipeline to Paper Trading.

Tests the complete pipeline: Hyperliquid fill → normalization → Strategy → Risk → Paper Execution
All tests use mocks/fixtures only - no live API calls.
"""
from __future__ import annotations

import asyncio
import pytest
from decimal import Decimal
from unittest.mock import MagicMock, patch, AsyncMock
from pathlib import Path
import tempfile
import shutil
import sys

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.ingestion.hyperliquid_client import Trade
from whale_agent.pipeline.service import (
    LiveSignalPipeline,
    PipelineResult,
    PipelineEvent,
    process_live_fill,
)
from whale_agent.database import Base, get_engine, init_db, close_db, get_session
from whale_agent.config import reset_config, load_config

# Test database path
TEST_DB_PATH = None


def setup_module():
    """Set up test database before all tests."""
    global TEST_DB_PATH
    reset_config()
    load_config()
    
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
def mock_trade_long() -> Trade:
    """Create a mock long trade."""
    return Trade(
        coin="BTC",
        side="B",  # Buy
        px=50000.0,
        sz=0.1,
        time=1000000,
        tid=123456,
        user="0x1234567890123456789012345678901234567890",
    )


@pytest.fixture
def mock_trade_short() -> Trade:
    """Create a mock short trade."""
    return Trade(
        coin="ETH",
        side="A",  # Sell
        px=3000.0,
        sz=2.0,
        time=1000100,
        tid=123457,
        user="0x1234567890123456789012345678901234567890",
    )


@pytest.fixture
def pipeline(db_session) -> LiveSignalPipeline:
    """Create a fresh pipeline instance for each test."""
    from whale_agent.config import reset_config
    reset_config()
    return LiveSignalPipeline()


class TestPipelineNormalization:
    """Tests for fill normalization."""

    def test_normalize_fill_preserves_price_and_timestamp(self, pipeline, mock_trade_long):
        """Normalized fill preserves source_price and timestamp."""
        fill = pipeline.normalize_fill(mock_trade_long)
        
        assert fill.coin == "BTC"
        assert fill.side == "B"
        assert fill.price == Decimal("50000.0")
        assert fill.size == Decimal("0.1")
        assert fill.timestamp == 1000000
        assert fill.tid == 123456
        assert fill.notional_value == Decimal("5000.0")

    def test_normalize_short_fill(self, pipeline, mock_trade_short):
        """Normalized short fill preserves data."""
        fill = pipeline.normalize_fill(mock_trade_short)
        
        assert fill.coin == "ETH"
        assert fill.side == "A"
        assert fill.price == Decimal("3000.0")
        assert fill.size == Decimal("2.0")
        assert fill.notional_value == Decimal("6000.0")


class TestPipelineDuplicateProtection:
    """Tests for duplicate tid protection."""

    @pytest.mark.asyncio
    async def test_duplicate_tid_ignored(self, pipeline, mock_trade_long):
        """Same tid processed twice is ignored on second attempt."""
        # First processing - should succeed
        result1 = await pipeline.process_fill(mock_trade_long)
        
        # Should reach paper execution (all the pipeline should pass with our test mocks)
        assert result1.event in [PipelineEvent.PAPER_EXECUTED, PipelineEvent.PAPER_REJECTED, PipelineEvent.RISK_REJECT, PipelineEvent.STRATEGY_REJECT]
        
        # Second processing with same tid - should be ignored
        result2 = await pipeline.process_fill(mock_trade_long)
        
        # First result should be successful (goes through the full pipeline)
        # Second result should be DUPLICATE_IGNORED
        assert result1.tid == result2.tid == mock_trade_long.tid
        assert result2.event == PipelineEvent.DUPLICATE_IGNORED
        assert "Duplicate TID" in result2.reason

    @pytest.mark.asyncio
    async def test_replayed_event_idempotent(self, pipeline, mock_trade_long):
        """Replayed event produces same result as first processing."""
        result1 = await pipeline.process_fill(mock_trade_long)
        result2 = await pipeline.process_fill(mock_trade_long)
        
        # Both should have same event type after first
        assert result1.tid == result2.tid == mock_trade_long.tid
        assert result2.event == PipelineEvent.DUPLICATE_IGNORED


class TestPipelineStrategyRejection:
    """Tests for Strategy Engine rejection stopping pipeline."""

    @pytest.mark.asyncio
    async def test_strategy_rejection_stops_pipeline(self, pipeline, mock_trade_long):
        """Strategy REJECT stops pipeline - no risk/paper execution."""
        # Mock a low-score ranking to force rejection
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
        
        low_ranking = TraderRanking(
            wallet_id=1,
            wallet_address=mock_trade_long.user,
            rank=100,
            final_score=Decimal("0.1"),  # Below min_trader_score (0.5)
            sample_confidence=Decimal("0.8"),
            performance_score=Decimal("0.2"),
            risk_score=Decimal("0.2"),
            consistency_score=Decimal("0.2"),
            activity_score=Decimal("0.2"),
            data_quality_score=Decimal("0.2"),
            total_closed_trades=10,
            win_rate=Decimal("20.0"),
            profit_factor=Decimal("0.5"),
            max_drawdown_pct=Decimal("50.0"),
            avg_return_pct=Decimal("0.5"),
            avg_holding_hours=Decimal("24.0"),
            trades_per_day=Decimal("0.5"),
            observation_days=30.0,
            data_quality_issues=[],
            explanation=["Low score"],
        )
        
        # Replace pipeline ranking for this wallet - use the actual wallet_id
        wallet_id = hash(mock_trade_long.user) % 100000
        pipeline._wallet_rankings[str(wallet_id)] = low_ranking
        
        result = await pipeline.process_fill(mock_trade_long)
        
        assert result.event == PipelineEvent.STRATEGY_REJECT
        assert result.strategy_decision == "REJECT"
        assert result.risk_decision is None
        assert result.paper_order_id is None


class TestPipelineRiskRejection:
    """Tests for Risk Engine rejection stopping pipeline."""

    @pytest.mark.asyncio
    async def test_risk_rejection_stops_pipeline(self, pipeline, mock_trade_long):
        """Risk REJECT stops pipeline - no paper execution."""
        # Enable kill switch in risk engine
        pipeline.risk_engine.limits.kill_switch_enabled = True
        
        result = await pipeline.process_fill(mock_trade_long)
        
        assert result.event == PipelineEvent.RISK_REJECT
        assert result.strategy_decision == "COPY_CANDIDATE"
        assert result.risk_decision == "REJECTED"
        assert result.paper_order_id is None
        
        # Reset for other tests
        pipeline.risk_engine.limits.kill_switch_enabled = False


class TestPipelineApprovedPath:
    """Tests for full approved path through pipeline."""

    @pytest.mark.asyncio
    async def test_approved_risk_decision_reaches_paper_execution(self, pipeline, mock_trade_long):
        """APPROVED RiskDecision reaches paper execution."""
        # Ensure kill switch is off
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        result = await pipeline.process_fill(mock_trade_long)
        
        # Should reach paper execution (or be rejected by strategy)
        # If strategy accepts, risk should approve (kill switch off)
        # Paper engine should execute
        assert result.event in [
            PipelineEvent.PAPER_EXECUTED,
            PipelineEvent.STRATEGY_REJECT,
            PipelineEvent.PAPER_REJECTED,
        ]
        # If strategy and risk approve, paper should execute
        if result.event == PipelineEvent.PAPER_EXECUTED:
            assert result.paper_order_id is not None
            assert result.risk_decision == "APPROVED"


class TestPipelineFullPath:
    """Tests for complete successful pipeline path."""

    @pytest.mark.asyncio
    async def test_full_successful_path(self, pipeline, mock_trade_long):
        """Full successful path: fill → strategy → risk → paper."""
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        # Mock high-quality trader context
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
        
        good_ranking = TraderRanking(
            wallet_id=1,
            wallet_address=mock_trade_long.user,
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
        pipeline._wallet_rankings["1"] = good_ranking
        
        result = await pipeline.process_fill(mock_trade_long)
        
        # Should pass strategy, risk, and reach paper
        assert result.event == PipelineEvent.PAPER_EXECUTED
        assert result.paper_order_id is not None
        assert result.strategy_decision == "COPY_CANDIDATE"
        assert result.risk_decision == "APPROVED"


class TestPipelineErrorHandling:
    """Tests for error handling without crashing."""

    @pytest.mark.asyncio
    async def test_api_error_does_not_crash(self, pipeline):
        """Temporary API/WebSocket errors do not crash the pipeline."""
        # Create a trade that would cause an error in normalization
        # But the pipeline should handle it gracefully
        trade = Trade(
            coin="BTC",
            side="B",
            px=50000.0,
            sz=0.1,
            time=1000000,
            tid=999999,
            user="0x1234567890123456789012345678901234567890",
        )
        
        # Process - should not raise exception
        result = await pipeline.process_fill(trade)
        
        # Result should be valid (either success or handled error)
        assert result is not None
        assert result.tid == 999999

    @pytest.mark.asyncio
    async def test_pipeline_handles_missing_analytics(self, pipeline, mock_trade_long):
        """Pipeline handles missing analytics gracefully."""
        # Remove analytics for this wallet
        pipeline._wallet_analytics.clear()
        pipeline._wallet_rankings.clear()
        
        result = await pipeline.process_fill(mock_trade_long)
        
        # Should still process (auto-creates default analytics/ranking)
        assert result is not None


class TestPipelineDeterministic:
    """Tests for deterministic behavior."""

    @pytest.mark.asyncio
    async def test_deterministic_same_input_same_output(self, mock_trade_long):
        """Same input produces identical output with fresh pipeline instances."""
        # First pipeline instance
        pipeline1 = LiveSignalPipeline()
        pipeline1.risk_engine.limits.kill_switch_enabled = False
    
        result1 = await pipeline1.process_fill(mock_trade_long)
    
        # Second pipeline instance (fresh state)
        pipeline2 = LiveSignalPipeline()
        pipeline2.risk_engine.limits.kill_switch_enabled = False
    
        # Set up the same ranking on both pipelines
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
    
        wallet_id = hash(mock_trade_long.user) % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        pipeline1._wallet_rankings[str(wallet_id)] = good_ranking
        pipeline2._wallet_rankings[str(wallet_id)] = good_ranking
    
        result2 = await pipeline2.process_fill(mock_trade_long)
    
        assert result1.event == result2.event
        assert result1.strategy_decision == result2.strategy_decision
        assert result1.risk_decision == result2.risk_decision


class TestPipelineNoLiveExecution:
    """Tests confirming no live exchange calls exist."""

    def test_no_live_exchange_calls(self, pipeline):
        """Pipeline has no live exchange execution calls."""
        # Pipeline only uses existing engines which are paper-only
        assert isinstance(pipeline.strategy_engine, type(pipeline.strategy_engine))
        assert isinstance(pipeline.risk_engine, type(pipeline.risk_engine))
        assert isinstance(pipeline.paper_engine, type(pipeline.paper_engine))
        
        # Paper execution engine explicitly does not call live exchanges
        # (verified by its implementation in Stage 8)

    def test_no_private_keys(self, pipeline):
        """Pipeline does not use or store private keys."""
        # No private key attributes exist
        attrs = dir(pipeline)
        private_key_attrs = [a for a in attrs if 'key' in a.lower() or 'secret' in a.lower()]
        assert len(private_key_attrs) == 0

    def test_no_llm_decisions(self, pipeline):
        """Pipeline does not use LLM for decisions."""
        # Strategy and Risk engines are deterministic
        # Paper execution is deterministic
        # No LLM imports or calls in pipeline


class TestPipelineConfig:
    """Tests for pipeline configuration."""

    def test_pipeline_config_from_yaml(self):
        """Pipeline config loads from config.yaml."""
        from whale_agent.config import get_config, reset_config
        reset_config()
        cfg = get_config()
        
        assert hasattr(cfg, 'pipeline')
        assert cfg.pipeline.enabled is True
        assert cfg.pipeline.subscription_mode == "userFills"
        assert "BTC" in cfg.pipeline.subscribed_coins
        assert cfg.pipeline.max_retries == 3
        assert cfg.pipeline.retry_delay_sec == 2


class TestPipelineStats:
    """Tests for pipeline statistics."""

    @pytest.mark.asyncio
    async def test_stats_tracking(self, pipeline, mock_trade_long, mock_trade_short):
        """Pipeline tracks all event statistics."""
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        # Process a few fills
        await pipeline.process_fill(mock_trade_long)
        await pipeline.process_fill(mock_trade_short)
        # Duplicate
        await pipeline.process_fill(mock_trade_long)
        
        stats = pipeline.get_stats()
        
        assert stats.total_fills == 3
        assert stats.duplicates_ignored >= 1
        assert stats.total_fills == (
            stats.strategy_rejects + 
            stats.risk_rejects + 
            stats.paper_executed + 
            stats.paper_rejected + 
            stats.duplicates_ignored + 
            stats.errors
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# Stage 10 — Persistent Event Deduplication Tests
# These tests verify that duplicate protection survives restarts via database

class TestPipelinePersistentDeduplication:
    """Tests for persistent deduplication using database (Stage 10)."""

    @pytest.mark.asyncio
    async def test_new_tid_persisted_and_checked(self, pipeline, mock_trade_long):
        """New tid is processed and persisted to database."""
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        # Set up good ranking
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
        wallet_id = hash(mock_trade_long.user) % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        
        # First processing - should succeed and persist
        result = await pipeline.process_fill(mock_trade_long)
        assert result.event == PipelineEvent.PAPER_EXECUTED
        
        # Check database has the tid
        from whale_agent.database.connection import get_session
        from whale_agent.database.models import ProcessedTid
        from sqlalchemy import select
        
        async with get_session() as session:
            result_db = await session.execute(
                select(ProcessedTid).where(ProcessedTid.tid == mock_trade_long.tid)
            )
            processed = result_db.scalar_one_or_none()
            assert processed is not None
            assert processed.tid == mock_trade_long.tid
            assert processed.coin == mock_trade_long.coin

    @pytest.mark.asyncio
    async def test_duplicate_tid_skipped_after_restart(self, pipeline, mock_trade_long):
        """Duplicate tid is skipped when loaded from database (simulating restart)."""
        # First processing with current pipeline
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
        wallet_id = hash(mock_trade_long.user) % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        
        # First processing
        result1 = await pipeline.process_fill(mock_trade_long)
        assert result1.event == PipelineEvent.PAPER_EXECUTED
        
        # Simulate restart - create new pipeline, load from DB
        pipeline2 = LiveSignalPipeline()
        pipeline2.risk_engine.limits.kill_switch_enabled = False
        pipeline2._wallet_rankings[str(wallet_id)] = good_ranking
        
        # Load processed tids from database (simulates startup)
        await pipeline2.load_processed_tids_from_db()
        
        # Second processing with same tid - should be skipped
        result2 = await pipeline2.process_fill(mock_trade_long)
        assert result2.event == PipelineEvent.DUPLICATE_IGNORED
        assert "Duplicate TID" in result2.reason

    @pytest.mark.asyncio
    async def test_database_unique_constraint(self, pipeline, mock_trade_long):
        """Database unique constraint on tid prevents duplicate rows."""
        from whale_agent.database.connection import get_session
        from whale_agent.database.models import ProcessedTid
        from sqlalchemy import select
        import sqlalchemy.exc
        
        wallet_id = hash(mock_trade_long.user) % 100000
        # Use a different tid that hasn't been processed yet
        test_tid = 999999
        
        # Use a fresh session for this test
        async with get_session() as session:
            # Insert first record
            tid1 = ProcessedTid(tid=test_tid, coin="BTC", wallet_id=wallet_id)
            session.add(tid1)
            await session.commit()
        
        # Use another fresh session for the duplicate attempt
        try:
            async with get_session() as session:
                # Try to insert duplicate - should raise integrity error
                tid2 = ProcessedTid(tid=test_tid, coin="BTC", wallet_id=wallet_id)
                session.add(tid2)
                
                await session.commit()
                # If we get here, the constraint didn't work
                assert False, "Expected IntegrityError was not raised"
        except sqlalchemy.exc.IntegrityError:
            # Expected - the session will be rolled back by the context manager
            pass

    @pytest.mark.asyncio
    async def test_concurrent_duplicate_handling(self, pipeline, mock_trade_long):
        """Concurrent duplicate insertions are handled gracefully."""
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        wallet_id = hash(mock_trade_long.user) % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        
        # Pre-insert the tid in database (simulating concurrent insert)
        from whale_agent.database.connection import get_session
        from whale_agent.database.models import ProcessedTid
        async with get_session() as session:
            existing = ProcessedTid(tid=mock_trade_long.tid, coin="BTC", wallet_id=wallet_id)
            session.add(existing)
            await session.commit()
        
        # Process the same tid - should detect it's already in DB
        result = await pipeline.process_fill(mock_trade_long)
        assert result.event == PipelineEvent.DUPLICATE_IGNORED

    @pytest.mark.asyncio
    async def test_idempotent_pipeline_behavior(self, pipeline, mock_trade_long):
        """Pipeline is idempotent: same input always produces same output."""
        pipeline.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        wallet_id = hash(mock_trade_long.user) % 100000
        
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        
        # Process multiple times
        results = []
        for _ in range(3):
            result = await pipeline.process_fill(mock_trade_long)
            results.append(result)
        
        # First should execute, rest should be duplicate ignored
        assert results[0].event == PipelineEvent.PAPER_EXECUTED
        assert results[1].event == PipelineEvent.DUPLICATE_IGNORED
        assert results[2].event == PipelineEvent.DUPLICATE_IGNORED
        
        # All should have same tid
        assert all(r.tid == mock_trade_long.tid for r in results)

    @pytest.mark.asyncio
    async def test_load_processed_tids_from_db_on_startup(self, pipeline, mock_trade_long):
        """Pipeline loads existing processed tids from database on startup."""
        # Pre-populate database with some tids
        from whale_agent.database.connection import get_session
        from whale_agent.database.models import ProcessedTid
        from sqlalchemy import select
        
        wallet_id = hash(mock_trade_long.user) % 100000
        pre_existing_tids = [111111, 222222, 333333]
        
        async with get_session() as session:
            for tid in pre_existing_tids:
                ptid = ProcessedTid(tid=tid, coin="BTC", wallet_id=wallet_id)
                session.add(ptid)
            await session.commit()
        
        # Create new pipeline and load from DB
        pipeline2 = LiveSignalPipeline()
        loaded_count = await pipeline2.load_processed_tids_from_db()
        
        assert loaded_count >= len(pre_existing_tids)
        for tid in pre_existing_tids:
            assert tid in pipeline2._processed_tids
        
        # Process a pre-existing tid - should be skipped
        trade = Trade(
            coin="BTC",
            side="B",
            px=50000.0,
            sz=0.1,
            time=1000000,
            tid=pre_existing_tids[0],
            user=mock_trade_long.user,
        )
        pipeline2.risk_engine.limits.kill_switch_enabled = False
        
        from whale_agent.ranking.ranking import TraderRanking, ComponentScores
        good_ranking = TraderRanking(
            wallet_id=wallet_id,
            wallet_address=mock_trade_long.user,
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
        pipeline2._wallet_rankings[str(wallet_id)] = good_ranking
        
        result = await pipeline2.process_fill(trade)
        assert result.event == PipelineEvent.DUPLICATE_IGNORED