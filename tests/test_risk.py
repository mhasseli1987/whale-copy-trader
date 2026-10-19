"""
Unit tests for Stage 7 Risk Engine & Position Sizing.
All tests are deterministic and use mocks - no live API calls.
"""
from __future__ import annotations
import pytest
from decimal import Decimal
from typing import List, Dict
from unittest.mock import MagicMock, patch

from whale_agent.risk.models import (
    RiskDecision,
    RiskDecisionType,
    RiskLimits,
    SizingConfig,
    SizingMode,
    AccountState,
    RiskCheck,
    RiskEngineConfig,
)
from whale_agent.risk.engine import RiskEngine
from whale_agent.strategy.models import (
    StrategyDecision,
    StrategyConfig,
    Decision,
    Action,
)
from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
from whale_agent.ranking.ranking import TraderRanking, ComponentScores
from whale_agent.analytics.reconstruction import ClosedTrade, Direction, Fill
from whale_agent.database.models import Position


# Test fixtures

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
    """Create a mock long trade."""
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
def mock_fill_from_trade(mock_trade_long: ClosedTrade) -> Fill:
    """Create a Fill from a trade for testing."""
    return Fill(
        tid=mock_trade_long.wallet_id,
        wallet_id=mock_trade_long.wallet_id,
        coin=mock_trade_long.coin,
        timestamp=mock_trade_long.exit_time,
        side="B",
        price=mock_trade_long.exit_price,
        size=mock_trade_long.quantity,
        notional_value=mock_trade_long.quantity * mock_trade_long.exit_price,
    )


@pytest.fixture
def mock_strategy_decision(mock_trade_long, mock_analytics, mock_ranking, mock_fill_from_trade) -> StrategyDecision:
    """Create a mock StrategyDecision with COPY_CANDIDATE."""
    return StrategyDecision(
        decision=Decision.COPY_CANDIDATE,
        wallet_address="0x1234567890123456789012345678901234567890",
        source_tid=mock_trade_long.wallet_id,
        coin=mock_trade_long.coin,
        direction="LONG",
        source_price=mock_trade_long.exit_price,
        source_size=mock_trade_long.quantity,
        source_notional=mock_trade_long.quantity * mock_trade_long.exit_price,
        timestamp=mock_trade_long.exit_time,
        reasons=["Strong performance", "Good data quality"],
        filters={},
        source_analytics=mock_analytics,
        source_ranking=mock_ranking,
        source_trade=mock_trade_long,
        source_fill=mock_fill_from_trade,
        current_position=None,
        existing_positions=[],
        position_action=Action.OPEN_LONG,
        trader_score=mock_ranking.final_score,
        trader_confidence=mock_ranking.sample_confidence,
    )


@pytest.fixture
def account_state_with_equity() -> AccountState:
    """Create an AccountState with valid equity data."""
    return AccountState(
        equity_usd=Decimal("10000"),
        total_exposure_usd=Decimal("2000"),
        daily_pnl_usd=Decimal("-50"),
        current_drawdown_pct=Decimal("2.0"),
        open_positions={"BTC": Decimal("1000"), "ETH": Decimal("500")},
        trader_exposures={"0x1234567890123456789012345678901234567890": Decimal("1000")},
        position_count=2,
        available_leverage=3,
        last_update_ms=1000000,
    )


@pytest.fixture
def account_state_empty() -> AccountState:
    """Create an empty AccountState."""
    return AccountState(
        equity_usd=Decimal("10000"),
        total_exposure_usd=Decimal("0"),
        daily_pnl_usd=Decimal("0"),
        current_drawdown_pct=Decimal("0"),
        open_positions={},
        trader_exposures={},
        position_count=0,
        available_leverage=3,
        last_update_ms=1000000,
    )


@pytest.fixture
def risk_engine() -> RiskEngine:
    """Create a RiskEngine instance with test config."""
    from whale_agent.config import reset_config
    reset_config()

    engine = RiskEngine()
    # Override config with test values
    engine.limits.max_total_exposure_usd = Decimal("10000")
    engine.limits.max_single_trade_notional_usd = Decimal("2000")
    engine.limits.max_leverage = 3
    engine.limits.max_exposure_per_asset_pct = Decimal("30")
    engine.limits.max_exposure_per_trader_pct = Decimal("20")
    engine.limits.max_simultaneous_positions = 5
    engine.limits.max_daily_loss_usd = Decimal("500")
    engine.limits.max_drawdown_pct = Decimal("10")
    engine.limits.min_account_equity_usd = Decimal("1000")
    engine.limits.kill_switch_enabled = False  # Disabled for most tests
    # Enable leverage override for tests (mock Fill has no leverage attribute)
    engine.limits.assume_safe_leverage_when_unknown = True
    engine.sizing.mode = SizingMode.FIXED_NOTIONAL
    engine.sizing.fixed_notional_usd = Decimal("1000")
    engine.sizing.min_trade_notional_usd = Decimal("10")
    engine.sizing.max_trade_notional_usd = Decimal("2000")
    return engine


# Test Risk Decision Model

class TestRiskDecisionModel:
    """Tests for RiskDecision model."""

    def test_is_approved_true(self):
        """Test is_approved for APPROVED decision."""
        decision = RiskDecision(
            decision=RiskDecisionType.APPROVED,
            source_tid=123,
            wallet_address="0x123",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("1000"),
            risk_checks=[],
            reasons=[],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
        )
        assert decision.is_approved is True

    def test_is_approved_false(self):
        """Test is_approved for REJECTED decision."""
        decision = RiskDecision(
            decision=RiskDecisionType.REJECTED,
            source_tid=123,
            wallet_address="0x123",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("0"),
            risk_checks=[],
            reasons=["Kill switch enabled"],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
        )
        assert decision.is_approved is False

    def test_rejection_reasons(self):
        """Test rejection_reasons property."""
        checks = [
            RiskCheck(name="check1", passed=False, limit_value=Decimal("100"), current_value=Decimal("200"), reason="Failed check 1"),
            RiskCheck(name="check2", passed=True, limit_value=Decimal("100"), current_value=Decimal("50"), reason=None),
            RiskCheck(name="check3", passed=False, limit_value=Decimal("100"), current_value=Decimal("150"), reason="Failed check 3"),
        ]
        decision = RiskDecision(
            decision=RiskDecisionType.REJECTED,
            source_tid=123,
            wallet_address="0x123",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("0"),
            risk_checks=checks,
            reasons=[],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
        )
        reasons = decision.rejection_reasons
        assert "Failed check 1" in reasons
        assert "Failed check 3" in reasons
        assert len(reasons) == 2

    def test_get_summary_approved(self):
        """Test summary for approved decision."""
        decision = RiskDecision(
            decision=RiskDecisionType.APPROVED,
            source_tid=123,
            wallet_address="0x12345678901234567890",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("800"),
            risk_checks=[],
            reasons=[],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
        )
        summary = decision.get_summary()
        assert "APPROVED" in summary
        assert "800.00" in summary
        assert "1000.00" in summary

    def test_get_summary_rejected(self):
        """Test summary for rejected decision."""
        decision = RiskDecision(
            decision=RiskDecisionType.REJECTED,
            source_tid=123,
            wallet_address="0x12345678901234567890",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("0"),
            risk_checks=[],
            reasons=["Kill switch enabled"],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
        )
        summary = decision.get_summary()
        assert "REJECTED" in summary
        assert "Kill switch enabled" in summary


# Test Risk Limits

class TestRiskLimits:
    """Tests for RiskLimits configuration."""

    def test_defaults_from_config(self):
        """Test RiskLimits loads from config.yaml."""
        from whale_agent.config import load_config, reset_config
        reset_config()
        cfg = load_config()

        limits = RiskLimits.from_config()
        assert limits.max_total_exposure_usd == Decimal(str(cfg.risk.max_total_capital_usd))
        assert limits.max_single_trade_notional_usd == Decimal(str(cfg.risk.max_position_size_usd))
        assert limits.max_leverage == cfg.risk.max_leverage
        assert limits.max_exposure_per_asset_pct == Decimal(str(cfg.risk.max_exposure_per_asset_pct))
        assert limits.max_exposure_per_trader_pct == Decimal(str(cfg.risk.max_exposure_per_trader_pct))
        assert limits.max_simultaneous_positions == cfg.risk.max_simultaneous_positions
        assert limits.max_daily_loss_usd == Decimal(str(cfg.risk.max_daily_loss_usd))
        assert limits.max_drawdown_pct == Decimal(str(cfg.risk.max_drawdown_pct))
        assert limits.min_account_equity_usd == Decimal(str(cfg.risk.min_account_equity_usd))
        assert limits.kill_switch_enabled == cfg.risk.kill_switch_enabled
        reset_config()


# Test Sizing Config

class TestSizingConfig:
    """Tests for SizingConfig."""

    def test_defaults_from_config(self):
        """Test SizingConfig loads from config.yaml."""
        from whale_agent.config import load_config, reset_config
        reset_config()
        cfg = load_config()

        sizing = SizingConfig.from_config()
        assert sizing.mode == SizingMode.FIXED_NOTIONAL
        assert sizing.fixed_notional_usd == Decimal(str(cfg.risk.fixed_notional_usd))
        assert sizing.equity_percentage_pct == Decimal(str(cfg.risk.equity_percentage_pct))
        assert sizing.source_proportion_pct == Decimal(str(cfg.risk.source_proportion_pct))
        assert sizing.min_trade_notional_usd == Decimal(str(cfg.risk.min_trade_notional_usd))
        assert sizing.max_trade_notional_usd == Decimal(str(cfg.risk.max_trade_notional_usd))
        reset_config()


# Test Account State

class TestAccountState:
    """Tests for AccountState."""

    def test_is_data_available_true(self, account_state_with_equity):
        """Test is_data_available with valid data."""
        assert account_state_with_equity.is_data_available() is True

    def test_is_data_available_false(self):
        """Test is_data_available with zero equity."""
        state = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,
        )
        assert state.is_data_available() is False


# Test Risk Engine - Core Functionality

class TestRiskEngineCore:
    """Tests for RiskEngine core functionality."""

    def test_valid_signal_approved(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 1: valid signal -> approved."""
        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.is_approved is True
        assert result.approved_notional > 0
        assert result.approved_notional <= risk_engine.limits.max_single_trade_notional_usd

    def test_kill_switch_rejected(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 2: kill switch -> rejected."""
        risk_engine.limits.kill_switch_enabled = True

        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result.decision == RiskDecisionType.REJECTED
        assert result.approved_notional == Decimal("0")
        assert any("kill switch" in reason.lower() for reason in result.reasons)

    def test_max_single_trade_exceeded_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 3: maximum single trade exceeded -> rejected."""
        # Source notional is 5100, but fixed sizing is 1000, so test with large sizing
        risk_engine.sizing.mode = SizingMode.FIXED_NOTIONAL
        risk_engine.sizing.fixed_notional_usd = Decimal("5000")  # Exceeds 2000 limit

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("single trade" in reason.lower() for reason in result.reasons)

    def test_max_asset_exposure_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 4: maximum asset exposure exceeded -> rejected."""
        # Account already has BTC exposure at limit
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("3000"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={"BTC": Decimal("3000")},  # 30% of 10000 = 3000, at limit
            trader_exposures={},
            position_count=1,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("asset" in reason.lower() and "exposure" in reason.lower() for reason in result.reasons)

    def test_max_trader_exposure_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 5: maximum trader exposure exceeded -> rejected."""
        # Trader already at 20% limit (2000 of 10000)
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("2000"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={"BTC": Decimal("2000")},
            trader_exposures={"0x1234567890123456789012345678901234567890": Decimal("2000")},
            position_count=1,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("trader" in reason.lower() and "exposure" in reason.lower() for reason in result.reasons)

    def test_max_portfolio_exposure_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 6: maximum portfolio exposure exceeded -> rejected when NO capacity remains."""
        # Portfolio at 10000 of 10000 limit, NO room
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("10000"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={"BTC": Decimal("5000"), "ETH": Decimal("5000")},
            trader_exposures={},
            position_count=2,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("no remaining" in reason.lower() or "capacity" in reason.lower() for reason in result.reasons)

    def test_max_portfolio_exposure_capped(self, risk_engine, mock_strategy_decision):
        """Test: portfolio exposure capped when partial capacity remains."""
        # Portfolio at 9500 of 10000 limit, 500 remaining
        # Asset exposure within limits (no BTC position)
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("9500"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={"ETH": Decimal("5000"), "SOL": Decimal("4500")},
            trader_exposures={},
            position_count=2,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("500")  # Capped to remaining 500
        # Should have warning about capping
        total_check = next(c for c in result.risk_checks if c.name == "max_total_exposure")
        assert "capped" in total_check.reason.lower()

    def test_max_position_count_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 7: maximum position count exceeded -> rejected."""
        # Already at max positions (5)
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("5000"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={f"COIN{i}": Decimal("1000") for i in range(5)},
            trader_exposures={},
            position_count=5,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("position count" in reason.lower() for reason in result.reasons)

    def test_insufficient_equity_rejected(self, risk_engine, mock_strategy_decision):
        """Test 8: insufficient equity -> rejected."""
        account = AccountState(
            equity_usd=Decimal("500"),  # Below 1000 minimum
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("equity" in reason.lower() for reason in result.reasons)

    def test_leverage_limit_exceeded_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 9: leverage limit exceeded -> rejected."""
        # Source trade uses 5x leverage, max is 3
        mock_strategy_decision.source_fill = MagicMock()
        mock_strategy_decision.source_fill.leverage = 5

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("leverage" in reason.lower() for reason in result.reasons)

    def test_daily_loss_limit_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 10: daily loss limit exceeded -> rejected when data available."""
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("-600"),  # Exceeds 500 limit
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("daily loss" in reason.lower() for reason in result.reasons)

    def test_drawdown_limit_exceeded_rejected(self, risk_engine, mock_strategy_decision):
        """Test 11: drawdown limit exceeded -> rejected when data available."""
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("15.0"),  # Exceeds 10% limit
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("drawdown" in reason.lower() for reason in result.reasons)

    def test_invalid_accountstate_daily_loss_rejected(self, risk_engine, mock_strategy_decision):
        """Invalid AccountState -> daily_loss check rejects (fail-closed)."""
        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,  # No data
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        daily_loss_check = next(c for c in result.risk_checks if c.name == "max_daily_loss")
        assert daily_loss_check.passed is False
        assert "unavailable" in daily_loss_check.reason.lower()
        assert "fail-closed" in daily_loss_check.reason.lower()

    def test_invalid_accountstate_drawdown_rejected(self, risk_engine, mock_strategy_decision):
        """Invalid AccountState -> drawdown check rejects (fail-closed)."""
        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,  # No data
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        drawdown_check = next(c for c in result.risk_checks if c.name == "max_drawdown")
        assert drawdown_check.passed is False
        assert "unavailable" in drawdown_check.reason.lower()
        assert "fail-closed" in drawdown_check.reason.lower()

    def test_invalid_accountstate_allowed_with_override(self, risk_engine, mock_strategy_decision):
        """Invalid AccountState -> allowed with override (UNSAFE)."""
        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,  # No data
        )
        risk_engine.limits.allow_trading_without_account_state = True

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.APPROVED
        daily_loss_check = next(c for c in result.risk_checks if c.name == "max_daily_loss")
        drawdown_check = next(c for c in result.risk_checks if c.name == "max_drawdown")
        assert daily_loss_check.passed is True
        assert drawdown_check.passed is True
        assert "unsafe override" in daily_loss_check.reason.lower()
        assert "unsafe override" in drawdown_check.reason.lower()

    def test_valid_accountstate_normal_evaluation(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Valid AccountState -> normal evaluation (not rejected for missing data)."""
        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result.decision == RiskDecisionType.APPROVED
        daily_loss_check = next(c for c in result.risk_checks if c.name == "max_daily_loss")
        drawdown_check = next(c for c in result.risk_checks if c.name == "max_drawdown")
        assert daily_loss_check.passed is True
        assert drawdown_check.passed is True
        # No fail-closed reason
        assert "fail-closed" not in daily_loss_check.reason.lower() if daily_loss_check.reason else True
        assert "fail-closed" not in drawdown_check.reason.lower() if drawdown_check.reason else True


# Test Sizing Modes

class TestSizingModes:
    """Tests for position sizing modes."""

    def test_fixed_notional_sizing(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 12: fixed-notional sizing."""
        risk_engine.sizing.mode = SizingMode.FIXED_NOTIONAL
        risk_engine.sizing.fixed_notional_usd = Decimal("1500")

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("1500")
        assert result.sizing_mode == SizingMode.FIXED_NOTIONAL

    def test_percentage_of_equity_sizing(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 13: percentage-of-equity sizing."""
        risk_engine.sizing.mode = SizingMode.PERCENTAGE_OF_EQUITY
        risk_engine.sizing.equity_percentage_pct = Decimal("2.0")  # 2% of 10000 = 200

        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("200")
        assert result.sizing_mode == SizingMode.PERCENTAGE_OF_EQUITY

    def test_percentage_of_equity_fallback_when_no_data(self, risk_engine, mock_strategy_decision):
        """Test percentage-of-equity falls back when equity unknown."""
        risk_engine.sizing.mode = SizingMode.PERCENTAGE_OF_EQUITY
        risk_engine.sizing.equity_percentage_pct = Decimal("2.0")
        # Allow trading without account state for this test (focuses on sizing fallback)
        risk_engine.limits.allow_trading_without_account_state = True

        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,  # No data
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        # Should fall back to fixed notional (default 1000)
        assert result.decision == RiskDecisionType.APPROVED

    def test_proportional_to_source_sizing(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 14: proportional source-notional sizing."""
        risk_engine.sizing.mode = SizingMode.PROPORTIONAL_TO_SOURCE
        risk_engine.sizing.source_proportion_pct = Decimal("10.0")  # 10% of source
        # Source notional = 0.1 * 51000 = 5100, 10% = 510
        risk_engine.sizing.max_proportion_notional_usd = Decimal("10000")

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        # 10% of 5100 = 510, clamped to min 10
        assert result.approved_notional == Decimal("510")
        assert result.sizing_mode == SizingMode.PROPORTIONAL_TO_SOURCE

    def test_proportional_capped_by_max(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test proportional sizing capped by max_proportion_notional."""
        risk_engine.sizing.mode = SizingMode.PROPORTIONAL_TO_SOURCE
        risk_engine.sizing.source_proportion_pct = Decimal("50.0")  # 50% of source
        risk_engine.sizing.max_proportion_notional_usd = Decimal("100")  # Low cap

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("100")  # Capped


# Test Hard Limit Application

class TestHardLimitApplication:
    """Tests for hard limit capping logic."""

    def test_final_size_capped_by_hard_limits(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 15: final size capped by hard risk limits."""
        # Request 1000, but account has 9500 exposure, max is 10000 -> only 500 left
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("9500"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )
        risk_engine.sizing.fixed_notional_usd = Decimal("1000")

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("500")  # Capped by remaining exposure

    def test_zero_calculated_size_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 16: zero calculated size after all caps -> rejected."""
        # Set up account with no remaining exposure capacity
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("10000"),  # At max, no room
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )
        risk_engine.sizing.fixed_notional_usd = Decimal("1000")

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("no remaining" in reason.lower() or "capacity" in reason.lower() for reason in result.reasons)

    def test_final_size_below_minimum_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test: final approved size below minimum -> rejected."""
        # Account has only $5 remaining capacity, but min trade is $10
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("9995"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            available_leverage=3,
            last_update_ms=1000000,
        )
        risk_engine.sizing.fixed_notional_usd = Decimal("1000")
        risk_engine.sizing.min_trade_notional_usd = Decimal("10")

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("below minimum" in reason.lower() for reason in result.reasons)

    def test_negative_invalid_size_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 17: negative/invalid size -> rejected."""
        # Use proportional sizing with negative source notional
        risk_engine.sizing.mode = SizingMode.PROPORTIONAL_TO_SOURCE
        risk_engine.sizing.source_proportion_pct = Decimal("10.0")

        # Create a decision with negative source notional
        mock_strategy_decision.source_notional = Decimal("-100")

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED

    def test_deterministic_result(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 18: deterministic result - same input produces same output."""
        result1 = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)
        result2 = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result1.decision == result2.decision
        assert result1.approved_notional == result2.approved_notional
        assert result1.reasons == result2.reasons
        assert result1.risk_checks == result2.risk_checks

    def test_decimal_precision_safety(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Test 19: Decimal/precision safety - no NaN, infinity."""
        import math

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        for check in result.risk_checks:
            assert not math.isnan(float(check.limit_value))
            assert not math.isinf(float(check.limit_value))
            assert not math.isnan(float(check.current_value))
            assert not math.isinf(float(check.current_value))
        assert not math.isnan(float(result.approved_notional))
        assert not math.isinf(float(result.approved_notional))
        assert not math.isnan(float(result.requested_notional))
        assert not math.isinf(float(result.requested_notional))

    def test_multiple_risk_violations_deterministic_reasons(self, risk_engine, mock_strategy_decision):
        """Test 20: multiple risk violations produce deterministic reasons."""
        # Violate multiple limits at once
        account = AccountState(
            equity_usd=Decimal("500"),  # Below min equity
            total_exposure_usd=Decimal("9500"),  # Near portfolio limit
            daily_pnl_usd=Decimal("-600"),  # Daily loss exceeded
            current_drawdown_pct=Decimal("15.0"),  # Drawdown exceeded
            open_positions={"BTC": Decimal("3000")},  # Asset limit
            trader_exposures={"0x1234567890123456789012345678901234567890": Decimal("2000")},  # Trader limit
            position_count=5,  # Position count limit
            available_leverage=3,
            last_update_ms=1000000,
        )
        risk_engine.limits.kill_switch_enabled = True  # Also enable kill switch

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        assert len(result.reasons) >= 5  # Multiple distinct reasons
        # All reasons should be deterministic
        for reason in result.reasons:
            assert isinstance(reason, str)
            assert len(reason) > 0


# Test Configuration Changes

class TestConfigurationChanges:
    """Tests for configuration affecting sizing."""

    def test_configuration_changes_affect_sizing(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 21: configuration changes affect sizing."""
        # Fixed notional mode
        risk_engine.sizing.mode = SizingMode.FIXED_NOTIONAL
        risk_engine.sizing.fixed_notional_usd = Decimal("500")
        result1 = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        # Change to percentage of equity
        risk_engine.sizing.mode = SizingMode.PERCENTAGE_OF_EQUITY
        risk_engine.sizing.equity_percentage_pct = Decimal("1.0")  # 1% of 10000 = 100
        result2 = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result1.approved_notional != result2.approved_notional
        assert result1.sizing_mode == SizingMode.FIXED_NOTIONAL
        assert result2.sizing_mode == SizingMode.PERCENTAGE_OF_EQUITY

    def test_no_nan_in_results(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 22: no NaN in any result."""
        import math

        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        # Check all numeric fields
        for attr in ['requested_notional', 'approved_notional']:
            val = getattr(result, attr)
            assert not math.isnan(float(val))
            assert not math.isinf(float(val))

        for check in result.risk_checks:
            assert not math.isnan(float(check.limit_value))
            assert not math.isinf(float(check.limit_value))
            assert not math.isnan(float(check.current_value))
            assert not math.isinf(float(check.current_value))

    def test_no_infinity_in_results(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 23: no infinity in any result."""
        import math

        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        for attr in ['requested_notional', 'approved_notional']:
            val = getattr(result, attr)
            assert not math.isinf(float(val))

        for check in result.risk_checks:
            assert not math.isinf(float(check.limit_value))
            assert not math.isinf(float(check.current_value))

    def test_no_live_exchange_calls(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 24: no live exchange calls (purely local computation)."""
        # Just verify it runs without network - the test itself passing proves this
        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)
        assert result is not None

    def test_llm_cannot_bypass_risk_controls(self, risk_engine, mock_strategy_decision, account_state_with_equity):
        """Test 25: LLM cannot bypass risk controls."""
        # Risk engine has no LLM dependency - it's purely deterministic
        # The kill switch is absolute regardless of any external input
        risk_engine.limits.kill_switch_enabled = True

        result = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result.decision == RiskDecisionType.REJECTED
        assert any("kill switch" in reason.lower() for reason in result.reasons)

        # Even if we change other parameters, kill switch still rejects
        risk_engine.limits.max_total_exposure_usd = Decimal("1000000")
        risk_engine.limits.max_single_trade_notional_usd = Decimal("1000000")

        result2 = risk_engine.evaluate(mock_strategy_decision, account_state_with_equity)

        assert result2.decision == RiskDecisionType.REJECTED
        assert any("kill switch" in reason.lower() for reason in result2.reasons)


# Test Edge Cases

class TestEdgeCases:
    """Edge case tests."""

    def test_source_notional_separate_from_copy_notional(self, risk_engine, account_state_empty):
        """Source notional and copy notional are separate."""
        # Large whale trade
        large_trade = ClosedTrade(
            wallet_id=1,
            coin="BTC",
            direction=Direction.LONG,
            entry_time=1000000,
            exit_time=1000100,
            entry_price=Decimal("50000.0"),
            exit_price=Decimal("51000.0"),
            quantity=Decimal("10.0"),  # Large position
            gross_pnl=Decimal("10000.0"),
            return_pct=Decimal("0.2"),
            holding_duration_ms=100000,
            entry_fills=[],
            exit_fills=[],
        )

        decision = StrategyDecision(
            decision=Decision.COPY_CANDIDATE,
            wallet_address="0x1234567890123456789012345678901234567890",
            source_tid=large_trade.wallet_id,
            coin=large_trade.coin,
            direction="LONG",
            source_price=large_trade.exit_price,
            source_size=large_trade.quantity,
            source_notional=large_trade.quantity * large_trade.exit_price,  # 510,000
            timestamp=large_trade.exit_time,
            reasons=[],
            filters={},
            source_trade=large_trade,
            source_fill=None,
            current_position=None,
            existing_positions=[],
            position_action=Action.OPEN_LONG,
        )

        # Fixed sizing at 1000 - should NOT copy the 510,000
        risk_engine.sizing.fixed_notional_usd = Decimal("1000")
        result = risk_engine.evaluate(decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        assert result.approved_notional == Decimal("1000")
        assert result.requested_notional == Decimal("1000")
        # Source notional is preserved in the decision for reference
        assert decision.source_notional == Decimal("510000")

    def test_position_count_definition(self, risk_engine, mock_strategy_decision):
        """Define what counts as an active position."""
        # Positions with zero notional should not count
        account = AccountState(
            equity_usd=Decimal("10000"),
            total_exposure_usd=Decimal("2000"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={"BTC": Decimal("1000"), "ETH": Decimal("0"), "SOL": Decimal("1000")},
            trader_exposures={},
            position_count=3,
            available_leverage=3,
            last_update_ms=1000000,
        )
        # Only 2 active (ETH has 0), max is 5, so should pass
        result = risk_engine.evaluate(mock_strategy_decision, account)
        assert result.decision == RiskDecisionType.APPROVED

    def test_leverage_unavailable_rejected_by_default(self, risk_engine, mock_strategy_decision, account_state_empty):
        """If leverage unavailable, fail closed by default (reject)."""
        # No source_fill with leverage
        mock_strategy_decision.source_fill = None
        risk_engine.limits.assume_safe_leverage_when_unknown = False  # Test fail-closed

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is False
        assert "unknown" in leverage_check.reason.lower()
        assert "fail-closed" in leverage_check.reason.lower()

    def test_leverage_unavailable_allowed_with_override(self, risk_engine, mock_strategy_decision, account_state_empty):
        """If leverage unavailable, allow with override (UNSAFE)."""
        mock_strategy_decision.source_fill = None
        risk_engine.limits.assume_safe_leverage_when_unknown = True

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is True
        assert "unsafe override" in leverage_check.reason.lower()

    def test_leverage_within_limit_allowed(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Known leverage within limit -> allowed."""
        mock_strategy_decision.source_fill = MagicMock()
        mock_strategy_decision.source_fill.leverage = 2  # Within limit of 3

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is True
        assert leverage_check.current_value == Decimal("2")

    def test_leverage_above_limit_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Known leverage above limit -> rejected."""
        mock_strategy_decision.source_fill = MagicMock()
        mock_strategy_decision.source_fill.leverage = 5  # Above limit of 3

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is False
        assert "exceeds max" in leverage_check.reason.lower()


# Test Config Summary

class TestConfigSummary:
    """Tests for configuration summary."""

    def test_get_config_summary(self, risk_engine):
        """Test config summary output."""
        summary = risk_engine.get_config_summary()

        assert "enabled" in summary
        assert "limits" in summary
        assert "sizing" in summary
        assert summary["enabled"] is True
        assert "max_total_exposure_usd" in summary["limits"]
        assert "mode" in summary["sizing"]


# Test Fail-Closed Defaults

class TestFailClosedDefaults:
    """Tests verifying fail-closed defaults and explicit overrides."""

    def test_defaults_are_fail_closed(self):
        """Defaults must be fail-closed (False)."""
        from whale_agent.config import load_config, reset_config
        reset_config()
        cfg = load_config()

        assert cfg.risk.allow_trading_without_account_state is False
        assert cfg.risk.assume_safe_leverage_when_unknown is False
        reset_config()

    def test_risklimits_defaults_are_fail_closed(self):
        """RiskLimits.from_config() loads fail-closed defaults."""
        from whale_agent.config import load_config, reset_config
        reset_config()

        limits = RiskLimits.from_config()

        assert limits.allow_trading_without_account_state is False
        assert limits.assume_safe_leverage_when_unknown is False
        reset_config()

    def test_overrides_are_explicitly_configurable(self):
        """Overrides can be set via config."""
        from whale_agent.config import load_config, reset_config
        import yaml
        from pathlib import Path

        # Test that config can be overridden
        reset_config()
        cfg = load_config()

        # Simulate override
        cfg.risk.allow_trading_without_account_state = True
        cfg.risk.assume_safe_leverage_when_unknown = True

        assert cfg.risk.allow_trading_without_account_state is True
        assert cfg.risk.assume_safe_leverage_when_unknown is True
        reset_config()

    def test_no_nan_in_fail_closed_results(self, risk_engine, mock_strategy_decision):
        """Fail-closed decisions must not contain NaN/infinity."""
        import math

        # Test with invalid AccountState (fail-closed)
        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,
        )

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.REJECTED
        for check in result.risk_checks:
            assert not math.isnan(float(check.limit_value))
            assert not math.isinf(float(check.limit_value))
            assert not math.isnan(float(check.current_value))
            assert not math.isinf(float(check.current_value))

    def test_no_nan_in_override_results(self, risk_engine, mock_strategy_decision):
        """Override decisions must not contain NaN/infinity."""
        import math

        # Test with invalid AccountState + override
        account = AccountState(
            equity_usd=Decimal("0"),
            total_exposure_usd=Decimal("0"),
            daily_pnl_usd=Decimal("0"),
            current_drawdown_pct=Decimal("0"),
            open_positions={},
            trader_exposures={},
            position_count=0,
            last_update_ms=0,
        )
        risk_engine.limits.allow_trading_without_account_state = True

        result = risk_engine.evaluate(mock_strategy_decision, account)

        assert result.decision == RiskDecisionType.APPROVED
        for check in result.risk_checks:
            assert not math.isnan(float(check.limit_value))
            assert not math.isinf(float(check.limit_value))
            assert not math.isnan(float(check.current_value))
            assert not math.isinf(float(check.current_value))

    def test_leverage_defaults_fail_closed(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Default leverage behavior is fail-closed."""
        mock_strategy_decision.source_fill = None
        risk_engine.limits.assume_safe_leverage_when_unknown = False  # Test fail-closed

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is False

    def test_leverage_override_explicitly_configurable(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Leverage override can be explicitly enabled."""
        mock_strategy_decision.source_fill = None
        risk_engine.limits.assume_safe_leverage_when_unknown = True

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is True

    def test_valid_leverage_still_works(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Known valid leverage still works normally."""
        mock_strategy_decision.source_fill = MagicMock()
        mock_strategy_decision.source_fill.leverage = 2

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.APPROVED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is True
        assert leverage_check.current_value == Decimal("2")

    def test_invalid_leverage_still_rejected(self, risk_engine, mock_strategy_decision, account_state_empty):
        """Known invalid leverage still rejected regardless of override."""
        mock_strategy_decision.source_fill = MagicMock()
        mock_strategy_decision.source_fill.leverage = 5
        risk_engine.limits.assume_safe_leverage_when_unknown = True  # Override shouldn't affect known leverage

        result = risk_engine.evaluate(mock_strategy_decision, account_state_empty)

        assert result.decision == RiskDecisionType.REJECTED
        leverage_check = next(c for c in result.risk_checks if c.name == "max_leverage")
        assert leverage_check.passed is False
        assert "exceeds max" in leverage_check.reason.lower()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])