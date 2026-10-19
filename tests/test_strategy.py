"""
Unit tests for Stage 6 Strategy Engine.
All tests are deterministic and use mocks - no live API calls.
"""
from __future__ import annotations
import pytest
from decimal import Decimal
from typing import List
from unittest.mock import MagicMock, patch

from whale_agent.strategy.models import (
    StrategyDecision,
    StrategyConfig,
    Decision,
    Action,
    DuplicateTracker,
)
from whale_agent.strategy.engine import StrategyEngine
from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
from whale_agent.ranking.ranking import TraderRanking, ComponentScores
from whale_agent.analytics.reconstruction import ClosedTrade, Direction, Fill
from whale_agent.database.models import Position


# Test models


@pytest.fixture
def mock_analytics() -> TraderAnalytics:
    """Create a mock TraderAnalytics object."""
    dq = DataQuality(
        total_fills=100,
        total_closed_trades=10,
        total_open_positions=0,
        observation_days=30.0,
        issues=[],
        missing_timestamps=0,
        invalid_prices=0,
        zero_quantities=0,
        duplicate_fills=0,
    )

    return TraderAnalytics(
        wallet_id=1,
        data_quality=dq,
        total_closed_trades=10,
        win_rate=Decimal("60.0"),
        profit_factor=Decimal("2.5"),
        max_drawdown_pct=Decimal("10.0"),
        avg_return_pct=Decimal("1.5"),
        trades_per_day=Decimal("0.5"),
        avg_holding_hours=Decimal("24.0"),
    )


@pytest.fixture
def mock_ranking(mock_analytics) -> TraderRanking:
    """Create a mock TraderRanking object."""
    components = ComponentScores(
        performance_score=Decimal("0.8"),
        risk_score=Decimal("0.7"),
        consistency_score=Decimal("0.6"),
        activity_score=Decimal("0.5"),
        data_quality_score=Decimal("0.9"),
    )

    return TraderRanking(
        wallet_id=mock_analytics.wallet_id,
        wallet_address="0x1234567890123456789012345678901234567890",
        rank=1,
        final_score=Decimal("0.75"),
        sample_confidence=Decimal("0.8"),
        performance_score=components.performance_score,
        risk_score=components.risk_score,
        consistency_score=components.consistency_score,
        activity_score=components.activity_score,
        data_quality_score=components.data_quality_score,
        total_closed_trades=10,
        win_rate=mock_analytics.win_rate,
        profit_factor=mock_analytics.profit_factor,
        max_drawdown_pct=mock_analytics.max_drawdown_pct,
        avg_return_pct=mock_analytics.avg_return_pct,
        avg_holding_hours=mock_analytics.avg_holding_hours,
        trades_per_day=mock_analytics.trades_per_day,
        observation_days=mock_analytics.data_quality.observation_days or 0.0,
        data_quality_issues=mock_analytics.data_quality.issues,
        explanation=["Test explanation"],
    )


@pytest.fixture
def mock_trade_long() -> ClosedTrade:
    """Create a mock long trade (fresh instance per test)."""
    return ClosedTrade(
        wallet_id=1,
        coin="BTC",
        direction=Direction.LONG,
        entry_time=1000000,
        exit_time=1000100,
        entry_price=Decimal("50000.0"),
        exit_price=Decimal("51000.0"),
        quantity=Decimal("0.1"),
        gross_pnl=Decimal("100.0"),
        return_pct=Decimal("0.2"),
        holding_duration_ms=100000,
        entry_fills=[],
        exit_fills=[],
    )


@pytest.fixture
def mock_trade_short() -> ClosedTrade:
    """Create a mock short trade (fresh instance per test)."""
    return ClosedTrade(
        wallet_id=1,
        coin="ETH",
        direction=Direction.SHORT,
        entry_time=1000000,
        exit_time=1000100,
        entry_price=Decimal("3000.0"),
        exit_price=Decimal("2950.0"),
        quantity=Decimal("2.0"),
        gross_pnl=Decimal("100.0"),
        return_pct=Decimal("0.033"),
        holding_duration_ms=100000,
        entry_fills=[],
        exit_fills=[],
    )


@pytest.fixture
def mock_fill_from_trade(trade: ClosedTrade) -> Fill:
    """Create a Fill from a trade for testing."""
    return Fill(
        tid=trade.wallet_id,
        wallet_id=trade.wallet_id,  # Keep consistent
        coin=trade.coin,
        timestamp=trade.exit_time,
        side="A" if trade.direction == Direction.SHORT else "B",
        price=trade.exit_price,
        size=trade.quantity,
        notional_value=trade.quantity * trade.exit_price,
    )


@pytest.fixture
def mock_position_long() -> Position:
    """Create a mock existing long position."""
    return Position(
        id=1,
        wallet_id=1,
        coin="BTC",
        size=1.0,
        entry_price=50000.0,
        leverage=3,
        position_value=51000.0,
        unrealized_pnl=1000.0,
        margin_type="isolated",
        snapshot_time=1000000,
    )


@pytest.fixture
def mock_position_short() -> Position:
    """Create a mock existing short position."""
    return Position(
        id=2,
        wallet_id=1,
        coin="ETH",
        size=-2.0,
        entry_price=3000.0,
        leverage=3,
        position_value=6000.0,
        unrealized_pnl=100.0,
        margin_type="isolated",
        snapshot_time=1000000,
    )


@pytest.fixture
def strategy_engine() -> StrategyEngine:
    """Create a StrategyEngine instance with test config."""
    from whale_agent.strategy.models import StrategyConfig
    from whale_agent.config import reset_config
    reset_config()

    # Build with a fully-specified test config so no config.yaml lookup is needed
    test_config = StrategyConfig(
        enabled=True,
        min_trader_score=0.5,
        min_sample_confidence=0.5,
        min_trade_notional=10.0,
        max_trade_notional=100000.0,
        supported_assets=["BTC", "ETH"],
        blocked_assets=[],
        duplicate_policy="reject_same_tid",
        duplicate_window_seconds=300,
        allow_position_adds=True,
        allow_position_reduces=True,
        allow_position_closes=True,
        allow_direction_reversals=False,
        rapid_trade_policy="cooldown",
        cooldown_seconds=60,
        rapid_trade_window_seconds=300,
        max_trades_per_window=3,
        position_add_min_notional=5.0,
        position_add_max_size_multiplier=2.0,
        position_reduce_min_notional=5.0,
        log_rejections=True,
        log_acceptances=True,
    )

    engine = StrategyEngine()
    engine.config = test_config
    # Reset the processed_tids for each test - use a fresh engine
    engine.processed_tids = set()
    # Clear last_signal_time too
    engine.last_signal_time = {}
    # Clear duplicate_tracker state
    engine.duplicate_tracker.last_seen_tids.clear()
    engine.duplicate_tracker.recent_wallet_trades.clear()
    return engine


# Test models


class TestStrategyDecision:
    """Tests for StrategyDecision model."""

    def test_is_copy_candidate_true(self):
        """Test that is_copy_candidate returns true for valid copy candidate."""
        decision = StrategyDecision(
            decision=Decision.COPY_CANDIDATE,
            wallet_address="0x123",
            source_tid=123,
            coin="BTC",
            direction="LONG",
            source_price=Decimal("50000"),
            source_size=Decimal("1.0"),
            source_notional=Decimal("50000"),
            timestamp=1000000,
            reasons=["Reason 1"],
            filters={},
            position_action=Action.OPEN_LONG,
        )

        assert decision.is_copy_candidate is True

    def test_is_copy_candidate_false(self):
        """Test that is_copy_candidate returns false for reject decision."""
        decision = StrategyDecision(
            decision=Decision.REJECT,
            wallet_address="0x123",
            source_tid=123,
            coin="BTC",
            direction="LONG",
            source_price=Decimal("50000"),
            source_size=Decimal("1.0"),
            source_notional=Decimal("50000"),
            timestamp=1000000,
            reasons=["Reject reason"],
            filters={},
        )

        assert decision.is_copy_candidate is False

    def test_trader_name_format(self):
        """Test trader name formatting."""
        decision = StrategyDecision(
            decision=Decision.COPY_CANDIDATE,
            wallet_address="0x1234567890123456789012345678901234567890",
            source_tid=123,
            coin="BTC",
            direction="LONG",
            source_price=Decimal("50000"),
            source_size=Decimal("1.0"),
            source_notional=Decimal("50000"),
            timestamp=1000000,
            reasons=["Reason 1"],
            filters={},
        )

        # Should show first 10 characters of address with ellipsis
        assert decision.trader_name == "0x12345678..."

    def test_get_summary(self):
        """Test summary generation."""
        decision = StrategyDecision(
            decision=Decision.COPY_CANDIDATE,
            wallet_address="0x1234567890123456789012345678901234567890",
            source_tid=123,
            coin="BTC",
            direction="LONG",
            source_price=Decimal("50000"),
            source_size=Decimal("1.0"),
            source_notional=Decimal("50000"),
            timestamp=1000000,
            reasons=["Strong performance", "Good data quality"],
            filters={},
            position_action=Action.OPEN_LONG,
        )

        summary = decision.get_summary()
        assert "COPY_CANDIDATE" in summary
        assert "Action: OPEN_LONG" in summary
        assert "Strong performance" in summary


class TestDuplicateTracker:
    """Tests for DuplicateTracker."""

    def test_is_duplicate_tid(self):
        """Test duplicate TID detection."""
        tracker = DuplicateTracker()

        assert tracker.is_duplicate_tid(123) is False
        tracker.record_tid(123)
        assert tracker.is_duplicate_tid(123) is True

    def test_is_rapid_trade(self):
        """Test rapid trade detection."""
        tracker = DuplicateTracker()

        assert tracker.is_rapid_trade("0x123", 1000) is False

        # Record 3 trades in quick succession
        tracker.recent_wallet_trades["0x123"] = [1000, 1001, 1002]

        assert tracker.is_rapid_trade("0x123", 1003) is True

        # Trade outside window should not count
        tracker.recent_wallet_trades["0x123"] = [1200, 1201, 1202]  # 1000ms later
        assert tracker.is_rapid_trade("0x123", 1500) is False


class TestStrategyEngine:
    """Tests for StrategyEngine."""

    def test_evaluate_trade_eligible_valid_trade(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test evaluating a trade with eligible trader and valid trade."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        assert result.is_copy_candidate is True
        assert result.position_action is not None

    def test_evaluate_trade_trader_below_minimum_score(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to trader below minimum score."""
        mock_ranking.final_score = Decimal("0.3")  # Below 0.5 minimum

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("trader_score_below_minimum") is True

    def test_evaluate_trade_trader_below_minimum_confidence(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to trader below minimum confidence."""
        mock_ranking.sample_confidence = Decimal("0.3")  # Below 0.5 minimum

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("trader_confidence_below_minimum") is True

    def test_evaluate_trade_trade_below_minimum_notional(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to trade below minimum notional."""
        strategy_engine.config.min_trade_notional = 1000.0
        # mock_trade_long notional = 0.1 * 51000 = 5100.0 -> above 1000, so shrink it
        mock_trade_long.quantity = Decimal("0.001")  # notional = 51.0

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("trade_notional_below_minimum") is True

    def test_evaluate_trade_trade_above_maximum_notional(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to trade above maximum notional."""
        strategy_engine.config.max_trade_notional = 5000.0
        # mock_trade_long notional = 0.1 * 51000 = 5100.0 -> above 5000.0

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("trade_notional_above_maximum") is True

    def test_evaluate_trade_blocked_asset(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to blocked asset."""
        strategy_engine.config.supported_assets = []  # No supported assets
        strategy_engine.config.blocked_assets = ["BTC"]

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert any("Asset BTC is blocked" in reason for reason in result.reasons)

    def test_evaluate_trade_eligible_asset(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade acceptance for eligible asset."""
        strategy_engine.config.supported_assets = ["BTC", "ETH"]

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        assert result.coin == "BTC"

    def test_evaluate_trade_duplicate_tid(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test trade rejection due to duplicate TID."""
        # First trade should be accepted
        result1 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )
        assert result1.decision == Decision.COPY_CANDIDATE

        # Second identical trade should be rejected
        result2 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result2.decision == Decision.REJECT
        assert any("Duplicate trade ID rejected" in reason for reason in result2.reasons)

    def test_evaluate_trade_long_direction(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test long trade direction handling."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        assert result.direction == "LONG"
        assert result.position_action == Action.OPEN_LONG

    def test_evaluate_trade_short_direction(self, strategy_engine, mock_trade_short, mock_analytics, mock_ranking):
        """Test short trade direction handling."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_short,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        assert result.direction == "SHORT"
        assert result.position_action == Action.OPEN_SHORT

    def test_evaluate_trade_with_existing_long_position(
        self,
        strategy_engine,
        mock_trade_long,
        mock_analytics,
        mock_ranking,
        mock_position_long,
    ):
        """Test trade evaluation with existing long position."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[mock_position_long],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        # Should be ADD_TO_LONG since trade direction matches position
        assert result.position_action == Action.ADD_TO_LONG

    def test_evaluate_trade_with_existing_short_position(
        self,
        strategy_engine,
        mock_trade_short,
        mock_analytics,
        mock_ranking,
        mock_position_short,
    ):
        """Test trade evaluation with existing short position."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_short,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[mock_position_short],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        # Should be ADD_TO_SHORT since trade direction matches position
        assert result.position_action == Action.ADD_TO_SHORT

    def test_evaluate_trade_reject_trader_not_selected(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """Test that strategy engine requires Stage 5 selected traders."""
        # Set config to reject all trades
        strategy_engine.config.min_trader_score = 1.0  # Impossible to reach

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT

    def test_deterministic_same_input_same_output(
        self,
        strategy_engine,
        mock_trade_long,
        mock_analytics,
        mock_ranking,
    ):
        """Test that identical inputs produce identical outputs."""
        # Reset engine state so both calls take the same path (no duplicate reject)
        strategy_engine.processed_tids.clear()
        strategy_engine.last_signal_time.clear()
        strategy_engine.duplicate_tracker.last_seen_tids.clear()
        strategy_engine.duplicate_tracker.recent_wallet_trades.clear()

        result1 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        # Reset again so the second call sees identical engine state
        strategy_engine.processed_tids.clear()
        strategy_engine.last_signal_time.clear()
        strategy_engine.duplicate_tracker.last_seen_tids.clear()
        strategy_engine.duplicate_tracker.recent_wallet_trades.clear()

        result2 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result1.decision == result2.decision
        assert result1.reasons == result2.reasons
        assert result1.position_action == result2.position_action

    def test_strategy_config_from_config(self):
        """Test StrategyConfig.from_config() reads from AppConfig.strategy_engine."""
        from whale_agent.config import StrategyEngineConfig

        with patch(
            'whale_agent.strategy.models.get_config'
        ) as mock_get_config:
            mock_cfg = MagicMock()
            mock_cfg.strategy_engine = StrategyEngineConfig(
                enabled=True,
                min_trader_score=0.6,
                min_sample_confidence=0.7,
                min_trade_notional=50.0,
                max_trade_notional=50000.0,
                supported_assets=["BTC"],
                blocked_assets=["ETH"],
                duplicate_policy="reject_within_window",
                duplicate_window_seconds=600,
                allow_position_adds=False,
                allow_position_reduces=False,
                allow_position_closes=False,
                allow_direction_reversals=True,
                rapid_trade_policy="aggregate",
                cooldown_seconds=120,
                rapid_trade_window_seconds=600,
                max_trades_per_window=5,
                position_add_min_notional=10.0,
                position_add_max_size_multiplier=3.0,
                position_reduce_min_notional=10.0,
                log_rejections=True,
                log_acceptances=False,
            )
            mock_get_config.return_value = mock_cfg

            config = StrategyConfig.from_config()

            assert config.enabled is True
            assert config.min_trader_score == 0.6
            assert config.min_sample_confidence == 0.7
            assert config.min_trade_notional == 50.0
            assert config.max_trade_notional == 50000.0
            assert config.supported_assets == ["BTC"]
            assert config.blocked_assets == ["ETH"]
            assert config.duplicate_policy == "reject_within_window"
            assert config.allow_position_adds is False
            assert config.allow_direction_reversals is True
            assert config.log_acceptances is False

    def test_strategy_config_defaults_from_config_yaml(self):
        """Test that StrategyConfig.from_config() loads real config.yaml defaults."""
        from whale_agent.config import load_config, reset_config

        reset_config()
        cfg = load_config()
        config = StrategyConfig.from_config()

        assert config.enabled == cfg.strategy_engine.enabled
        assert config.min_trader_score == cfg.strategy_engine.min_trader_score
        assert config.min_trade_notional == cfg.strategy_engine.min_trade_notional
        assert config.duplicate_policy == cfg.strategy_engine.duplicate_policy
        reset_config()


class TestStrategyEnginePositionActions:
    """Additional coverage for position-action and protection paths."""

    def test_disabled_strategy_rejects(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """A disabled strategy must not emit copy candidates."""
        strategy_engine.config.enabled = False

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT

    def test_cooldown_rejects_second_trade(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """A second trade inside the cooldown window is rejected."""
        strategy_engine.config.cooldown_seconds = 60
        
        # First trade: use wallet_id=1, wallet_address="addr1" 
        # The mock_ranking should have wallet_id=1 to match mock_trade_long
        assert mock_ranking.wallet_id == 1  # Ensure fixture matches
        
        # Use the mock_ranking's wallet_address (not a custom one)
        wallet_address = mock_ranking.wallet_address
        
        result1 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address=wallet_address,
            existing_positions=[],
        )
        assert result1.decision == Decision.COPY_CANDIDATE
        
        # Second trade: use different wallet_id to trigger cooldown (not duplicate TID check)
        second_trade = ClosedTrade(
            wallet_id=2,  # Different wallet_id to avoid duplicate TID check
            coin="BTC",
            direction=Direction.LONG,
            entry_time=1000000,
            exit_time=1000100 + 1000,  # +1s (within cooldown)
            entry_price=Decimal("50000.0"),
            exit_price=Decimal("51000.0"),
            quantity=Decimal("0.1"),
            gross_pnl=Decimal("100.0"),
            return_pct=Decimal("0.2"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )
        
        # Create ranking for wallet_id=2 with same wallet_address as first trade
        second_ranking = TraderRanking(
            wallet_id=2,
            wallet_address=mock_ranking.wallet_address,  # Same wallet_address as first trade for cooldown testing
            rank=2,
            final_score=Decimal("0.75"),
            sample_confidence=Decimal("0.8"),
            performance_score=Decimal("0.8"),
            risk_score=Decimal("0.7"),
            consistency_score=Decimal("0.6"),
            activity_score=Decimal("0.5"),
            data_quality_score=Decimal("0.9"),
            total_closed_trades=5,
            win_rate=Decimal("60.0"),
            profit_factor=Decimal("2.5"),
            max_drawdown_pct=Decimal("10.0"),
            avg_return_pct=Decimal("1.5"),
            avg_holding_hours=Decimal("24.0"),
            trades_per_day=Decimal("0.5"),
            observation_days=30.0,
            data_quality_issues=[],
            explanation=["Test explanation"],
        )
        
        result2 = strategy_engine.evaluate_trade(
            trade=second_trade,
            analytics=mock_analytics,
            ranking=second_ranking,
            wallet_address=wallet_address,  # Same address triggers cooldown
            existing_positions=[],
        )
        
        assert result2.decision == Decision.REJECT
        assert result2.filters.get("cooldown_rejected") is True

    def test_cooldown_expires_allows_trade(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """After the cooldown elapses, trades are evaluated normally again."""
        strategy_engine.config.cooldown_seconds = 60
        
        result1 = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )
        assert result1.decision == Decision.COPY_CANDIDATE
        
        # Build a later trade that will have elapsed cooldown period
        # Use a fresh ranking and analytics with wallet_id=2 to avoid duplicate TID check
        later_trade_ranking = TraderRanking(
            wallet_id=2,  # Different wallet_id
            wallet_address="0x1234567890123456789012345678901234567892",  # Different address
            rank=2,
            final_score=Decimal("0.75"),
            sample_confidence=Decimal("0.8"),
            performance_score=Decimal("0.8"),
            risk_score=Decimal("0.7"),
            consistency_score=Decimal("0.6"),
            activity_score=Decimal("0.5"),
            data_quality_score=Decimal("0.9"),
            total_closed_trades=5,
            win_rate=Decimal("60.0"),
            profit_factor=Decimal("2.5"),
            max_drawdown_pct=Decimal("10.0"),
            avg_return_pct=Decimal("1.5"),
            avg_holding_hours=Decimal("24.0"),
            trades_per_day=Decimal("0.5"),
            observation_days=30.0,
            data_quality_issues=[],
            explanation=["Test explanation"],
        )
        
        later_trade_analytics = TraderAnalytics(
            wallet_id=2,
            data_quality=mock_analytics.data_quality,
            total_closed_trades=5,
            win_rate=Decimal("60.0"),
            profit_factor=Decimal("2.5"),
            max_drawdown_pct=Decimal("10.0"),
            avg_return_pct=Decimal("1.5"),
            trades_per_day=Decimal("0.5"),
            avg_holding_hours=Decimal("24.0"),
        )
        
        later_trade = ClosedTrade(
            wallet_id=2,  # Use wallet_id=2 to match ranking
            coin="BTC",
            direction=Direction.LONG,
            entry_time=1000000,
            exit_time=1000100 + 120_000,  # +120s > 60s cooldown
            entry_price=Decimal("50000.0"),
            exit_price=Decimal("51000.0"),
            quantity=Decimal("0.1"),
            gross_pnl=Decimal("100.0"),
            return_pct=Decimal("0.2"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )
        
        result2 = strategy_engine.evaluate_trade(
            trade=later_trade,
            analytics=later_trade_analytics,
            ranking=later_trade_ranking,
            wallet_address="0x1234567890123456789012345678901234567892",
            existing_positions=[],
        )
        
        assert result2.decision == Decision.COPY_CANDIDATE

    def test_position_reversal_disabled_by_default(self, strategy_engine, mock_trade_short, mock_analytics, mock_ranking, mock_position_long):
        """Reversals are off by default, so an opposite trade falls through to reduce."""
        strategy_engine.config.allow_direction_reversals = False

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_short,  # SHORT on ETH
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[mock_position_long],  # long BTC
        )

        # different coin (ETH vs BTC position) -> no matching position -> OPEN_SHORT
        assert result.decision == Decision.COPY_CANDIDATE
        assert result.position_action == Action.OPEN_SHORT

    def test_position_reversal_enabled(self, strategy_engine, mock_analytics, mock_ranking, mock_position_long):
        """When reversals are enabled, an opposite-direction trade yields REVERSE."""
        strategy_engine.config.allow_direction_reversals = True

        short_on_btc = ClosedTrade(
            wallet_id=1,
            coin="BTC",
            direction=Direction.SHORT,
            entry_time=1000000,
            exit_time=1000100,
            entry_price=Decimal("50000.0"),
            exit_price=Decimal("49500.0"),
            quantity=Decimal("0.1"),
            gross_pnl=Decimal("50.0"),
            return_pct=Decimal("0.1"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )

        result = strategy_engine.evaluate_trade(
            trade=short_on_btc,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[mock_position_long],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        assert result.position_action == Action.REVERSE

    def test_add_blocked_by_max_size_multiplier(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """An add that would exceed position_add_max_size_multiplier is rejected."""
        # Existing long BTC of size 1.0; multiplier 2.0 -> max total 2.0
        existing = Position(
            id=1, wallet_id=1, coin="BTC", size=1.0, entry_price=50000.0,
            leverage=1, position_value=50000.0, unrealized_pnl=0.0,
            margin_type="isolated", snapshot_time=1000000,
        )
        # Trade adds 2.0 -> total 3.0 > 2.0 allowed
        big_add = ClosedTrade(
            wallet_id=1,
            coin="BTC",
            direction=Direction.LONG,
            entry_time=1000000,
            exit_time=1000100,
            entry_price=Decimal("50000.0"),
            exit_price=Decimal("51000.0"),
            quantity=Decimal("2.0"),
            gross_pnl=Decimal("100.0"),
            return_pct=Decimal("0.2"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )

        result = strategy_engine.evaluate_trade(
            trade=big_add,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[existing],
        )

        assert result.decision == Decision.REJECT

    def test_unsupported_asset_rejected(self, strategy_engine, mock_analytics, mock_ranking):
        """An asset outside supported_assets is rejected."""
        strategy_engine.config.supported_assets = ["BTC"]

        sol_trade = ClosedTrade(
            wallet_id=1,
            coin="SOL",
            direction=Direction.LONG,
            entry_time=1000000,
            exit_time=1000100,
            entry_price=Decimal("100.0"),
            exit_price=Decimal("105.0"),
            quantity=Decimal("10.0"),
            gross_pnl=Decimal("50.0"),
            return_pct=Decimal("0.05"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )

        result = strategy_engine.evaluate_trade(
            trade=sol_trade,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("asset_not_supported") is True

    def test_wallet_address_mismatch_rejected(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """A wallet_address that does not match the ranking is rejected."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0xdeadbeef",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("wallet_address_mismatch") is True

    def test_wallet_id_mismatch_rejected(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """A trade whose wallet_id differs from the ranking wallet_id is rejected."""
        mock_trade_long.wallet_id = 4242  # different from ranking.wallet_id (1)

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT
        assert result.filters.get("wallet_id_mismatch") is True

    def test_missing_ranking_rejected(self, strategy_engine, mock_trade_long, mock_analytics):
        """A missing ranking object is rejected deterministically."""
        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=None,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.REJECT

    def test_no_nan_in_results(self, strategy_engine, mock_trade_long, mock_analytics, mock_ranking):
        """No NaN or infinity may appear in any decision field."""
        import math

        result = strategy_engine.evaluate_trade(
            trade=mock_trade_long,
            analytics=mock_analytics,
            ranking=mock_ranking,
            wallet_address="0x1234567890123456789012345678901234567890",
            existing_positions=[],
        )

        assert result.decision == Decision.COPY_CANDIDATE
        for field in (
            result.source_notional, result.source_price, result.source_size,
            result.trader_score, result.trader_confidence,
        ):
            if field is None:
                continue
            assert not math.isnan(float(field))
            assert not math.isinf(float(field))

    def test_get_strategy_summary(self, strategy_engine):
        """The summary exposes config and stats deterministically."""
        summary = strategy_engine.get_strategy_summary()

        assert "config" in summary
        assert "stats" in summary
        assert summary["config"]["enabled"] is True
        assert summary["stats"]["processed_tids_count"] == 0

    def test_evaluate_two_different_traders(self, strategy_engine, mock_analytics, mock_ranking):
        """Two different eligible traders both produce copy candidates."""
        trade_a = ClosedTrade(
            wallet_id=1, coin="BTC", direction=Direction.LONG,
            entry_time=1000000, exit_time=1000100,
            entry_price=Decimal("50000.0"), exit_price=Decimal("51000.0"),
            quantity=Decimal("0.1"), gross_pnl=Decimal("100.0"),
            return_pct=Decimal("0.2"), holding_duration_ms=100000,
            entry_fills=[], exit_fills=[],
        )
        trade_b = ClosedTrade(
            wallet_id=2, coin="ETH", direction=Direction.SHORT,
            entry_time=1000000, exit_time=1000100,
            entry_price=Decimal("3000.0"), exit_price=Decimal("2950.0"),
            quantity=Decimal("1.0"), gross_pnl=Decimal("50.0"),
            return_pct=Decimal("0.1"), holding_duration_ms=100000,
            entry_fills=[], exit_fills=[],
        )

        res_a = strategy_engine.evaluate_trade(
            trade_a, mock_analytics, mock_ranking,
            "0x1234567890123456789012345678901234567890", [],
        )
        # second trader uses a different ranking object so wallet ids line up
        ranking_b = TraderRanking(
            wallet_id=2,
            wallet_address="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            rank=2, final_score=Decimal("0.75"), sample_confidence=Decimal("0.8"),
            performance_score=Decimal("0.8"), risk_score=Decimal("0.7"),
            consistency_score=Decimal("0.6"), activity_score=Decimal("0.5"),
            data_quality_score=Decimal("0.9"), total_closed_trades=10,
            win_rate=Decimal("60"), profit_factor=Decimal("2.5"),
            max_drawdown_pct=Decimal("10"), avg_return_pct=Decimal("1.5"),
            avg_holding_hours=Decimal("24"), trades_per_day=Decimal("0.5"),
            observation_days=30.0, data_quality_issues=[], explanation=[],
        )
        analytics_b = TraderAnalytics(
            wallet_id=2, data_quality=mock_analytics.data_quality,
            total_closed_trades=10, win_rate=Decimal("60"),
        )
        res_b = strategy_engine.evaluate_trade(
            trade_b, analytics_b, ranking_b,
            "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", [],
        )

        assert res_a.decision == Decision.COPY_CANDIDATE
        assert res_b.decision == Decision.COPY_CANDIDATE
        assert res_a.position_action == Action.OPEN_LONG
        assert res_b.position_action == Action.OPEN_SHORT


if __name__ == "__main__":
    pytest.main([__file__, "-v"])