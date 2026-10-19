"""
Strategy engine models for Stage 6.
Deterministic decision-making for copy-trading signals.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional, List, Dict, Any
from typing_extensions import Literal

from whale_agent.analytics.metrics import TraderAnalytics
from whale_agent.ranking.ranking import TraderRanking
from whale_agent.analytics.reconstruction import ClosedTrade, Fill, Direction
from whale_agent.database.models import Position
from whale_agent.config import get_config


class Decision(Enum):
    """Strategy decision outcomes."""
    COPY_CANDIDATE = "COPY_CANDIDATE"
    REJECT = "REJECT"


class Action(Enum):
    """Intended action for the strategy signal."""
    OPEN_LONG = "OPEN_LONG"
    OPEN_SHORT = "OPEN_SHORT"
    ADD_TO_LONG = "ADD_TO_LONG"
    ADD_TO_SHORT = "ADD_TO_SHORT"
    REDUCE_LONG = "REDUCE_LONG"
    REDUCE_SHORT = "REDUCE_SHORT"
    CLOSE = "CLOSE"
    REVERSE = "REVERSE"


@dataclass
class StrategyDecision:
    """Complete strategy decision for a trader trade."""
    decision: Decision
    wallet_address: str
    source_tid: int
    coin: str
    direction: Literal["LONG", "SHORT", "REDUCE", "CLOSE", "REVERSE"]
    source_price: Decimal
    source_size: Decimal
    source_notional: Decimal
    timestamp: int
    reasons: List[str]
    filters: Dict[str, Any]

    # Source information
    source_analytics: Optional[TraderAnalytics] = None
    source_ranking: Optional[TraderRanking] = None
    source_trade: Optional[ClosedTrade] = None
    source_fill: Optional[Fill] = None

    # Position context
    current_position: Optional[Position] = None
    existing_positions: List[Position] = field(default_factory=list)
    position_action: Optional[Action] = None

    # Detailed metrics for transparency
    trader_score: Optional[Decimal] = None
    trader_confidence: Optional[Decimal] = None

    # Calculated fields
    @property
    def is_copy_candidate(self) -> bool:
        """Check if this is a copy candidate signal."""
        return self.decision == Decision.COPY_CANDIDATE and self.position_action is not None

    @property
    def trader_name(self) -> str:
        """Generate trader identifier for logging."""
        return f"{self.wallet_address[:10]}..."

    def get_summary(self) -> str:
        """Get human-readable summary of the decision."""
        base = f"Trader {self.trader_name} on {self.coin} -> {self.decision.value}"
        if self.is_copy_candidate:
            base += f", Action: {self.position_action.value}"
        return base + f", Reasons: {', '.join(self.reasons)}"


@dataclass
class StrategyConfig:
    """Configuration for the strategy engine."""
    # Global enabled flag
    enabled: bool = True

    # Trader eligibility filters
    min_trader_score: float = 0.5
    min_sample_confidence: float = 0.5

    # Trade size filters
    min_trade_notional: float = 10.0
    max_trade_notional: float = 100000.0

    # Asset filters
    supported_assets: List[str] = field(default_factory=list)  # empty = all
    blocked_assets: List[str] = field(default_factory=list)

    # Duplicate protection
    duplicate_policy: str = "reject_same_tid"  # reject_same_tid | reject_within_window
    duplicate_window_seconds: int = 300  # 5 minutes

    # Position context handling
    allow_position_adds: bool = True
    allow_position_reduces: bool = True
    allow_position_closes: bool = True
    allow_direction_reversals: bool = False

    # Rapid-fire protection
    rapid_trade_policy: str = "cooldown"  # cooldown | aggregate | reject
    cooldown_seconds: int = 60
    rapid_trade_window_seconds: int = 300
    max_trades_per_window: int = 3

    # Position state thresholds
    position_add_min_notional: float = 5.0
    position_add_max_size_multiplier: float = 2.0
    position_reduce_min_notional: float = 5.0

    # Logging and debugging
    log_rejections: bool = True
    log_acceptances: bool = True

    @classmethod
    def from_config(cls) -> StrategyConfig:
        """Load configuration from config.yaml."""
        cfg = get_config()
        engine = cfg.strategy_engine

        return cls(
            enabled=engine.enabled,
            min_trader_score=engine.min_trader_score,
            min_sample_confidence=engine.min_sample_confidence,
            min_trade_notional=engine.min_trade_notional,
            max_trade_notional=engine.max_trade_notional,
            supported_assets=list(engine.supported_assets),
            blocked_assets=list(engine.blocked_assets),
            duplicate_policy=engine.duplicate_policy,
            duplicate_window_seconds=engine.duplicate_window_seconds,
            allow_position_adds=engine.allow_position_adds,
            allow_position_reduces=engine.allow_position_reduces,
            allow_position_closes=engine.allow_position_closes,
            allow_direction_reversals=engine.allow_direction_reversals,
            rapid_trade_policy=engine.rapid_trade_policy,
            cooldown_seconds=engine.cooldown_seconds,
            rapid_trade_window_seconds=engine.rapid_trade_window_seconds,
            max_trades_per_window=engine.max_trades_per_window,
            position_add_min_notional=engine.position_add_min_notional,
            position_add_max_size_multiplier=engine.position_add_max_size_multiplier,
            position_reduce_min_notional=engine.position_reduce_min_notional,
            log_rejections=engine.log_rejections,
            log_acceptances=engine.log_acceptances,
        )


@dataclass
class DuplicateTracker:
    """Track duplicates for deterministic protection."""
    last_seen_tids: set[int] = field(default_factory=set)
    recent_wallet_trades: dict[str, list[int]] = field(default_factory=dict)
    recent_window_seconds: int = 300

    def is_duplicate_tid(self, tid: int) -> bool:
        """Check if this tid has been seen before."""
        return tid in self.last_seen_tids

    def record_tid(self, tid: int) -> None:
        """Record a tid as seen."""
        self.last_seen_tids.add(tid)

    def is_rapid_trade(self, wallet_address: str, timestamp: int) -> bool:
        """Check if wallet has made too many trades recently."""
        if wallet_address not in self.recent_wallet_trades:
            self.recent_wallet_trades[wallet_address] = []

        recent_trades = [
            t for t in self.recent_wallet_trades[wallet_address]
            if t > timestamp - self.recent_window_seconds
        ]
        self.recent_wallet_trades[wallet_address] = recent_trades + [timestamp]
        return len(recent_trades) >= 3  # More than 3 trades in window

    def clear_old_entries(self, before_timestamp: int) -> None:
        """Clear entries older than timestamp."""
        self.last_seen_tids = {tid for tid in self.last_seen_tids if tid < before_timestamp}
        for wallet in list(self.recent_wallet_trades.keys()):
            self.recent_wallet_trades[wallet] = [
                t for t in self.recent_wallet_trades[wallet]
                if t > before_timestamp - self.recent_window_seconds
            ]
            if not self.recent_wallet_trades[wallet]:
                del self.recent_wallet_trades[wallet]