"""
Unit tests for trader ranking and selection.
All tests use deterministic fixtures - no live API.
"""
from __future__ import annotations
import pytest
import math
from decimal import Decimal
from unittest.mock import AsyncMock, patch, MagicMock

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.ranking.ranking import (
    TraderRanking,
    ComponentScores,
    RankingConfig,
    rank_candidates,
    _normalize_win_rate,
    _normalize_profit_factor,
    _normalize_max_drawdown,
    _normalize_avg_return,
    _normalize_consistency,
    _normalize_activity,
    _calculate_sample_confidence,
    _normalize_data_quality,
    _calculate_component_scores,
    _generate_explanation,
)
from whale_agent.ranking.service import TraderRankingService
from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
from whale_agent.analytics.reconstruction import Fill, ClosedTrade, Direction
from whale_agent.discovery.discovery import WalletCandidate


# =============================================================================
# Test Fixtures
# =============================================================================

def make_fill(tid: int, wallet_id: int, coin: str, timestamp: int, side: str, price: float, size: float) -> Fill:
    """Create a Fill object for testing."""
    return Fill(
        tid=tid,
        wallet_id=wallet_id,
        coin=coin,
        timestamp=timestamp,
        side=side,
        price=Decimal(str(price)),
        size=Decimal(str(size)),
        notional_value=Decimal(str(price * size)),
    )


def make_closed_trade(
    trade_id: int,
    wallet_id: int,
    coin: str,
    direction: str,
    entry_time: int,
    exit_time: int,
    entry_price: float,
    exit_price: float,
    quantity: float,
    gross_pnl: float,
    return_pct: float,
    holding_duration_hours: float
) -> ClosedTrade:
    """Create a ClosedTrade object for testing."""
    return ClosedTrade(
        wallet_id=wallet_id,
        coin=coin,
        direction=Direction(direction),
        entry_time=entry_time,
        exit_time=exit_time,
        entry_price=Decimal(str(entry_price)),
        exit_price=Decimal(str(exit_price)),
        quantity=Decimal(str(quantity)),
        gross_pnl=Decimal(str(gross_pnl)),
        return_pct=Decimal(str(return_pct)),
        holding_duration_ms=int(holding_duration_hours * 3600 * 1000),
        entry_fills=[],
        exit_fills=[],
    )


def make_analytics(
    total_closed_trades: int = 10,
    win_rate: float = 60.0,
    profit_factor: float = 2.0,
    max_drawdown_pct: float = 10.0,
    avg_return_pct: float = 1.0,
    consecutive_wins: int = 3,
    consecutive_losses: int = 1,
    trades_per_day: float = 0.5,
    avg_holding_hours: float = 24.0,
    observation_days: float = 30.0,
    data_quality_issues: list = None,
    missing_timestamps: int = 0,
    invalid_prices: int = 0,
    zero_quantities: int = 0,
    duplicate_fills: int = 0,
    gross_pnl: float = 1000.0,
) -> TraderAnalytics:
    """Create a TraderAnalytics object with specified metrics."""
    dq = DataQuality()
    dq.total_fills = total_closed_trades * 2
    dq.total_closed_trades = total_closed_trades
    dq.total_open_positions = 0
    dq.observation_days = observation_days
    dq.issues = data_quality_issues or []
    dq.missing_timestamps = missing_timestamps
    dq.invalid_prices = invalid_prices
    dq.zero_quantities = zero_quantities
    dq.duplicate_fills = duplicate_fills
    
    analytics = TraderAnalytics(
        wallet_id=1,
        data_quality=dq,
    )
    analytics.total_closed_trades = total_closed_trades
    analytics.win_rate = Decimal(str(win_rate)).quantize(Decimal("0.01"))
    analytics.profit_factor = Decimal(str(profit_factor)).quantize(Decimal("0.01")) if profit_factor else None
    analytics.max_drawdown_pct = Decimal(str(max_drawdown_pct)).quantize(Decimal("0.01"))
    analytics.avg_return_pct = Decimal(str(avg_return_pct)).quantize(Decimal("0.01"))
    analytics.consecutive_wins = consecutive_wins
    analytics.consecutive_losses = consecutive_losses
    analytics.trades_per_day = Decimal(str(trades_per_day)).quantize(Decimal("0.01"))
    analytics.avg_holding_hours = Decimal(str(avg_holding_hours)).quantize(Decimal("0.01"))
    analytics.gross_pnl = Decimal(str(gross_pnl))
    
    return analytics


def make_closed_trades_list(
    n: int,
    win_rate: float = 0.6,
    avg_return: float = 1.0,
    return_std: float = 2.0,
    base_time: int = 1000000
) -> list[ClosedTrade]:
    """Create a list of closed trades with specified characteristics."""
    trades = []
    day_ms = 86400000
    
    for i in range(n):
        is_win = (i % int(1/win_rate)) != 0 if win_rate > 0 else False
        return_pct = avg_return + (i % 3 - 1) * return_std / 3
        
        if is_win:
            gross_pnl = abs(return_pct) * 100  # rough PnL
        else:
            gross_pnl = -abs(return_pct) * 100
            
        trades.append(make_closed_trade(
            trade_id=i+1,
            wallet_id=1,
            coin="BTC",
            direction="long" if i % 2 == 0 else "short",
            entry_time=base_time + i * day_ms,
            exit_time=base_time + i * day_ms + 3600000,
            entry_price=50000.0,
            exit_price=50000.0 + gross_pnl,
            quantity=0.1,
            gross_pnl=gross_pnl,
            return_pct=return_pct,
            holding_duration_hours=24.0
        ))
    
    return trades


# =============================================================================
# Normalization Function Tests
# =============================================================================

class TestNormalizationFunctions:
    """Tests for individual normalization functions."""

    def test_normalize_win_rate(self):
        """Test win rate normalization (0-100% -> 0-1)."""
        assert _normalize_win_rate(Decimal("0")) == Decimal("0")
        assert _normalize_win_rate(Decimal("50")) == Decimal("0.5")
        assert _normalize_win_rate(Decimal("100")) == Decimal("1")
        assert _normalize_win_rate(Decimal("55.55")) == Decimal("0.5555")

    def test_normalize_profit_factor(self):
        """Test profit factor normalization (log scale with cap)."""
        # None or zero -> 0
        assert _normalize_profit_factor(None, 5.0) == Decimal("0")
        assert _normalize_profit_factor(Decimal("0"), 5.0) == Decimal("0")
        
        # Normal values
        pf1 = _normalize_profit_factor(Decimal("1.0"), 5.0)
        pf2 = _normalize_profit_factor(Decimal("2.0"), 5.0)
        pf5 = _normalize_profit_factor(Decimal("5.0"), 5.0)
        pf10 = _normalize_profit_factor(Decimal("10.0"), 5.0)  # capped
        
        assert pf1 < pf2 < pf5 == pf10  # capped at 5.0
        assert float(pf5) <= 1.0

    def test_normalize_max_drawdown(self):
        """Test max drawdown normalization (inverse risk score)."""
        # Zero drawdown -> 1 (best)
        assert _normalize_max_drawdown(Decimal("0"), 50.0) == Decimal("1")
        
        # Normal values
        dd10 = _normalize_max_drawdown(Decimal("10"), 50.0)
        dd25 = _normalize_max_drawdown(Decimal("25"), 50.0)
        dd50 = _normalize_max_drawdown(Decimal("50"), 50.0)
        dd100 = _normalize_max_drawdown(Decimal("100"), 50.0)  # capped
        
        assert dd10 > dd25 > dd50 == dd100  # capped at 50%
        assert float(dd50) == 0.0

    def test_normalize_avg_return(self):
        """Test average return normalization (linear with cap)."""
        assert _normalize_avg_return(Decimal("0"), 5.0) == Decimal("0")
        assert _normalize_avg_return(Decimal("-1"), 5.0) == Decimal("0")
        
        ret1 = _normalize_avg_return(Decimal("1.0"), 5.0)
        ret3 = _normalize_avg_return(Decimal("3.0"), 5.0)
        ret5 = _normalize_avg_return(Decimal("5.0"), 5.0)
        ret10 = _normalize_avg_return(Decimal("10.0"), 5.0)  # capped
        
        assert ret1 < ret3 < ret5 == ret10
        assert float(ret5) == 1.0

    def test_normalize_consistency(self):
        """Test consistency normalization based on return std dev."""
        # Empty trades -> 0
        assert _normalize_consistency([], 10.0) == Decimal("0")
        
        # Single trade -> 0
        trades1 = make_closed_trades_list(1)
        assert _normalize_consistency(trades1, 10.0) == Decimal("0")
        
        # Two trades with different returns -> some score
        trades2 = make_closed_trades_list(2, return_std=5.0)
        score = _normalize_consistency(trades2, 10.0)
        assert 0 <= float(score) <= 1
        
        # Low std dev -> high consistency
        trades_low_std = make_closed_trades_list(10, return_std=1.0)
        score_low = _normalize_consistency(trades_low_std, 10.0)
        
        # High std dev -> low consistency
        trades_high_std = make_closed_trades_list(10, return_std=8.0)
        score_high = _normalize_consistency(trades_high_std, 10.0)
        
        assert float(score_low) > float(score_high)

    def test_normalize_activity(self):
        """Test activity normalization (trades per day, log scale)."""
        assert _normalize_activity(Decimal("0"), 10.0) == Decimal("0")
        
        tpd1 = _normalize_activity(Decimal("1.0"), 10.0)
        tpd5 = _normalize_activity(Decimal("5.0"), 10.0)
        tpd10 = _normalize_activity(Decimal("10.0"), 10.0)
        tpd100 = _normalize_activity(Decimal("100.0"), 10.0)  # capped
        
        assert tpd1 < tpd5 < tpd10 == tpd100

    def test_calculate_sample_confidence(self):
        """Test sample confidence calculation."""
        # Zero trades -> 0
        assert _calculate_sample_confidence(0, 100, 0.95) == Decimal("0")
        
        # Increasing trades -> increasing confidence
        c10 = _calculate_sample_confidence(10, 100, 0.95)
        c50 = _calculate_sample_confidence(50, 100, 0.95)
        c100 = _calculate_sample_confidence(100, 100, 0.95)
        c500 = _calculate_sample_confidence(500, 100, 0.95)
        c1000 = _calculate_sample_confidence(1000, 100, 0.95)
        
        assert float(c10) < float(c50) < float(c100) < float(c500) < float(c1000)
        # At n=half_life=100: confidence = 100/(100+100) = 0.5
        assert float(c100) == pytest.approx(0.5, rel=0.01)
        
        # Capped at max_confidence
        assert float(c1000) <= 0.95

    def test_normalize_data_quality(self):
        """Test data quality normalization."""
        # Perfect quality
        score = _normalize_data_quality(
            issues=[], missing_timestamps=0, invalid_prices=0,
            zero_quantities=0, duplicate_fills=0,
            max_issues=5, observation_days=30.0, min_observation_days=30.0
        )
        assert float(score) == 1.0
        
        # Some issues
        score_issues = _normalize_data_quality(
            issues=["issue1", "issue2"], missing_timestamps=1, invalid_prices=0,
            zero_quantities=0, duplicate_fills=0,
            max_issues=5, observation_days=30.0, min_observation_days=30.0
        )
        assert 0 < float(score_issues) < 1.0
        
        # Max issues
        score_max = _normalize_data_quality(
            issues=["i1","i2","i3","i4","i5","i6"], missing_timestamps=0, invalid_prices=0,
            zero_quantities=0, duplicate_fills=0,
            max_issues=5, observation_days=30.0, min_observation_days=30.0
        )
        assert float(score_max) == 0.3 * 1.0  # only obs score remains
        
        # Short observation period
        score_short = _normalize_data_quality(
            issues=[], missing_timestamps=0, invalid_prices=0,
            zero_quantities=0, duplicate_fills=0,
            max_issues=5, observation_days=15.0, min_observation_days=30.0
        )
        assert 0 < float(score_short) < 1.0


# =============================================================================
# Component Score Tests
# =============================================================================

class TestComponentScores:
    """Tests for component score calculation."""

    def test_performance_score_improves_with_better_profit_factor(self):
        """Test that better profit factor improves performance score."""
        config = RankingConfig()
        
        analytics1 = make_analytics(profit_factor=1.5)
        analytics2 = make_analytics(profit_factor=3.0)
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(10)
        
        comp1 = _calculate_component_scores(analytics1, trades1, config)
        comp2 = _calculate_component_scores(analytics2, trades2, config)
        
        assert float(comp2.performance_score) > float(comp1.performance_score)

    def test_performance_score_improves_with_better_win_rate(self):
        """Test that better win rate improves performance score."""
        config = RankingConfig()
        
        analytics1 = make_analytics(win_rate=40.0)
        analytics2 = make_analytics(win_rate=70.0)
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(10)
        
        comp1 = _calculate_component_scores(analytics1, trades1, config)
        comp2 = _calculate_component_scores(analytics2, trades2, config)
        
        assert float(comp2.performance_score) > float(comp1.performance_score)

    def test_risk_score_decreases_with_higher_drawdown(self):
        """Test that higher drawdown reduces risk score."""
        config = RankingConfig()
        
        analytics1 = make_analytics(max_drawdown_pct=5.0)
        analytics2 = make_analytics(max_drawdown_pct=30.0)
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(10)
        
        comp1 = _calculate_component_scores(analytics1, trades1, config)
        comp2 = _calculate_component_scores(analytics2, trades2, config)
        
        assert float(comp2.risk_score) < float(comp1.risk_score)

    def test_data_quality_affects_score(self):
        """Test that poor data quality affects data quality score."""
        config = RankingConfig()
        
        analytics1 = make_analytics(data_quality_issues=[])
        analytics2 = make_analytics(data_quality_issues=["issue1", "issue2", "issue3"])
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(10)
        
        comp1 = _calculate_component_scores(analytics1, trades1, config)
        comp2 = _calculate_component_scores(analytics2, trades2, config)
        
        assert float(comp2.data_quality_score) < float(comp1.data_quality_score)

    def test_more_observations_increase_sample_confidence(self):
        """Test that more observations increase sample confidence."""
        config = RankingConfig(half_life_trades=100, max_confidence=0.95)
        
        analytics1 = make_analytics(total_closed_trades=10)
        analytics2 = make_analytics(total_closed_trades=100)
        analytics3 = make_analytics(total_closed_trades=500)
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(100)
        trades3 = make_closed_trades_list(500)
        
        conf1 = _calculate_sample_confidence(10, config.half_life_trades, config.max_confidence)
        conf2 = _calculate_sample_confidence(100, config.half_life_trades, config.max_confidence)
        conf3 = _calculate_sample_confidence(500, config.half_life_trades, config.max_confidence)
        
        assert float(conf1) < float(conf2) < float(conf3)
        assert float(conf3) <= config.max_confidence

    def test_confidence_has_diminishing_returns(self):
        """Test that confidence has diminishing returns (marginal gain per trade decreases)."""
        config = RankingConfig(half_life_trades=100, max_confidence=0.95)
        
        # Marginal gain per trade should decrease
        # Gain from 10->11 should be > gain from 100->101
        gain_10 = _calculate_sample_confidence(11, 100, 0.95) - _calculate_sample_confidence(10, 100, 0.95)
        gain_100 = _calculate_sample_confidence(101, 100, 0.95) - _calculate_sample_confidence(100, 100, 0.95)
        gain_500 = _calculate_sample_confidence(501, 100, 0.95) - _calculate_sample_confidence(500, 100, 0.95)
        
        assert float(gain_10) > float(gain_100) > float(gain_500)

    def test_missing_metrics_handled_safely(self):
        """Test that missing metrics are handled safely (no NaN/inf)."""
        config = RankingConfig()
        
        # Zero trades
        analytics = make_analytics(total_closed_trades=0)
        analytics.profit_factor = None
        analytics.max_drawdown_pct = Decimal("0")
        analytics.avg_return_pct = Decimal("0")
        
        trades = []
        
        comp = _calculate_component_scores(analytics, trades, config)
        
        # All scores should be valid numbers
        assert 0 <= float(comp.performance_score) <= 1
        assert 0 <= float(comp.risk_score) <= 1
        assert 0 <= float(comp.consistency_score) <= 1
        assert 0 <= float(comp.activity_score) <= 1
        assert 0 <= float(comp.data_quality_score) <= 1

    def test_zero_losses_infinite_profit_factor(self):
        """Test zero losses / infinite profit factor handled."""
        config = RankingConfig()
        
        analytics = make_analytics(profit_factor=100.0)  # Very high (effectively infinite)
        trades = make_closed_trades_list(10)
        
        comp = _calculate_component_scores(analytics, trades, config)
        
        # Should be capped, not infinite
        assert 0 <= float(comp.performance_score) <= 1
        assert not math.isinf(float(comp.performance_score))
        assert not math.isnan(float(comp.performance_score))

    def test_negative_pnl(self):
        """Test negative PnL handled."""
        config = RankingConfig()
        
        analytics = make_analytics(gross_pnl=-1000.0, win_rate=30.0, profit_factor=0.5, avg_return_pct=-1.0)
        trades = make_closed_trades_list(10)
        
        comp = _calculate_component_scores(analytics, trades, config)
        
        assert 0 <= float(comp.performance_score) <= 1
        assert not math.isinf(float(comp.performance_score))
        assert not math.isnan(float(comp.performance_score))

    def test_identical_traders_produce_identical_scores(self):
        """Test deterministic scoring - identical inputs produce identical outputs."""
        config = RankingConfig()
        
        analytics1 = make_analytics()
        analytics2 = make_analytics()
        
        trades1 = make_closed_trades_list(10)
        trades2 = make_closed_trades_list(10)
        
        comp1 = _calculate_component_scores(analytics1, trades1, config)
        comp2 = _calculate_component_scores(analytics2, trades2, config)
        
        assert comp1.performance_score == comp2.performance_score
        assert comp1.risk_score == comp2.risk_score
        assert comp1.consistency_score == comp2.consistency_score
        assert comp1.activity_score == comp2.activity_score
        assert comp1.data_quality_score == comp2.data_quality_score


# =============================================================================
# Ranking Tests
# =============================================================================

class TestRanking:
    """Tests for the main ranking function."""

    def test_ranking_order(self):
        """Test that ranking orders traders correctly."""
        config = RankingConfig()
        
        # Trader A: Better metrics
        analytics_a = make_analytics(
            total_closed_trades=100,
            win_rate=70.0,
            profit_factor=3.0,
            max_drawdown_pct=5.0,
            avg_return_pct=2.0
        )
        trades_a = make_closed_trades_list(100, win_rate=0.7, avg_return=2.0)
        
        # Trader B: Worse metrics
        analytics_b = make_analytics(
            total_closed_trades=50,
            win_rate=50.0,
            profit_factor=1.5,
            max_drawdown_pct=20.0,
            avg_return_pct=0.5
        )
        trades_b = make_closed_trades_list(50, win_rate=0.5, avg_return=0.5)
        
        candidates = [
            (1, "0xaaa", analytics_a, trades_a),
            (2, "0xbbb", analytics_b, trades_b),
        ]
        
        ranked = rank_candidates(candidates, config)
        
        assert len(ranked) == 2
        assert ranked[0].wallet_address == "0xaaa"  # Better trader first
        assert ranked[0].rank == 1
        assert ranked[1].rank == 2

    def test_tie_breaking(self):
        """Test deterministic tie-breaking."""
        config = RankingConfig()
        
        # Two traders with identical metrics
        analytics = make_analytics(total_closed_trades=100)
        trades = make_closed_trades_list(100)
        
        candidates = [
            (1, "0xaaa", analytics, trades),
            (2, "0xbbb", analytics, trades),
        ]
        
        ranked = rank_candidates(candidates, config)
        
        # Should be ordered by wallet address as final tiebreaker
        assert ranked[0].wallet_address == "0xaaa"
        assert ranked[1].wallet_address == "0xbbb"

    def test_stage4_ineligible_wallet_excluded(self):
        """Test that Stage 4 ineligible wallets are excluded."""
        config = RankingConfig(min_closed_trades=10)
        
        # Ineligible: too few trades
        analytics_ineligible = make_analytics(total_closed_trades=5)
        trades_ineligible = make_closed_trades_list(5)
        
        # Eligible
        analytics_eligible = make_analytics(total_closed_trades=20)
        trades_eligible = make_closed_trades_list(20)
        
        candidates = [
            (1, "0xaaa", analytics_eligible, trades_eligible),
            (2, "0xbbb", analytics_ineligible, trades_ineligible),
        ]
        
        ranked = rank_candidates(candidates, config)
        
        assert len(ranked) == 1
        assert ranked[0].wallet_address == "0xaaa"

    def test_no_nan_in_final_results(self):
        """Test that no NaN values in final results."""
        import math
        config = RankingConfig()
        
        analytics = make_analytics()
        trades = make_closed_trades_list(10)
        
        candidates = [(1, "0xaaa", analytics, trades)]
        ranked = rank_candidates(candidates, config)
        
        assert len(ranked) == 1
        r = ranked[0]
        
        assert not math.isnan(float(r.final_score))
        assert not math.isnan(float(r.sample_confidence))
        assert not math.isnan(float(r.performance_score))
        assert not math.isnan(float(r.risk_score))
        assert not math.isnan(float(r.consistency_score))
        assert not math.isnan(float(r.activity_score))
        assert not math.isnan(float(r.data_quality_score))

    def test_no_infinity_in_final_results(self):
        """Test that no infinity values in final results."""
        import math
        config = RankingConfig()
        
        # Extreme values
        analytics = make_analytics(
            profit_factor=1000.0,  # near infinite
            max_drawdown_pct=0.0,  # zero
            avg_return_pct=100.0   # huge
        )
        trades = make_closed_trades_list(10)
        
        candidates = [(1, "0xaaa", analytics, trades)]
        ranked = rank_candidates(candidates, config)
        
        assert len(ranked) == 1
        r = ranked[0]
        
        assert not math.isinf(float(r.final_score))
        assert not math.isinf(float(r.sample_confidence))
        assert not math.isinf(float(r.performance_score))
        assert not math.isinf(float(r.risk_score))

    def test_configurable_weights(self):
        """Test that weights are configurable and affect ranking."""
        # Config where performance is everything
        config_perf = RankingConfig(
            performance_weight=1.0, risk_weight=0.0, consistency_weight=0.0,
            activity_weight=0.0, data_quality_weight=0.0
        )
        
        # Config where risk is everything
        config_risk = RankingConfig(
            performance_weight=0.0, risk_weight=1.0, consistency_weight=0.0,
            activity_weight=0.0, data_quality_weight=0.0
        )
        
        analytics_good_perf = make_analytics(win_rate=70.0, profit_factor=3.0, max_drawdown_pct=30.0)
        analytics_good_risk = make_analytics(win_rate=40.0, profit_factor=1.2, max_drawdown_pct=5.0)
        
        trades_perf = make_closed_trades_list(100)
        trades_risk = make_closed_trades_list(100)
        
        candidates = [
            (1, "0xperf", analytics_good_perf, trades_perf),
            (2, "0xrisk", analytics_good_risk, trades_risk),
        ]
        
        ranked_perf = rank_candidates(candidates, config_perf)
        ranked_risk = rank_candidates(candidates, config_risk)
        
        # With performance weight, good_perf should win
        assert ranked_perf[0].wallet_address == "0xperf"
        
        # With risk weight, good_risk should win
        assert ranked_risk[0].wallet_address == "0xrisk"

    def test_explanation_generation(self):
        """Test deterministic explanation generation."""
        config = RankingConfig()
        
        analytics = make_analytics(
            total_closed_trades=200,
            win_rate=65.0,
            profit_factor=2.5,
            max_drawdown_pct=8.0,
            data_quality_issues=[]
        )
        trades = make_closed_trades_list(200)
        
        candidates = [(1, "0xaaa", analytics, trades)]
        ranked = rank_candidates(candidates, config)
        
        assert len(ranked) == 1
        explanation = ranked[0].explanation
        
        assert isinstance(explanation, list)
        assert len(explanation) > 0
        
        # Should contain specific metrics
        exp_str = " ".join(explanation)
        # Check for expected components
        assert "drawdown" in exp_str.lower() or "sample" in exp_str.lower()
        assert "performance" in exp_str.lower() or "consistent" in exp_str.lower() or "data quality" in exp_str.lower()


# =============================================================================
# Integration Tests
# =============================================================================

class TestTraderRankingService:
    """Integration tests for TraderRankingService (mocked)."""

    @pytest.mark.asyncio
    async def test_discover_and_rank_empty(self):
        """Test discover and rank with no candidates."""
        from whale_agent.discovery.discovery import WalletDiscovery
        
        # Mock discovery to return empty
        mock_discovery = AsyncMock(spec=WalletDiscovery)
        mock_discovery.discover_and_filter = AsyncMock(return_value=[])
        
        service = TraderRankingService()
        service.discovery = mock_discovery
        
        ranked = await service.discover_and_rank()
        
        assert ranked == []

    @pytest.mark.asyncio
    async def test_rank_addresses(self):
        """Test ranking specific addresses."""
        service = TraderRankingService()
        
        # Mock _get_analytics
        analytics = make_analytics(total_closed_trades=50)
        trades = make_closed_trades_list(50)
        
        with patch.object(service, '_get_analytics', return_value=(analytics, trades)):
            ranked = await service.rank_addresses(["0x123", "0x456"])
        
        assert len(ranked) == 2


# =============================================================================
# Run
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])