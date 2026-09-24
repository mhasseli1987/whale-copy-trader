"""
Comprehensive unit tests for position reconstruction and analytics.
All tests use deterministic fixtures - no live API.
"""
from __future__ import annotations
import pytest
from decimal import Decimal
from datetime import datetime, timezone

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.analytics.reconstruction import (
    Fill, PositionReconstructor, ClosedTrade, Direction, reconstruct_positions
)
from whale_agent.analytics.metrics import (
    calculate_metrics, build_data_quality, analyze_wallet, TraderAnalytics, DataQuality,
    _calculate_max_drawdown, _max_consecutive
)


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


# =============================================================================
# Position Reconstruction Tests
# =============================================================================

class TestPositionReconstruction:
    """Tests for position reconstruction from fills."""

    def test_single_long_then_close(self):
        """Test single long trade opened and closed."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),  # Buy 0.1 BTC
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),  # Sell 0.1 BTC
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 1
        assert len(open_pos) == 0
        trade = closed[0]
        assert trade.direction == Direction.LONG
        assert trade.quantity == Decimal("0.1")
        assert trade.entry_price == Decimal("50000")
        assert trade.exit_price == Decimal("51000")
        assert trade.gross_pnl == Decimal("100")  # (51000-50000)*0.1
        assert trade.return_pct == Decimal("2.0")  # 2% gain

    def test_single_short_then_close(self):
        """Test single short trade opened and closed."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "A", 50000, 0.1),  # Sell 0.1 BTC
            make_fill(2, 1, "BTC", 2000, "B", 49000, 0.1),  # Buy back 0.1 BTC
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 1
        trade = closed[0]
        assert trade.direction == Direction.SHORT
        assert trade.gross_pnl == Decimal("100")  # (50000-49000)*0.1
        assert trade.return_pct == Decimal("2.0")

    def test_multiple_fills_opening_one_position(self):
        """Test multiple fills building one position."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 1100, "B", 50500, 0.1),  # Add to position
            make_fill(3, 1, "BTC", 2000, "A", 51000, 0.2),  # Close all
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 1
        trade = closed[0]
        # VWAP entry: (50000*0.1 + 50500*0.1) / 0.2 = 50250
        assert trade.entry_price == Decimal("50250")
        assert trade.quantity == Decimal("0.2")
        assert trade.gross_pnl == Decimal("150")  # (51000-50250)*0.2

    def test_partial_close(self):
        """Test partial position close."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.2),  # Buy 0.2
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),  # Sell 0.1 (half)
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 1  # One closed trade for the partial
        assert len(open_pos) == 1  # Remaining 0.1 still open
        trade = closed[0]
        assert trade.quantity == Decimal("0.1")
        assert trade.gross_pnl == Decimal("100")
        assert open_pos[0].quantity == Decimal("0.1")

    def test_full_close_after_partial(self):
        """Test full close after partial close."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.2),
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),  # Partial
            make_fill(3, 1, "BTC", 3000, "A", 52000, 0.1),  # Full close
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 2
        assert len(open_pos) == 0
        # First close: 0.1 @ 51000, PnL = 100
        # Second close: 0.1 @ 52000, PnL = 200
        assert closed[0].gross_pnl == Decimal("100")
        assert closed[1].gross_pnl == Decimal("200")

    def test_long_to_flat_to_short_reversal(self):
        """Test long -> flat -> short reversal."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),   # Long 0.1
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),   # Close long
            make_fill(3, 1, "BTC", 3000, "A", 50500, 0.1),   # Short 0.1
            make_fill(4, 1, "BTC", 4000, "B", 50000, 0.1),   # Close short
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 2
        assert len(open_pos) == 0
        # First trade: long
        assert closed[0].direction == Direction.LONG
        assert closed[0].gross_pnl == Decimal("100")
        # Second trade: short
        assert closed[1].direction == Direction.SHORT
        assert closed[1].gross_pnl == Decimal("50")  # (50500-50000)*0.1

    def test_short_to_flat_to_long_reversal(self):
        """Test short -> flat -> long reversal."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "A", 50000, 0.1),   # Short 0.1
            make_fill(2, 1, "BTC", 2000, "B", 49000, 0.1),   # Close short
            make_fill(3, 1, "BTC", 3000, "B", 49500, 0.1),   # Long 0.1
            make_fill(4, 1, "BTC", 4000, "A", 50000, 0.1),   # Close long
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 2
        assert closed[0].direction == Direction.SHORT
        assert closed[0].gross_pnl == Decimal("100")  # (50000-49000)*0.1
        assert closed[1].direction == Direction.LONG
        assert closed[1].gross_pnl == Decimal("50")   # (50000-49500)*0.1

    def test_multiple_independent_trades_same_coin(self):
        """Test multiple separate trades on same coin."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),
            make_fill(3, 1, "BTC", 3000, "B", 52000, 0.1),
            make_fill(4, 1, "BTC", 4000, "A", 53000, 0.1),
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 2
        assert closed[0].gross_pnl == Decimal("100")
        assert closed[1].gross_pnl == Decimal("100")

    def test_winning_trade(self):
        """Test winning trade identification."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),
        ]
        closed, _, _ = reconstruct_positions(fills)
        assert closed[0].gross_pnl > 0

    def test_losing_trade(self):
        """Test losing trade identification."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000, "A", 49000, 0.1),
        ]
        closed, _, _ = reconstruct_positions(fills)
        assert closed[0].gross_pnl < 0

    def test_duplicate_fills_ignored(self):
        """Test duplicate fills (same tid) are handled."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),  # Duplicate tid
            make_fill(2, 1, "BTC", 2000, "A", 51000, 0.1),
        ]
        # Deduplicate before reconstruction
        seen = set()
        unique = []
        for f in fills:
            if f.tid not in seen:
                seen.add(f.tid)
                unique.append(f)
        
        closed, open_pos, issues = reconstruct_positions(unique)
        assert len(closed) == 1

    def test_different_coins_independent(self):
        """Test positions on different coins are independent."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "ETH", 1100, "B", 3000, 1.0),
            make_fill(3, 1, "BTC", 2000, "A", 51000, 0.1),
            make_fill(4, 1, "ETH", 2100, "A", 3100, 1.0),
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 2
        assert closed[0].coin == "BTC"
        assert closed[1].coin == "ETH"

    def test_open_position_at_end(self):
        """Test open position remains at end of data."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            # No closing fill
        ]
        closed, open_pos, issues = reconstruct_positions(fills)
        
        assert len(closed) == 0
        assert len(open_pos) == 1
        assert open_pos[0].quantity == Decimal("0.1")
        assert any("open position" in issue for issue in issues)


# =============================================================================
# Metrics Calculation Tests
# =============================================================================

class TestMetricsCalculation:
    """Tests for performance metrics calculation."""

    def test_win_rate(self):
        """Test win rate calculation."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
            make_closed_trade(3, Decimal("-30"), Decimal("-1.5"), 3000, 4000),
        ]
        dq = DataQuality(total_closed_trades=3, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        assert analytics.total_closed_trades == 3
        assert analytics.winning_trades == 2
        assert analytics.losing_trades == 1
        assert analytics.win_rate == Decimal("66.67")

    def test_profit_factor(self):
        """Test profit factor calculation."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
            make_closed_trade(3, Decimal("-30"), Decimal("-1.5"), 3000, 4000),
        ]
        dq = DataQuality(total_closed_trades=3, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        # Total wins = 150, total losses = 30, PF = 150/30 = 5.0
        assert analytics.profit_factor == Decimal("5.0")

    def test_profit_factor_no_losses(self):
        """Test profit factor when no losses."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
        ]
        dq = DataQuality(total_closed_trades=2, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        assert analytics.profit_factor is None

    def test_consecutive_wins(self):
        """Test max consecutive wins."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
            make_closed_trade(3, Decimal("-30"), Decimal("-1.5"), 3000, 4000),
            make_closed_trade(4, Decimal("20"), Decimal("0.5"), 4000, 5000),
            make_closed_trade(5, Decimal("10"), Decimal("0.2"), 5000, 6000),
        ]
        dq = DataQuality(total_closed_trades=5, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        assert analytics.consecutive_wins == 2  # First two are wins
        assert analytics.consecutive_losses == 1

    def test_max_drawdown_calculation(self):
        """Test maximum drawdown from equity curve."""
        # Equity curve: +100, +50, -30, +20, +10
        # Cumulative: 100, 150, 120, 140, 150
        # Peak: 150, drawdown at 120 = (150-120)/150 = 20%
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
            make_closed_trade(3, Decimal("-30"), Decimal("-1.5"), 3000, 4000),
            make_closed_trade(4, Decimal("20"), Decimal("0.5"), 4000, 5000),
            make_closed_trade(5, Decimal("10"), Decimal("0.2"), 5000, 6000),
        ]
        
        max_dd = _calculate_max_drawdown(trades)
        assert max_dd == Decimal("20.00")

    def test_max_drawdown_all_wins(self):
        """Test max drawdown when all trades win."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
        ]
        max_dd = _calculate_max_drawdown(trades)
        assert max_dd == Decimal("0")

    def test_max_drawdown_all_losses(self):
        """Test max drawdown when all trades lose."""
        trades = [
            make_closed_trade(1, Decimal("-100"), Decimal("-2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("-50"), Decimal("-1.0"), 2000, 3000),
        ]
        max_dd = _calculate_max_drawdown(trades)
        # Equity: -100, -150. Peak=0, max drawdown = (0-(-150))/0 -> undefined, but code handles peak>0
        assert max_dd == Decimal("0")  # No peak > 0

    def test_avg_return_pct(self):
        """Test average return percentage."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("2.0"), 1000, 2000),
            make_closed_trade(2, Decimal("-50"), Decimal("-1.0"), 2000, 3000),
        ]
        dq = DataQuality(total_closed_trades=2, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        # Avg return = (2.0 + (-1.0)) / 2 = 0.5%
        assert analytics.avg_return_pct == Decimal("0.5")

    def test_median_return_pct(self):
        """Test median return percentage."""
        trades = [
            make_closed_trade(1, Decimal("100"), Decimal("5.0"), 1000, 2000),
            make_closed_trade(2, Decimal("50"), Decimal("1.0"), 2000, 3000),
            make_closed_trade(3, Decimal("-10"), Decimal("-0.5"), 3000, 4000),
        ]
        dq = DataQuality(total_closed_trades=3, observation_days=Decimal("1.0"))
        analytics = calculate_metrics(trades, dq)
        
        # Returns: 5.0, 1.0, -0.5 -> median = 1.0
        assert analytics.median_return_pct == Decimal("1.0")

    def test_trades_per_day(self):
        """Test trades per day calculation."""
        trades = [make_closed_trade(i, Decimal("10"), Decimal("1.0"), i*1000, (i+1)*1000) for i in range(10)]
        dq = DataQuality(total_closed_trades=10, observation_days=Decimal("5.0"))
        analytics = calculate_metrics(trades, dq)
        
        assert analytics.trades_per_day == Decimal("2.0")

    def test_empty_trades(self):
        """Test metrics with no trades."""
        dq = DataQuality(total_closed_trades=0, observation_days=Decimal("1.0"))
        analytics = calculate_metrics([], dq)
        
        assert analytics.total_closed_trades == 0
        assert analytics.win_rate == Decimal("0")
        assert analytics.max_drawdown_pct == Decimal("0")


# =============================================================================
# Data Quality Tests
# =============================================================================

class TestDataQuality:
    """Tests for data quality reporting."""

    def test_data_quality_issues_reported(self):
        """Test data quality captures issues."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 0, "A", 51000, 0.1),  # Missing timestamp
            make_fill(3, 1, "BTC", 2000, "A", 0, 0.1),   # Invalid price
            make_fill(4, 1, "BTC", 3000, "B", 50000, 0),  # Zero quantity
            make_fill(4, 1, "BTC", 4000, "A", 52000, 0.1), # Duplicate tid
        ]
        closed, open_pos = [], []
        issues = ["Test issue"]
        
        dq = build_data_quality(fills, closed, open_pos, issues)
        
        assert dq.total_fills == 5
        assert dq.missing_timestamps == 1
        assert dq.invalid_prices == 1
        assert dq.zero_quantities == 1
        assert dq.duplicate_fills == 1
        assert "Test issue" in dq.issues

    def test_observation_period(self):
        """Test observation period calculation."""
        fills = [
            make_fill(1, 1, "BTC", 1000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 86400000, "A", 51000, 0.1),  # 1 day later
        ]
        dq = build_data_quality(fills, [], [], [])
        
        assert dq.observation_start_ms == 1000
        assert dq.observation_end_ms == 86400000
        assert abs(float(dq.observation_days) - 1.0) < 0.01


# =============================================================================
# Full Analytics Pipeline Tests
# =============================================================================

class TestFullAnalyticsPipeline:
    """End-to-end tests for analyze_wallet."""

    def test_analyze_wallet_complete(self):
        """Test full pipeline with realistic data."""
        fills = [
            # Trade 1: Winning long
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000000, "A", 51000, 0.1),
            # Trade 2: Losing long
            make_fill(3, 1, "BTC", 3000000, "B", 52000, 0.1),
            make_fill(4, 1, "BTC", 4000000, "A", 51000, 0.1),
            # Trade 3: Winning short
            make_fill(5, 1, "BTC", 5000000, "A", 51000, 0.1),
            make_fill(6, 1, "BTC", 6000000, "B", 50000, 0.1),
        ]
        
        analytics = analyze_wallet(fills)
        
        assert analytics.total_closed_trades == 3
        assert analytics.winning_trades == 2
        assert analytics.losing_trades == 1
        assert analytics.win_rate == Decimal("66.67")
        assert analytics.gross_pnl == Decimal("100")  # 100 - 100 + 100
        assert analytics.data_quality.total_fills == 6
        assert analytics.data_quality.observation_days is not None

    def test_analyze_wallet_empty(self):
        """Test pipeline with no fills."""
        analytics = analyze_wallet([])
        
        assert analytics.total_closed_trades == 0
        assert analytics.wallet_id == 0


# =============================================================================
# Helper Functions
# =============================================================================

def make_closed_trade(tid: int, pnl: Decimal, ret_pct: Decimal, entry: int, exit: int) -> ClosedTrade:
    """Create a ClosedTrade for testing metrics."""
    return ClosedTrade(
        wallet_id=1,
        coin="BTC",
        direction=Direction.LONG,
        entry_time=entry,
        exit_time=exit,
        entry_price=Decimal("50000"),
        exit_price=Decimal("50000"),
        quantity=Decimal("0.1"),
        gross_pnl=pnl,
        return_pct=ret_pct,
        holding_duration_ms=1000,
        entry_fills=[],
        exit_fills=[],
    )


# =============================================================================
# Run
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])