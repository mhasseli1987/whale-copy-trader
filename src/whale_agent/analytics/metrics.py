"""
Performance metrics calculation for trader analytics.
All calculations are deterministic - no AI/LLM involved.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
import statistics
import math


@dataclass
class DataQuality:
    """Data quality report for analytics."""
    total_fills: int = 0
    total_closed_trades: int = 0
    total_open_positions: int = 0
    observation_start_ms: Optional[int] = None
    observation_end_ms: Optional[int] = None
    observation_days: Optional[float] = None
    issues: list[str] = field(default_factory=list)
    missing_timestamps: int = 0
    invalid_prices: int = 0
    zero_quantities: int = 0
    duplicate_fills: int = 0
    reconstruction_ambiguity: int = 0


@dataclass
class TraderAnalytics:
    """Complete analytics result for a wallet."""
    wallet_id: int
    data_quality: DataQuality
    
    # Trade counts
    total_closed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    breakeven_trades: int = 0
    
    # PnL
    gross_pnl: Decimal = Decimal("0")
    avg_trade_pnl: Decimal = Decimal("0")
    median_trade_pnl: Decimal = Decimal("0")
    largest_win: Decimal = Decimal("0")
    largest_loss: Decimal = Decimal("0")
    
    # Returns
    win_rate: Decimal = Decimal("0")
    avg_return_pct: Decimal = Decimal("0")
    median_return_pct: Decimal = Decimal("0")
    
    # Risk
    max_drawdown_pct: Decimal = Decimal("0")
    profit_factor: Optional[Decimal] = None
    consecutive_wins: int = 0
    consecutive_losses: int = 0
    
    # Activity
    trades_per_day: Decimal = Decimal("0")
    avg_position_size: Decimal = Decimal("0")
    avg_notional: Decimal = Decimal("0")
    long_trades: int = 0
    short_trades: int = 0
    
    # Duration
    avg_holding_hours: Decimal = Decimal("0")
    median_holding_hours: Decimal = Decimal("0")

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        return {
            "wallet_id": self.wallet_id,
            "data_quality": {
                "total_fills": self.data_quality.total_fills,
                "total_closed_trades": self.data_quality.total_closed_trades,
                "total_open_positions": self.data_quality.total_open_positions,
                "observation_start_ms": self.data_quality.observation_start_ms,
                "observation_end_ms": self.data_quality.observation_end_ms,
                "observation_days": self.data_quality.observation_days,
                "issues": self.data_quality.issues,
                "missing_timestamps": self.data_quality.missing_timestamps,
                "invalid_prices": self.data_quality.invalid_prices,
                "zero_quantities": self.data_quality.zero_quantities,
                "duplicate_fills": self.data_quality.duplicate_fills,
                "reconstruction_ambiguity": self.data_quality.reconstruction_ambiguity,
            },
            "total_closed_trades": self.total_closed_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "breakeven_trades": self.breakeven_trades,
            "win_rate": float(self.win_rate),
            "gross_pnl": float(self.gross_pnl),
            "avg_trade_pnl": float(self.avg_trade_pnl),
            "median_trade_pnl": float(self.median_trade_pnl),
            "largest_win": float(self.largest_win),
            "largest_loss": float(self.largest_loss),
            "avg_return_pct": float(self.avg_return_pct),
            "median_return_pct": float(self.median_return_pct),
            "max_drawdown_pct": float(self.max_drawdown_pct),
            "profit_factor": float(self.profit_factor) if self.profit_factor else None,
            "consecutive_wins": self.consecutive_wins,
            "consecutive_losses": self.consecutive_losses,
            "trades_per_day": float(self.trades_per_day),
            "avg_position_size": float(self.avg_position_size),
            "avg_notional": float(self.avg_notional),
            "long_trades": self.long_trades,
            "short_trades": self.short_trades,
            "avg_holding_hours": float(self.avg_holding_hours),
            "median_holding_hours": float(self.median_holding_hours),
        }


def calculate_metrics(
    closed_trades: list,
    data_quality: DataQuality,
) -> TraderAnalytics:
    """Calculate all performance metrics from closed trades."""
    if not closed_trades:
        return TraderAnalytics(
            wallet_id=0,  # will be set by caller
            data_quality=data_quality,
        )
    
    analytics = TraderAnalytics(
        wallet_id=closed_trades[0].wallet_id if closed_trades else 0,
        data_quality=data_quality,
    )
    
    analytics.total_closed_trades = len(closed_trades)
    
    # Separate wins/losses
    wins = [t for t in closed_trades if t.gross_pnl > 0]
    losses = [t for t in closed_trades if t.gross_pnl < 0]
    breakeven = [t for t in closed_trades if t.gross_pnl == 0]
    
    analytics.winning_trades = len(wins)
    analytics.losing_trades = len(losses)
    analytics.breakeven_trades = len(breakeven)
    
    # Win rate
    if analytics.total_closed_trades > 0:
        analytics.win_rate = (Decimal(str(analytics.winning_trades / analytics.total_closed_trades * 100))
            .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    
    # PnL metrics
    pnls = [t.gross_pnl for t in closed_trades]
    analytics.gross_pnl = sum(pnls, Decimal("0"))
    analytics.avg_trade_pnl = analytics.gross_pnl / Decimal(str(len(pnls)))
    analytics.median_trade_pnl = Decimal(str(statistics.median([float(p) for p in pnls])))
    
    if wins:
        analytics.largest_win = max(t.gross_pnl for t in wins)
    if losses:
        analytics.largest_loss = min(t.gross_pnl for t in losses)  # most negative
    
    # Return metrics
    returns = [t.return_pct for t in closed_trades]
    analytics.avg_return_pct = sum(returns, Decimal("0")) / Decimal(str(len(returns)))
    analytics.median_return_pct = Decimal(str(statistics.median([float(r) for r in returns])))
    
    # Profit factor
    total_wins = sum(t.gross_pnl for t in wins) if wins else Decimal("0")
    total_losses = abs(sum(t.gross_pnl for t in losses)) if losses else Decimal("0")
    if total_losses > 0:
        analytics.profit_factor = total_wins / total_losses
    
    # Consecutive wins/losses
    analytics.consecutive_wins = _max_consecutive(closed_trades, lambda t: t.gross_pnl > 0)
    analytics.consecutive_losses = _max_consecutive(closed_trades, lambda t: t.gross_pnl < 0)
    
    # Direction distribution
    analytics.long_trades = sum(1 for t in closed_trades if t.direction.value == "long")
    analytics.short_trades = sum(1 for t in closed_trades if t.direction.value == "short")
    
    # Position size / notional
    sizes = [t.quantity for t in closed_trades]
    notionals = [t.quantity * t.entry_price for t in closed_trades]
    if sizes:
        analytics.avg_position_size = sum(sizes, Decimal("0")) / Decimal(str(len(sizes)))
    if notionals:
        analytics.avg_notional = sum(notionals, Decimal("0")) / Decimal(str(len(notionals)))
    
    # Holding duration
    durations = [t.holding_duration_hours for t in closed_trades]
    if durations:
        analytics.avg_holding_hours = Decimal(str(sum(durations) / len(durations)))
        analytics.median_holding_hours = Decimal(str(statistics.median(durations)))
    
    # Trades per day
    if data_quality.observation_days and data_quality.observation_days > 0:
        analytics.trades_per_day = Decimal(str(analytics.total_closed_trades / data_quality.observation_days))
    
    # Maximum drawdown (from closed-trade equity curve)
    analytics.max_drawdown_pct = _calculate_max_drawdown(closed_trades)
    
    return analytics


def _max_consecutive(trades: list, predicate) -> int:
    """Calculate maximum consecutive trades matching predicate."""
    max_streak = 0
    current = 0
    for t in trades:
        if predicate(t):
            current += 1
            max_streak = max(max_streak, current)
        else:
            current = 0
    return max_streak


def _calculate_max_drawdown(trades: list) -> Decimal:
    """
    Calculate maximum drawdown from closed-trade equity curve.
    
    Methodology:
    - Sort trades chronologically by exit_time
    - Build equity curve starting from 0, adding each trade's PnL
    - Track peak equity and calculate drawdown from peak
    - Return maximum drawdown as percentage of peak
    
    IMPORTANT: This is CLOSED-TRADE drawdown only.
    It does NOT include unrealized PnL from open positions.
    It does NOT represent true account equity drawdown.
    """
    if not trades:
        return Decimal("0")
    
    # Sort by exit time
    sorted_trades = sorted(trades, key=lambda t: t.exit_time)
    
    peak = Decimal("0")
    equity = Decimal("0")
    max_dd = Decimal("0")
    
    for trade in sorted_trades:
        equity += trade.gross_pnl
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (peak - equity) / peak * Decimal("100")
            if dd > max_dd:
                max_dd = dd
    
    return max_dd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def build_data_quality(
    fills: list,
    closed_trades: list,
    open_positions: list,
    issues: list[str],
) -> DataQuality:
    """Build data quality report from raw fills and reconstruction results."""
    dq = DataQuality()
    dq.total_fills = len(fills)
    dq.total_closed_trades = len(closed_trades)
    dq.total_open_positions = len(open_positions)
    dq.issues = issues.copy()
    
    if fills:
        timestamps = [f.timestamp for f in fills if f.timestamp]
        if timestamps:
            dq.observation_start_ms = min(timestamps)
            dq.observation_end_ms = max(timestamps)
            dq.observation_days = (dq.observation_end_ms - dq.observation_start_ms) / (1000 * 3600 * 24)
        
        dq.missing_timestamps = sum(1 for f in fills if not f.timestamp)
        dq.invalid_prices = sum(1 for f in fills if f.price <= 0)
        dq.zero_quantities = sum(1 for f in fills if f.size <= 0)
        
        # Check for duplicate tids
        tids = [f.tid for f in fills]
        dq.duplicate_fills = len(tids) - len(set(tids))
    
    return dq


def analyze_wallet(fills: list) -> TraderAnalytics:
    """
    Main entry point: analyze a wallet's fills and return complete analytics.
    
    Args:
        fills: List of Fill objects from database
        
    Returns:
        TraderAnalytics with all metrics and data quality info
    """
    from whale_agent.analytics.reconstruction import reconstruct_positions, Fill
    
    # Convert to Fill objects if needed
    fill_objects = fills if fills and isinstance(fills[0], Fill) else [
        Fill(
            tid=f.get("tid", 0),
            wallet_id=f.get("wallet_id", 0),
            coin=f.get("coin", ""),
            timestamp=f.get("timestamp", 0),
            side=f.get("side", ""),
            price=Decimal(str(f.get("price", 0))),
            size=Decimal(str(f.get("size", 0))),
            notional_value=Decimal(str(f.get("notional_value", 0))),
        ) for f in fills
    ]
    
    # Sort by timestamp
    fill_objects.sort(key=lambda f: f.timestamp)
    
    # Reconstruct positions
    closed_trades, open_positions, issues = reconstruct_positions(fill_objects)
    
    # Build data quality
    data_quality = build_data_quality(fill_objects, closed_trades, open_positions, issues)
    
    # Calculate metrics
    analytics = calculate_metrics(closed_trades, data_quality)
    analytics.wallet_id = fill_objects[0].wallet_id if fill_objects else 0
    
    return analytics