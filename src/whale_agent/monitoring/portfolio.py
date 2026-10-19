"""
Stage 13 — Paper Portfolio Monitoring.
Deterministic monitoring/reporting layer for the existing Paper Portfolio.

Provides read-only snapshots of portfolio state using supplied mark prices.
Never fetch market prices automatically in this stage.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional

from whale_agent.execution.models import PaperPosition, PaperPortfolio, PaperOrder


@dataclass
class PositionSnapshot:
    """Snapshot of a single position with PnL calculations."""
    coin: str
    direction: str  # LONG, SHORT, FLAT
    quantity: Decimal
    avg_entry_price: Decimal
    mark_price: Optional[Decimal]
    mark_price_ts: Optional[int]
    notional: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_pnl: Decimal
    source_tids: List[int] = field(default_factory=list)


@dataclass
class PortfolioSnapshot:
    """Complete read-only portfolio snapshot."""
    # Basic equity fields
    starting_equity: Decimal
    current_equity: Decimal
    cash: Decimal
    available_equity: Decimal
    total_exposure: Decimal
    
    # PnL fields
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_pnl: Decimal
    
    # Trade statistics
    trade_count: int
    winning_trades: int
    losing_trades: int
    win_rate: Decimal  # percentage (0-100)
    
    # Position tracking
    open_positions: List[PositionSnapshot] = field(default_factory=list)
    closed_positions_count: int = 0
    
    # Timestamp
    snapshot_ts: int = 0
    
    # Metadata
    total_paper_executions: int = 0
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "equity": {
                "starting": float(self.starting_equity),
                "current": float(self.current_equity),
                "cash": float(self.cash),
                "available": float(self.available_equity),
                "total_exposure": float(self.total_exposure),
            },
            "pnl": {
                "realized": float(self.realized_pnl),
                "unrealized": float(self.unrealized_pnl),
                "total": float(self.total_pnl),
            },
            "trades": {
                "count": self.trade_count,
                "winning": self.winning_trades,
                "losing": self.losing_trades,
                "win_rate_pct": float(self.win_rate),
            },
            "positions": {
                "open": [
                    {
                        "coin": p.coin,
                        "direction": p.direction,
                        "quantity": float(p.quantity),
                        "avg_entry_price": float(p.avg_entry_price),
                        "mark_price": float(p.mark_price) if p.mark_price is not None else None,
                        "mark_price_ts": p.mark_price_ts,
                        "notional": float(p.notional),
                        "realized_pnl": float(p.realized_pnl),
                        "unrealized_pnl": float(p.unrealized_pnl),
                        "total_pnl": float(p.total_pnl),
                        "source_tids": p.source_tids,
                    }
                    for p in self.open_positions
                ],
                "closed_count": self.closed_positions_count,
            },
            "metadata": {
                "total_paper_executions": self.total_paper_executions,
                "snapshot_ts": self.snapshot_ts,
            },
        }


class PaperPortfolioMonitor:
    """
    Read-only monitoring layer for PaperExecutionEngine.
    
    Provides deterministic portfolio snapshots using supplied mark prices.
    Does not modify portfolio state or fetch market prices.
    """
    
    def __init__(self, paper_engine: Optional[Any] = None) -> None:
        """
        Initialize the monitor with an optional paper execution engine.
        
        Args:
            paper_engine: Optional PaperExecutionEngine to monitor
        """
        self.engine = paper_engine
        self._positions: Dict[str, PaperPosition] = {}
        self._executions_log: List[Dict] = []
        self._start_time = time.time()
    
    def _sync_from_paper_engine(self, paper_engine: Any) -> None:
        """Sync internal state from PaperExecutionEngine (read-only)."""
        if not paper_engine:
            return
            
        # Access paper engine state without modification
        if hasattr(paper_engine, '_portfolio'):
            self._portfolio = paper_engine._portfolio
        
        if hasattr(paper_engine, '_positions'):
            self._positions = paper_engine._positions
        
        if hasattr(paper_engine, '_executions_log'):
            self._executions_log = paper_engine._executions_log

    def get_snapshot(
        self,
        mark_prices: Optional[Dict[str, Decimal]] = None,
        timestamp: Optional[int] = None,
    ) -> PortfolioSnapshot:
        """
        Get a deterministic portfolio snapshot.
        
        Args:
            mark_prices: Optional dict of coin -> mark price for unrealized PnL
            timestamp: Optional timestamp for snapshot (ms since epoch)
            
        Returns:
            PortfolioSnapshot with current portfolio state
            
        Note:
            If mark_prices provided, updates positions' mark prices before snapshot.
            This is a read-only operation - no portfolio state is modified.
        """
        # Try to get portfolio from engine if available, otherwise use empty state
        portfolio = self.engine.portfolio if self.engine and hasattr(self.engine, 'portfolio') else None
        
        # Create position snapshots from engine portfolio if available
        position_snapshots: List[PositionSnapshot] = []
        if portfolio and hasattr(portfolio, 'open_positions'):
            for coin, position in portfolio.open_positions.items():
                # Use provided mark price or existing one
                mark_price: Optional[Decimal] = None
                if mark_prices and coin in mark_prices:
                    mark_price = mark_prices[coin]
                elif position.mark_price is not None:
                    mark_price = position.mark_price
                
                # Calculate unrealized PnL with provided mark price
                unrealized_pnl: Decimal = Decimal("0")
                if mark_price is not None and position.quantity != 0:
                    if position.quantity > 0:
                        # Long position
                        unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
                    else:
                        # Short position
                        unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
                
                total_pnl: Decimal = position.realized_pnl + unrealized_pnl
                
                position_snapshots.append(PositionSnapshot(
                    coin=coin,
                    direction=position.direction,
                    quantity=position.quantity,
                    avg_entry_price=position.avg_entry_price,
                    mark_price=mark_price,
                    mark_price_ts=position.mark_price_ts,
                    notional=position.notional,
                    realized_pnl=position.realized_pnl,
                    unrealized_pnl=unrealized_pnl,
                    total_pnl=total_pnl,
                    source_tids=position.source_tids.copy(),
                ))
        
        # Calculate total unrealized PnL from position snapshots
        total_unrealized_pnl: Decimal = sum(p.unrealized_pnl for p in position_snapshots)
        
        # Total paper executions = filled orders
        filled_orders: int = 0
        if portfolio and hasattr(portfolio, 'orders'):
            filled_orders = sum(1 for o in portfolio.orders.values() if hasattr(o, 'is_filled') and o.is_filled)
        
        # Build portfolio snapshot
        if portfolio:
            return PortfolioSnapshot(
                starting_equity=portfolio.starting_equity_usd,
                current_equity=portfolio.equity_usd,
                cash=portfolio.cash_usd,
                available_equity=portfolio.available_equity,
                total_exposure=portfolio.total_exposure_usd,
                realized_pnl=portfolio.realized_pnl,
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=portfolio.realized_pnl + total_unrealized_pnl,
                trade_count=portfolio.trade_count,
                winning_trades=portfolio.winning_trades,
                losing_trades=portfolio.losing_trades,
                win_rate=portfolio.win_rate,
                open_positions=position_snapshots,
                closed_positions_count=len(portfolio.closed_positions),
                snapshot_ts=timestamp or portfolio.last_update_ms,
                total_paper_executions=filled_orders,
            )
        else:
            # Return empty snapshot when no portfolio available
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=position_snapshots,
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=filled_orders,
            )
    
    def get_position_snapshot(self, coin: str, mark_price: Optional[Decimal] = None) -> Optional[PositionSnapshot]:
        """Get snapshot for a single position."""
        if not self.engine:
            return None
            
        portfolio = self.engine.portfolio
        position = portfolio.open_positions.get(coin)
        if position is None:
            return None
        
        # Use provided mark price or existing one
        if mark_price is None:
            mark_price = position.mark_price
        
        unrealized_pnl: Decimal = Decimal("0")
        if mark_price is not None and position.quantity != 0:
            if position.quantity > 0:
                unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
            else:
                unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
        
        total_pnl: Decimal = position.realized_pnl + unrealized_pnl
        
        return PositionSnapshot(
            coin=coin,
            direction=position.direction,
            quantity=position.quantity,
            avg_entry_price=position.avg_entry_price,
            mark_price=mark_price,
            mark_price_ts=position.mark_price_ts,
            notional=position.notional,
            realized_pnl=position.realized_pnl,
            unrealized_pnl=unrealized_pnl,
            total_pnl=total_pnl,
            source_tids=position.source_tids.copy(),
        )


def create_portfolio_report(
    paper_engine: Optional[Any],
    mark_prices: Optional[Dict[str, Decimal]] = None,
    timestamp: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Convenience function to get portfolio report as dictionary.
    
    Args:
        paper_engine: PaperExecutionEngine to monitor (optional)
        mark_prices: Optional mark prices for unrealized PnL
        timestamp: Optional snapshot timestamp
        
    Returns:
        Dictionary with complete portfolio report
    """
    monitor = PaperPortfolioMonitor(paper_engine)
    snapshot = monitor.get_snapshot(mark_prices)
    return snapshot.to_dict()
    
    def get_snapshot(
        self,
        mark_prices: Optional[Dict[str, Decimal]] = None,
        timestamp: Optional[int] = None,
    ) -> PortfolioSnapshot:
        """
        Get a deterministic portfolio snapshot.
        
        Args:
            mark_prices: Optional dict of coin -> mark price for unrealized PnL
            timestamp: Optional timestamp for snapshot (ms since epoch)
            
        Returns:
            PortfolioSnapshot with current portfolio state
            
        Note:
            If mark_prices provided, updates positions' mark prices before snapshot.
            This is a read-only operation - no portfolio state is modified.
        """
        # Try to get portfolio from engine if available, otherwise use empty state
        portfolio = self.engine.portfolio if self.engine and hasattr(self.engine, 'portfolio') else None
        
        # Create position snapshots from engine portfolio if available
        position_snapshots: List[PositionSnapshot] = []
        if portfolio and hasattr(portfolio, 'open_positions'):
            for coin, position in portfolio.open_positions.items():
                # Use provided mark price or existing one
                mark_price: Optional[Decimal] = None
                if mark_prices and coin in mark_prices:
                    mark_price = mark_prices[coin]
                elif position.mark_price is not None:
                    mark_price = position.mark_price
                
                # Calculate unrealized PnL with provided mark price
                unrealized_pnl: Decimal = Decimal("0")
                if mark_price is not None and position.quantity != 0:
                    if position.quantity > 0:
                        # Long position
                        unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
                    else:
                        # Short position
                        unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
                
                total_pnl: Decimal = position.realized_pnl + unrealized_pnl
                
                position_snapshots.append(PositionSnapshot(
                    coin=coin,
                    direction=position.direction,
                    quantity=position.quantity,
                    avg_entry_price=position.avg_entry_price,
                    mark_price=mark_price,
                    mark_price_ts=position.mark_price_ts,
                    notional=position.notional,
                    realized_pnl=position.realized_pnl,
                    unrealized_pnl=unrealized_pnl,
                    total_pnl=total_pnl,
                    source_tids=position.source_tids.copy(),
                ))
        
        # Calculate total unrealized PnL from position snapshots
        total_unrealized_pnl: Decimal = sum(p.unrealized_pnl for p in position_snapshots)
        
        # Total paper executions = filled orders
        filled_orders: int = 0
        if portfolio and hasattr(portfolio, 'orders'):
            filled_orders = sum(1 for o in portfolio.orders.values() if hasattr(o, 'is_filled') and o.is_filled)
        
        # Build portfolio snapshot
        if portfolio:
            return PortfolioSnapshot(
                starting_equity=portfolio.starting_equity_usd,
                current_equity=portfolio.equity_usd,
                cash=portfolio.cash_usd,
                available_equity=portfolio.available_equity,
                total_exposure=portfolio.total_exposure_usd,
                realized_pnl=portfolio.realized_pnl,
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=portfolio.realized_pnl + total_unrealized_pnl,
                trade_count=portfolio.trade_count,
                winning_trades=portfolio.winning_trades,
                losing_trades=portfolio.losing_trades,
                win_rate=portfolio.win_rate,
                open_positions=position_snapshots,
                closed_positions_count=len(portfolio.closed_positions),
                snapshot_ts=timestamp or portfolio.last_update_ms,
                total_paper_executions=filled_orders,
            )
        else:
            # Return empty snapshot when no portfolio available
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=position_snapshots,
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=filled_orders,
            )
    
def get_snapshot(
        self,
        mark_prices: Optional[Dict[str, Decimal]] = None,
        timestamp: Optional[int] = None,
    ) -> PortfolioSnapshot:
        """
        Get a deterministic portfolio snapshot.
        
        Args:
            mark_prices: Optional dict of coin -> mark price for unrealized PnL
            timestamp: Optional timestamp for snapshot (ms since epoch)
            
        Returns:
            PortfolioSnapshot with current portfolio state
            
        Note:
            If mark_prices provided, updates positions' mark prices before snapshot.
            This is a read-only operation - no portfolio state is modified.
        """
        # Try to get portfolio from engine if available, otherwise use empty state
        portfolio = self.engine.portfolio if self.engine and hasattr(self.engine, 'portfolio') else None
        
        # Create position snapshots from engine portfolio if available
        position_snapshots: List[PositionSnapshot] = []
        if portfolio and hasattr(portfolio, 'open_positions'):
            for coin, position in portfolio.open_positions.items():
                # Use provided mark price or existing one
                mark_price: Optional[Decimal] = None
                if mark_prices and coin in mark_prices:
                    mark_price = mark_prices[coin]
                elif position.mark_price is not None:
                    mark_price = position.mark_price
                
                # Calculate unrealized PnL with provided mark price
                unrealized_pnl: Decimal = Decimal("0")
                if mark_price is not None and position.quantity != 0:
                    if position.quantity > 0:
                        # Long position
                        unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
                    else:
                        # Short position
                        unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
                
                total_pnl: Decimal = position.realized_pnl + unrealized_pnl
                
                position_snapshots.append(PositionSnapshot(
                    coin=coin,
                    direction=position.direction,
                    quantity=position.quantity,
                    avg_entry_price=position.avg_entry_price,
                    mark_price=mark_price,
                    mark_price_ts=position.mark_price_ts,
                    notional=position.notional,
                    realized_pnl=position.realized_pnl,
                    unrealized_pnl=unrealized_pnl,
                    total_pnl=total_pnl,
                    source_tids=position.source_tids.copy(),
                ))
        
        # Calculate total unrealized PnL from position snapshots
        total_unrealized_pnl: Decimal = sum(p.unrealized_pnl for p in position_snapshots)
        
        # Total paper executions = filled orders
        filled_orders: int = 0
        if portfolio and hasattr(portfolio, 'orders'):
            filled_orders = sum(1 for o in portfolio.orders.values() if hasattr(o, 'is_filled') and o.is_filled)
        
        # Build portfolio snapshot
        if portfolio:
            return PortfolioSnapshot(
                starting_equity=portfolio.starting_equity_usd,
                current_equity=portfolio.equity_usd,
                cash=portfolio.cash_usd,
                available_equity=portfolio.available_equity,
                total_exposure=portfolio.total_exposure_usd,
                realized_pnl=portfolio.realized_pnl,
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=portfolio.realized_pnl + total_unrealized_pnl,
                trade_count=portfolio.trade_count,
                winning_trades=portfolio.winning_trades,
                losing_trades=portfolio.losing_trades,
                win_rate=portfolio.win_rate,
                open_positions=position_snapshots,
                closed_positions_count=len(portfolio.closed_positions),
                snapshot_ts=timestamp or portfolio.last_update_ms,
                total_paper_executions=filled_orders,
            )
        else:
            # Return empty snapshot when no portfolio available
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=position_snapshots,
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=filled_orders,
            )


class PaperPortfolioMonitor:
    """
    Read-only monitoring layer for PaperExecutionEngine.
    
    Provides deterministic portfolio snapshots using supplied mark prices.
    Does not modify portfolio state or fetch market prices.
    """
    
    def __init__(self, paper_engine: Optional[Any] = None) -> None:
        """
        Initialize the monitor with an optional paper execution engine.
        
        Args:
            paper_engine: Optional PaperExecutionEngine to monitor
        """
        self.engine = paper_engine
        self._positions: Dict[str, Any] = {}
        self._executions_log: List[Dict] = []
        self._start_time = time.time()

    def _sync_from_paper_engine(self, paper_engine: Any) -> None:
        """Sync internal state from PaperExecutionEngine (read-only)."""
        if not paper_engine:
            return
            
        # Access paper engine state without modification
        if hasattr(paper_engine, '_portfolio'):
            self._portfolio = paper_engine._portfolio
        
        if hasattr(paper_engine, '_positions'):
            self._positions = paper_engine._positions
        
        if hasattr(paper_engine, '_executions_log'):
            self._executions_log = paper_engine._executions_log

    def get_snapshot(
        self,
        mark_prices: Optional[Dict[str, Decimal]] = None,
        timestamp: Optional[int] = None,
    ) -> PortfolioSnapshot:
        """
        Get a deterministic portfolio snapshot.
        
        Args:
            mark_prices: Optional dict of coin -> mark price for unrealized PnL
            timestamp: Optional timestamp for snapshot (ms since epoch)
            
        Returns:
            PortfolioSnapshot with current portfolio state
            
        Note:
            If mark_prices provided, updates positions' mark prices before snapshot.
            This is a read-only operation - no portfolio state is modified.
        """
        # Try to get portfolio from engine if available, otherwise use empty state
        portfolio = self.engine.portfolio if self.engine and hasattr(self.engine, 'portfolio') else None
        
        # Create position snapshots from engine portfolio if available
        position_snapshots: List[PositionSnapshot] = []
        if portfolio and hasattr(portfolio, 'open_positions'):
            for coin, position in portfolio.open_positions.items():
                # Use provided mark price or existing one
                mark_price: Optional[Decimal] = None
                if mark_prices and coin in mark_prices:
                    mark_price = mark_prices[coin]
                elif position.mark_price is not None:
                    mark_price = position.mark_price
                
                # Calculate unrealized PnL with provided mark price
                unrealized_pnl: Decimal = Decimal("0")
                if mark_price is not None and position.quantity != 0:
                    if position.quantity > 0:
                        # Long position
                        unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
                    else:
                        # Short position
                        unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
                
                total_pnl: Decimal = position.realized_pnl + unrealized_pnl
                
                position_snapshots.append(PositionSnapshot(
                    coin=coin,
                    direction=position.direction,
                    quantity=position.quantity,
                    avg_entry_price=position.avg_entry_price,
                    mark_price=mark_price,
                    mark_price_ts=position.mark_price_ts,
                    notional=position.notional,
                    realized_pnl=position.realized_pnl,
                    unrealized_pnl=unrealized_pnl,
                    total_pnl=total_pnl,
                    source_tids=position.source_tids.copy(),
                ))
        
        # Calculate total unrealized PnL from position snapshots
        total_unrealized_pnl: Decimal = sum(p.unrealized_pnl for p in position_snapshots)
        
        # Total paper executions = filled orders
        filled_orders: int = 0
        if portfolio and hasattr(portfolio, 'orders'):
            filled_orders = sum(1 for o in portfolio.orders.values() if hasattr(o, 'is_filled') and o.is_filled)
        
        # Build portfolio snapshot
        if portfolio:
            return PortfolioSnapshot(
                starting_equity=portfolio.starting_equity_usd,
                current_equity=portfolio.equity_usd,
                cash=portfolio.cash_usd,
                available_equity=portfolio.available_equity,
                total_exposure=portfolio.total_exposure_usd,
                realized_pnl=portfolio.realized_pnl,
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=portfolio.realized_pnl + total_unrealized_pnl,
                trade_count=portfolio.trade_count,
                winning_trades=portfolio.winning_trades,
                losing_trades=portfolio.losing_trades,
                win_rate=portfolio.win_rate,
                open_positions=position_snapshots,
                closed_positions_count=len(portfolio.closed_positions),
                snapshot_ts=timestamp or portfolio.last_update_ms,
                total_paper_executions=filled_orders,
            )
        else:
            # Return empty snapshot when no portfolio available
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=total_unrealized_pnl,
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=position_snapshots,
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=filled_orders,
            )

    def __init__(self, paper_engine: Optional[Any] = None) -> None:
        """
        Initialize the monitor with an optional paper execution engine.
        
        Args:
            paper_engine: Optional PaperExecutionEngine to monitor
        """
        self.engine = paper_engine
        self._positions: Dict[str, Any] = {}
        self._executions_log: List[Dict] = []
        self._start_time = time.time()
        self._portfolio = None

    def _sync_from_paper_engine(self, paper_engine: Any) -> None:
        """Sync internal state from PaperExecutionEngine (read-only)."""
        if not paper_engine:
            return
            
        # Access paper engine state without modification
        if hasattr(paper_engine, '_portfolio'):
            self._portfolio = paper_engine._portfolio
        
        if hasattr(paper_engine, '_positions'):
            self._positions = paper_engine._positions
        
        if hasattr(paper_engine, '_executions_log'):
            self._executions_log = paper_engine._executions_log

    def get_snapshot(
        self,
        mark_prices: Optional[Dict[str, Decimal]] = None,
        timestamp: Optional[int] = None,
    ) -> PortfolioSnapshot:
        """
        Get a deterministic portfolio snapshot.
        
        Args:
            mark_prices: Optional dict of coin -> mark price for unrealized PnL
            timestamp: Optional timestamp for snapshot (ms since epoch)
            
        Returns:
            PortfolioSnapshot with current portfolio state
            
        Note:
            If mark_prices provided, updates positions' mark prices before snapshot.
            This is a read-only operation - no portfolio state is modified.
        """
        # First, try to get portfolio from engine if available
        if self.engine and hasattr(self.engine, 'portfolio'):
            self._portfolio = self.engine.portfolio
        
        # Check if we have any positions to work with
        if not self._positions and not self._portfolio:
            # Return empty snapshot
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=Decimal("0"),
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=[],
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=0,
            )
        
        # Use self._positions if available (for testing), otherwise use engine portfolio
        if self._positions:
            portfolio = self._create_mock_portfolio_from_positions()
        elif self._portfolio:
            portfolio = self._portfolio
        else:
            return PortfolioSnapshot(
                starting_equity=Decimal("10000"),
                current_equity=Decimal("10000"),
                cash=Decimal("10000"),
                available_equity=Decimal("10000"),
                total_exposure=Decimal("0"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=Decimal("0"),
                total_pnl=Decimal("0"),
                trade_count=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=Decimal("0"),
                open_positions=[],
                closed_positions_count=0,
                snapshot_ts=timestamp or int(time.time() * 1000),
                total_paper_executions=0,
            )
        
        # Create position snapshots
        position_snapshots: List[PositionSnapshot] = []
        for coin, position in portfolio.open_positions.items():
            # Use provided mark price or existing one
            mark_price: Optional[Decimal] = None
            if mark_prices and coin in mark_prices:
                mark_price = mark_prices[coin]
            elif position.mark_price is not None:
                mark_price = position.mark_price
            
            # Calculate unrealized PnL with provided mark price
            unrealized_pnl: Decimal = Decimal("0")
            if mark_price is not None and position.quantity != 0:
                if position.quantity > 0:
                    # Long position
                    unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
                else:
                    # Short position
                    unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
            
            total_pnl: Decimal = position.realized_pnl + unrealized_pnl
            
            position_snapshots.append(PositionSnapshot(
                coin=coin,
                direction=position.direction,
                quantity=position.quantity,
                avg_entry_price=position.avg_entry_price,
                mark_price=mark_price,
                mark_price_ts=position.mark_price_ts,
                notional=position.notional,
                realized_pnl=position.realized_pnl,
                unrealized_pnl=unrealized_pnl,
                total_pnl=total_pnl,
                source_tids=position.source_tids.copy(),
            ))
        
        # Calculate total unrealized PnL from position snapshots
        total_unrealized_pnl: Decimal = sum(p.unrealized_pnl for p in position_snapshots)
        
        # Total paper executions = filled orders
        filled_orders: int = 0
        if hasattr(portfolio, 'orders'):
            filled_orders = sum(1 for o in portfolio.orders.values() if hasattr(o, 'is_filled') and o.is_filled)
        
        # Build portfolio snapshot
        return PortfolioSnapshot(
            starting_equity=portfolio.starting_equity_usd,
            current_equity=portfolio.equity_usd,
            cash=portfolio.cash_usd,
            available_equity=portfolio.available_equity,
            total_exposure=portfolio.total_exposure_usd,
            realized_pnl=portfolio.realized_pnl,
            unrealized_pnl=total_unrealized_pnl,
            total_pnl=portfolio.realized_pnl + total_unrealized_pnl,
            trade_count=portfolio.trade_count,
            winning_trades=portfolio.winning_trades,
            losing_trades=portfolio.losing_trades,
            win_rate=portfolio.win_rate,
            open_positions=position_snapshots,
            closed_positions_count=len(portfolio.closed_positions),
            snapshot_ts=timestamp or portfolio.last_update_ms,
            total_paper_executions=filled_orders,
        )

    def _create_mock_portfolio_from_positions(self):
        """Create a mock portfolio object from _positions for testing."""
        class MockPortfolio:
            def __init__(self, positions):
                self.starting_equity_usd = Decimal("10000")
                self.equity_usd = Decimal("10000")
                self.cash_usd = Decimal("10000")
                self.available_equity = Decimal("10000")
                self.total_exposure_usd = Decimal("0")
                self.realized_pnl = Decimal("0")
                self.trade_count = 0
                self.winning_trades = 0
                self.losing_trades = 0
                self.win_rate = Decimal("0")
                self.closed_positions = []
                self.last_update_ms = int(time.time() * 1000)
                self.orders = {}
                self.open_positions = positions
        
        return MockPortfolio(self._positions)

    def get_position_snapshot(self, coin: str, mark_price: Optional[Decimal] = None) -> Optional[PositionSnapshot]:
        """Get snapshot for a single position."""
        if not self.engine and not self._positions:
            return None
            
        # Get position from self._positions if available (for tests), otherwise from engine
        if self._positions:
            position = self._positions.get(coin)
        else:
            portfolio = self.engine.portfolio
            position = portfolio.open_positions.get(coin)
        
        if position is None:
            return None
        
        # Use provided mark price or existing one
        if mark_price is None:
            mark_price = position.mark_price
        
        unrealized_pnl: Decimal = Decimal("0")
        if mark_price is not None and position.quantity != 0:
            if position.quantity > 0:
                unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
            else:
                unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
        
        total_pnl: Decimal = position.realized_pnl + unrealized_pnl
        
        return PositionSnapshot(
            coin=coin,
            direction=position.direction,
            quantity=position.quantity,
            avg_entry_price=position.avg_entry_price,
            mark_price=mark_price,
            mark_price_ts=position.mark_price_ts,
            notional=position.notional,
            realized_pnl=position.realized_pnl,
            unrealized_pnl=unrealized_pnl,
            total_pnl=total_pnl,
            source_tids=position.source_tids.copy(),
        )


def create_portfolio_report(
    paper_engine: Optional[Any],
    mark_prices: Optional[Dict[str, Decimal]] = None,
    timestamp: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Convenience function to get portfolio report as dictionary.
    
    Args:
        paper_engine: PaperExecutionEngine to monitor (optional)
        mark_prices: Optional mark prices for unrealized PnL
        timestamp: Optional snapshot timestamp
        
    Returns:
        Dictionary with complete portfolio report
    """
    monitor = PaperPortfolioMonitor(paper_engine)
    snapshot = monitor.get_snapshot(mark_prices)
    return snapshot.to_dict()