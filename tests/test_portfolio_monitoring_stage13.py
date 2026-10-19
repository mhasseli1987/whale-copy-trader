"""
Stage 13 — Paper Portfolio Monitoring tests.
Focused tests for deterministic portfolio monitoring functionality.
All tests use mocks - no real portfolio modifications.
"""
from __future__ import annotations

import time
from decimal import Decimal
from unittest.mock import MagicMock
import pytest
from pathlib import Path
import sys

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.monitoring.portfolio import (
    PaperPortfolioMonitor,
    PortfolioSnapshot,
    PositionSnapshot,
    create_portfolio_report,
)


class TestPaperPortfolioMonitor:
    """Tests for PaperPortfolioMonitor class."""

    def test_monitor_initialization(self):
        """Test PaperPortfolioMonitor initializes correctly."""
        monitor = PaperPortfolioMonitor()
        
        assert monitor._positions == {}
        assert monitor._executions_log == []
        assert monitor._start_time > 0

    def test_sync_from_paper_engine(self):
        """Test _sync_from_paper_engine updates monitor state."""
        monitor = PaperPortfolioMonitor()
        mock_engine = MagicMock()
        mock_engine._portfolio = MagicMock()
        mock_engine._positions = {"BTC": MagicMock()}
        mock_engine._executions_log = [{"tid": 123}]
        
        monitor._sync_from_paper_engine(mock_engine)
        
        assert monitor._portfolio is mock_engine._portfolio
        assert monitor._positions == mock_engine._positions
        assert monitor._executions_log == mock_engine._executions_log

    def test_get_snapshot_with_mock_positions(self):
        """Test get_snapshot with mock position data."""
        monitor = PaperPortfolioMonitor()
        mock_position = MagicMock()
        mock_position.coin = "BTC"
        mock_position.direction = "LONG"
        mock_position.quantity = Decimal("1.5")
        mock_position.avg_entry_price = Decimal("45000")
        mock_position.mark_price = Decimal("47500")
        mock_position.mark_price_ts = 1000000
        mock_position.notional = Decimal("67500")
        mock_position.realized_pnl = Decimal("2500")
        mock_position.source_tids = [123]
        
        monitor._positions = {"BTC": mock_position}
        
        snapshot = monitor.get_snapshot()
        
        assert isinstance(snapshot, PortfolioSnapshot)
        assert snapshot.starting_equity == Decimal("10000")
        assert snapshot.current_equity == Decimal("10000")
        assert snapshot.cash == Decimal("10000")
        assert snapshot.total_paper_executions == 0
        assert len(snapshot.open_positions) == 1
        
        pos_snapshot = snapshot.open_positions[0]
        assert isinstance(pos_snapshot, PositionSnapshot)
        assert pos_snapshot.coin == "BTC"
        assert pos_snapshot.direction == "LONG"
        assert pos_snapshot.quantity == Decimal("1.5")
        assert pos_snapshot.avg_entry_price == Decimal("45000")
        assert pos_snapshot.mark_price == Decimal("47500")

    def test_snapshot_with_mark_prices(self):
        """Test get_snapshot with supplied mark prices."""
        monitor = PaperPortfolioMonitor()
        mock_position = MagicMock()
        mock_position.coin = "ETH"
        mock_position.direction = "SHORT"
        mock_position.quantity = Decimal("-2.0")
        mock_position.avg_entry_price = Decimal("3000")
        mock_position.mark_price = None  # Will use supplied price
        mock_position.mark_price_ts = None
        mock_position.notional = Decimal("6000")
        mock_position.realized_pnl = Decimal("-500")
        mock_position.source_tids = [456]
        
        monitor._positions = {"ETH": mock_position}
        mark_prices = {"ETH": Decimal("3200")}
        
        snapshot = monitor.get_snapshot(mark_prices)
        
        pos_snapshot = snapshot.open_positions[0]
        assert pos_snapshot.mark_price == Decimal("3200")
        assert pos_snapshot.unrealized_pnl == Decimal("-400")  # (3000 - 3200) * 2

    def test_empty_portfolio_snapshot(self):
        """Test snapshot with no positions (empty portfolio)."""
        monitor = PaperPortfolioMonitor()
        snapshot = monitor.get_snapshot()
        
        assert isinstance(snapshot, PortfolioSnapshot)
        assert snapshot.starting_equity == Decimal("10000")
        assert snapshot.current_equity == Decimal("10000")
        assert snapshot.cash == Decimal("10000")
        assert snapshot.total_paper_executions == 0
        assert len(snapshot.open_positions) == 0

    def test_snapshot_decimal_precision(self):
        """Test that snapshot maintains decimal precision."""
        monitor = PaperPortfolioMonitor()
        mock_position = MagicMock()
        mock_position.coin = "BTC"
        mock_position.direction = "LONG"
        mock_position.quantity = Decimal("1.234567")
        mock_position.avg_entry_price = Decimal("45000.123456")
        mock_position.mark_price = Decimal("47500.987654")
        mock_position.mark_price_ts = 1000000
        mock_position.notional = Decimal("55557.123456")
        mock_position.realized_pnl = Decimal("2500.987654")
        mock_position.source_tids = [123]
        
        monitor._positions = {"BTC": mock_position}
        
        snapshot = monitor.get_snapshot()
        pos_snapshot = snapshot.open_positions[0]
        
        assert pos_snapshot.quantity == Decimal("1.234567")
        assert pos_snapshot.avg_entry_price == Decimal("45000.123456")
        assert pos_snapshot.mark_price == Decimal("47500.987654")

    def test_snapshot_read_only_behavior(self):
        """Test that snapshot is read-only - doesn't modify portfolio state."""
        monitor = PaperPortfolioMonitor()
        mock_position = MagicMock()
        mock_position.coin = "BTC"
        mock_position.direction = "LONG"
        mock_position.quantity = Decimal("1.0")
        mock_position.avg_entry_price = Decimal("45000")
        mock_position.mark_price = Decimal("47500")
        mock_position.mark_price_ts = 1000000
        mock_position.notional = Decimal("45000")
        mock_position.realized_pnl = Decimal("0")
        mock_position.source_tids = [123]
        
        monitor._positions = {"BTC": mock_position}
        
        # This should be read-only - no modification
        snapshot = monitor.get_snapshot()
        
        # Original position should not be modified
        assert mock_position.quantity == Decimal("1.0")
        assert mock_position.mark_price == Decimal("47500")

    def test_create_portfolio_report(self):
        """Test create_portfolio_report convenience function."""
        mock_engine = MagicMock()
        mock_position = MagicMock()
        mock_position.coin = "BTC"
        mock_position.direction = "LONG"
        mock_position.quantity = Decimal("1.0")
        mock_position.avg_entry_price = Decimal("45000")
        mock_position.mark_price = Decimal("47500")
        mock_position.mark_price_ts = 1000000
        mock_position.notional = Decimal("45000")
        mock_position.realized_pnl = Decimal("0")
        mock_position.source_tids = [123]
        
        mock_engine.portfolio = MagicMock()
        mock_engine.portfolio.open_positions = {"BTC": mock_position}
        mock_engine.portfolio.starting_equity_usd = Decimal("10000")
        mock_engine.portfolio.equity_usd = Decimal("10000")
        mock_engine.portfolio.cash_usd = Decimal("10000")
        mock_engine.portfolio.available_equity = Decimal("10000")
        mock_engine.portfolio.total_exposure_usd = Decimal("0")
        mock_engine.portfolio.realized_pnl = Decimal("0")
        mock_engine.portfolio.trade_count = 0
        mock_engine.portfolio.winning_trades = 0
        mock_engine.portfolio.losing_trades = 0
        mock_engine.portfolio.win_rate = Decimal("0")
        mock_engine.portfolio.closed_positions = []
        mock_engine.portfolio.last_update_ms = 1000000
        mock_engine.portfolio.orders = {}
        
        report = create_portfolio_report(mock_engine)
        
        assert isinstance(report, dict)
        assert "equity" in report
        assert "pnl" in report
        assert "trades" in report
        assert "positions" in report
        assert "metadata" in report
        
        assert report["equity"]["starting"] == 10000.0
        assert report["positions"]["open"][0]["coin"] == "BTC"

    def test_snapshot_includes_all_required_fields(self):
        """Test that snapshot includes all Stage 13 required fields."""
        monitor = PaperPortfolioMonitor()
        snapshot = monitor.get_snapshot()
        
        # Required equity fields
        assert hasattr(snapshot, 'starting_equity')
        assert hasattr(snapshot, 'current_equity')
        assert hasattr(snapshot, 'cash')
        assert hasattr(snapshot, 'available_equity')
        assert hasattr(snapshot, 'total_exposure')
        
        # Required PnL fields
        assert hasattr(snapshot, 'realized_pnl')
        assert hasattr(snapshot, 'unrealized_pnl')
        assert hasattr(snapshot, 'total_pnl')
        
        # Required trade statistics
        assert hasattr(snapshot, 'trade_count')
        assert hasattr(snapshot, 'winning_trades')
        assert hasattr(snapshot, 'losing_trades')
        assert hasattr(snapshot, 'win_rate')
        
        # Required position fields
        assert hasattr(snapshot, 'open_positions')
        assert hasattr(snapshot, 'closed_positions_count')
        
        # Required metadata
        assert hasattr(snapshot, 'total_paper_executions')
        assert hasattr(snapshot, 'snapshot_ts')


class TestPortfolioSnapshotDataClass:
    """Tests for PortfolioSnapshot dataclass."""

    def test_portfolio_snapshot_creation(self):
        """Test creating PortfolioSnapshot with all fields."""
        snapshot = PortfolioSnapshot(
            starting_equity=Decimal("10000"),
            current_equity=Decimal("10500"),
            cash=Decimal("10000"),
            available_equity=Decimal("9500"),
            total_exposure=Decimal("500"),
            realized_pnl=Decimal("500"),
            unrealized_pnl=Decimal("0"),
            total_pnl=Decimal("500"),
            trade_count=10,
            winning_trades=7,
            losing_trades=3,
            win_rate=Decimal("70.0"),
            snapshot_ts=1000000,
            total_paper_executions=15,
        )
        
        assert snapshot.starting_equity == Decimal("10000")
        assert snapshot.current_equity == Decimal("10500")
        assert snapshot.realized_pnl == Decimal("500")
        assert snapshot.win_rate == Decimal("70.0")

    def test_position_snapshot_creation(self):
        """Test creating PositionSnapshot with all fields."""
        pos_snapshot = PositionSnapshot(
            coin="BTC",
            direction="LONG",
            quantity=Decimal("1.5"),
            avg_entry_price=Decimal("45000"),
            mark_price=Decimal("47500"),
            mark_price_ts=1000000,
            notional=Decimal("67500"),
            realized_pnl=Decimal("2500"),
            unrealized_pnl=Decimal("3750"),
            total_pnl=Decimal("6250"),
            source_tids=[123, 456],
        )
        
        assert pos_snapshot.coin == "BTC"
        assert pos_snapshot.direction == "LONG"
        assert pos_snapshot.quantity == Decimal("1.5")
        assert pos_snapshot.avg_entry_price == Decimal("45000")
        assert pos_snapshot.mark_price == Decimal("47500")
        assert pos_snapshot.realized_pnl == Decimal("2500")
        assert pos_snapshot.unrealized_pnl == Decimal("3750")
        assert pos_snapshot.total_pnl == Decimal("6250")
        assert pos_snapshot.source_tids == [123, 456]


class TestStage13DeterministicBehavior:
    """Tests for deterministic Stage 13 behavior."""

    def test_deterministic_snapshot_same_input(self):
        """Test that same input produces same snapshot (deterministic)."""
        monitor1 = PaperPortfolioMonitor()
        monitor2 = PaperPortfolioMonitor()
        
        mock_position = MagicMock()
        mock_position.coin = "BTC"
        mock_position.direction = "LONG"
        mock_position.quantity = Decimal("1.0")
        mock_position.avg_entry_price = Decimal("45000")
        mock_position.mark_price = Decimal("47500")
        mock_position.mark_price_ts = 1000000
        mock_position.notional = Decimal("45000")
        mock_position.realized_pnl = Decimal("0")
        mock_position.source_tids = [123]
        
        monitor1._positions = {"BTC": mock_position}
        monitor2._positions = {"BTC": mock_position}
        
        snapshot1 = monitor1.get_snapshot()
        snapshot2 = monitor2.get_snapshot()
        
        # Should produce identical snapshots
        assert snapshot1.starting_equity == snapshot2.starting_equity
        assert snapshot1.current_equity == snapshot2.current_equity
        assert snapshot1.open_positions[0].quantity == snapshot2.open_positions[0].quantity
        assert snapshot1.open_positions[0].mark_price == snapshot2.open_positions[0].mark_price

    def test_deterministic_snapshot_with_mark_prices(self):
        """Test that mark prices don't affect determinism."""
        monitor1 = PaperPortfolioMonitor()
        monitor2 = PaperPortfolioMonitor()
        
        mock_position = MagicMock()
        mock_position.coin = "ETH"
        mock_position.direction = "SHORT"
        mock_position.quantity = Decimal("-2.0")
        mock_position.avg_entry_price = Decimal("3000")
        mock_position.mark_price = None
        mock_position.mark_price_ts = None
        mock_position.notional = Decimal("6000")
        mock_position.realized_pnl = Decimal("0")
        mock_position.source_tids = [456]
        
        monitor1._positions = {"ETH": mock_position}
        monitor2._positions = {"ETH": mock_position}
        
        mark_prices1 = {"ETH": Decimal("3200")}
        mark_prices2 = {"ETH": Decimal("3200")}
        
        snapshot1 = monitor1.get_snapshot(mark_prices1)
        snapshot2 = monitor2.get_snapshot(mark_prices2)
        
        # Should produce identical snapshots
        assert snapshot1.open_positions[0].mark_price == snapshot2.open_positions[0].mark_price
        assert snapshot1.open_positions[0].unrealized_pnl == snapshot2.open_positions[0].unrealized_pnl


if __name__ == "__main__":
    pytest.main([__file__, "-v"])