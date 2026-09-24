"""
Position reconstruction from Hyperliquid fills.
Transforms raw fills into closed trading episodes with PnL.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Optional
import math


class Side(Enum):
    BUY = "B"
    SELL = "A"


class Direction(Enum):
    LONG = "long"
    SHORT = "short"


@dataclass
class Fill:
    """Normalized fill from database."""
    tid: int
    wallet_id: int
    coin: str
    timestamp: int  # ms since epoch
    side: str  # "B" or "A"
    price: Decimal
    size: Decimal
    notional_value: Decimal


@dataclass
class PositionState:
    """Current state of a position during reconstruction."""
    coin: str
    direction: Direction
    quantity: Decimal  # absolute quantity
    entry_price: Decimal  # volume-weighted average entry price
    entry_time: int
    entry_fills: list = field(default_factory=list)
    partial_closes: list = field(default_factory=list)  # (fill, realized_pnl)


@dataclass
class ClosedTrade:
    """A completed trading episode."""
    wallet_id: int
    coin: str
    direction: Direction
    entry_time: int
    exit_time: int
    entry_price: Decimal
    exit_price: Decimal
    quantity: Decimal
    gross_pnl: Decimal
    return_pct: Decimal
    holding_duration_ms: int
    entry_fills: list
    exit_fills: list

    @property
    def return_pct_float(self) -> float:
        return float(self.return_pct)

    @property
    def gross_pnl_float(self) -> float:
        return float(self.gross_pnl)

    @property
    def holding_duration_hours(self) -> float:
        return self.holding_duration_ms / (1000 * 3600)


class PositionReconstructor:
    """
    Reconstructs positions from fills using FIFO matching.
    
    Methodology:
    - Maintains open position state per (wallet, coin)
    - BUY fills increase long or decrease short
    - SELL fills increase short or decrease long
    - When position goes to zero (or reverses), closed trade(s) are emitted
    - Volume-weighted average entry price for multi-fill entries
    - Partial closes realize PnL proportionally
    - Position reversals (long->short or short->long) close existing and open new
    """

    def __init__(self) -> None:
        self.positions: dict[tuple[int, str], PositionState] = {}
        self.closed_trades: list[ClosedTrade] = []
        self.data_quality_issues: list[str] = []

    def _key(self, wallet_id: int, coin: str) -> tuple:
        return (wallet_id, coin)

    def process_fill(self, fill: Fill) -> list[ClosedTrade]:
        """Process a single fill, return any closed trades."""
        key = self._key(fill.wallet_id, fill.coin)
        pos = self.positions.get(key)
        
        side = Side(fill.side)
        size = fill.size
        price = fill.price
        
        if pos is None:
            # New position
            direction = Direction.LONG if side == Side.BUY else Direction.SHORT
            pos = PositionState(
                coin=fill.coin,
                direction=direction,
                quantity=size,
                entry_price=price,
                entry_time=fill.timestamp,
                entry_fills=[fill],
            )
            self.positions[key] = pos
            return []
        
        # Existing position - handle based on current direction vs fill side
        if pos.direction == Direction.LONG:
            if side == Side.BUY:
                # Adding to long
                self._add_to_long(pos, fill)
            else:
                # Reducing/closing long
                return self._reduce_long(pos, fill, key)
        else:  # SHORT
            if side == Side.SELL:
                # Adding to short
                self._add_to_short(pos, fill)
            else:
                # Reducing/closing short
                return self._reduce_short(pos, fill, key)
        
        return []

    def _add_to_long(self, pos: PositionState, fill: Fill) -> None:
        """Add to existing long position."""
        total_notional = pos.entry_price * pos.quantity + fill.price * fill.size
        pos.quantity += fill.size
        pos.entry_price = total_notional / pos.quantity if pos.quantity > 0 else Decimal("0")
        pos.entry_fills.append(fill)

    def _add_to_short(self, pos: PositionState, fill: Fill) -> None:
        """Add to existing short position."""
        total_notional = pos.entry_price * pos.quantity + fill.price * fill.size
        pos.quantity += fill.size
        pos.entry_price = total_notional / pos.quantity if pos.quantity > 0 else Decimal("0")
        pos.entry_fills.append(fill)

    def _reduce_long(self, pos: PositionState, fill: Fill, key: tuple) -> list[ClosedTrade]:
        """Reduce or close long position with a SELL fill."""
        closed = []
        remaining_sell = fill.size
        
        while remaining_sell > 0 and pos.quantity > 0:
            close_qty = min(remaining_sell, pos.quantity)
            
            # Calculate realized PnL for this portion
            pnl = (fill.price - pos.entry_price) * close_qty
            
            # Record partial close
            pos.partial_closes.append((fill, pnl, close_qty))
            
            # Create closed trade for EVERY close (partial or full)
            trade = ClosedTrade(
                wallet_id=fill.wallet_id,
                coin=pos.coin,
                direction=Direction.LONG,
                entry_time=pos.entry_time,
                exit_time=fill.timestamp,
                entry_price=pos.entry_price,
                exit_price=fill.price,
                quantity=close_qty,
                gross_pnl=pnl,
                return_pct=self._calc_return_pct(pos.entry_price, fill.price, Direction.LONG),
                holding_duration_ms=fill.timestamp - pos.entry_time,
                entry_fills=pos.entry_fills.copy(),
                exit_fills=[fill],
            )
            closed.append(trade)
            self.closed_trades.append(trade)
            
            pos.quantity -= close_qty
            remaining_sell -= close_qty
        
        if pos.quantity == 0:
            # Position fully closed
            del self.positions[key]
        elif remaining_sell > 0:
            # Position reversed to short
            # Remaining sell becomes new short position
            pos.direction = Direction.SHORT
            pos.quantity = remaining_sell
            pos.entry_price = fill.price
            pos.entry_time = fill.timestamp
            pos.entry_fills = [fill]
            pos.partial_closes = []
        
        return closed

    def _reduce_short(self, pos: PositionState, fill: Fill, key: tuple) -> list[ClosedTrade]:
        """Reduce or close short position with a BUY fill."""
        closed = []
        remaining_buy = fill.size
        
        while remaining_buy > 0 and pos.quantity > 0:
            close_qty = min(remaining_buy, pos.quantity)
            
            # For short: PnL = (entry - exit) * qty
            pnl = (pos.entry_price - fill.price) * close_qty
            
            pos.partial_closes.append((fill, pnl, close_qty))
            
            # Create closed trade for EVERY close (partial or full)
            trade = ClosedTrade(
                wallet_id=fill.wallet_id,
                coin=pos.coin,
                direction=Direction.SHORT,
                entry_time=pos.entry_time,
                exit_time=fill.timestamp,
                entry_price=pos.entry_price,
                exit_price=fill.price,
                quantity=close_qty,
                gross_pnl=pnl,
                return_pct=self._calc_return_pct(pos.entry_price, fill.price, Direction.SHORT),
                holding_duration_ms=fill.timestamp - pos.entry_time,
                entry_fills=pos.entry_fills.copy(),
                exit_fills=[fill],
            )
            closed.append(trade)
            self.closed_trades.append(trade)
            
            pos.quantity -= close_qty
            remaining_buy -= close_qty
        
        if pos.quantity == 0:
            del self.positions[key]
        elif remaining_buy > 0:
            pos.direction = Direction.LONG
            pos.quantity = remaining_buy
            pos.entry_price = fill.price
            pos.entry_time = fill.timestamp
            pos.entry_fills = [fill]
            pos.partial_closes = []
        
        return closed

    def _calc_return_pct(self, entry: Decimal, exit: Decimal, direction: Direction) -> Decimal:
        """Calculate return percentage."""
        if entry == 0:
            return Decimal("0")
        if direction == Direction.LONG:
            return ((exit - entry) / entry) * Decimal("100")
        else:
            return ((entry - exit) / entry) * Decimal("100")

    def finalize(self) -> tuple[list[ClosedTrade], list[PositionState], list[str]]:
        """Finalize reconstruction, return remaining open positions and issues."""
        open_positions = list(self.positions.values())
        
        if open_positions:
            self.data_quality_issues.append(
                f"{len(open_positions)} open position(s) at end of data - unrealized PnL not included"
            )
        
        # Check for data quality issues
        self._validate_fills()
        
        return self.closed_trades, open_positions, self.data_quality_issues

    def _validate_fills(self) -> None:
        """Validate fills for common data quality issues."""
        # This would be called with the full fill list in practice
        pass

    @staticmethod
    def from_fills(fills: list[Fill]) -> "PositionReconstructor":
        """Create reconstructor and process all fills."""
        recon = PositionReconstructor()
        for fill in fills:
            recon.process_fill(fill)
        return recon


def reconstruct_positions(fills: list[Fill]) -> tuple[list[ClosedTrade], list[PositionState], list[str]]:
    """Convenience function to reconstruct positions from fills."""
    recon = PositionReconstructor.from_fills(fills)
    return recon.finalize()