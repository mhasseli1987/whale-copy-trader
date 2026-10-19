"""
Paper Trading Models for Stage 8.
Virtual order and position models for paper trading simulation.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Optional, List, Dict, Any

from whale_agent.risk.models import RiskDecision, RiskDecisionType
from whale_agent.config import get_config


class ExecutionModel(Enum):
    """Paper execution price models."""
    SOURCE_PRICE = "source_price"
    SOURCE_PRICE_WITH_SLIPPAGE = "source_price_with_slippage"


class PaperOrderStatus(Enum):
    """Virtual order states."""
    CREATED = "CREATED"
    FILLED = "FILLED"
    REJECTED = "REJECTED"


class PaperOrderSide(Enum):
    """Order side for paper execution."""
    BUY = "BUY"
    SELL = "SELL"


@dataclass
class PaperOrder:
    """Virtual order for paper trading."""
    order_id: str
    source_tid: int
    wallet_address: str
    coin: str
    side: PaperOrderSide
    direction: str  # LONG or SHORT
    approved_notional: Decimal
    reference_price: Decimal
    execution_price: Decimal
    quantity: Decimal
    slippage_bps: Decimal
    fee_bps: Decimal
    fee_usd: Decimal
    status: PaperOrderStatus
    created_at: int
    filled_at: Optional[int] = None
    risk_decision_id: Optional[str] = None
    notes: str = ""

    @property
    def is_filled(self) -> bool:
        return self.status == PaperOrderStatus.FILLED

    @property
    def is_rejected(self) -> bool:
        return self.status == PaperOrderStatus.REJECTED

    def get_summary(self) -> str:
        return (f"PaperOrder({self.order_id[:8]}... {self.coin} {self.side.value} "
                f"${self.approved_notional:.2f} @ ${self.execution_price:.4f} "
                f"[{self.status.value}])")


@dataclass
class PaperPosition:
    """Virtual position for paper trading."""
    position_id: str
    coin: str
    wallet_address: str
    source_tids: List[int] = field(default_factory=list)
    quantity: Decimal = Decimal("0")  # signed: positive=long, negative=short
    avg_entry_price: Decimal = Decimal("0")
    total_notional: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    mark_price: Optional[Decimal] = None
    mark_price_ts: Optional[int] = None
    opened_at: int = 0
    updated_at: int = 0
    is_open: bool = True

    @property
    def direction(self) -> str:
        if self.quantity > 0:
            return "LONG"
        elif self.quantity < 0:
            return "SHORT"
        return "FLAT"

    @property
    def notional(self) -> Decimal:
        return abs(self.quantity) * self.avg_entry_price

    def get_summary(self) -> str:
        return (f"PaperPosition({self.position_id[:8]}... {self.coin} "
                f"{self.direction} qty={self.quantity:.6f} "
                f"entry=${self.avg_entry_price:.4f} "
                f"rPnL=${self.realized_pnl:.2f} uPnL=${self.unrealized_pnl:.2f})")


@dataclass
class PaperPortfolio:
    """Virtual portfolio state for paper trading."""
    equity_usd: Decimal
    starting_equity_usd: Decimal
    cash_usd: Decimal
    open_positions: Dict[str, PaperPosition] = field(default_factory=dict)
    closed_positions: List[PaperPosition] = field(default_factory=list)
    orders: Dict[str, PaperOrder] = field(default_factory=dict)
    realized_pnl: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    total_exposure_usd: Decimal = Decimal("0")
    trade_count: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    last_update_ms: int = 0
    seen_tids: set = field(default_factory=set)

    @property
    def total_equity(self) -> Decimal:
        return self.equity_usd + self.unrealized_pnl

    @property
    def available_equity(self) -> Decimal:
        return max(Decimal("0"), self.equity_usd - self.total_exposure_usd)

    @property
    def total_pnl(self) -> Decimal:
        return self.realized_pnl + self.unrealized_pnl

    @property
    def win_rate(self) -> Decimal:
        if self.trade_count == 0:
            return Decimal("0")
        return (Decimal(str(self.winning_trades)) / Decimal(str(self.trade_count))) * Decimal("100")

    def get_summary(self) -> str:
        return (f"PaperPortfolio(equity=${self.equity_usd:.2f} "
                f"uPnL=${self.unrealized_pnl:.2f} "
                f"rPnL=${self.realized_pnl:.2f} "
                f"exposure=${self.total_exposure_usd:.2f} "
                f"positions={len(self.open_positions)} "
                f"trades={self.trade_count} "
                f"wr={self.win_rate:.1f}%)")


@dataclass
class PaperExecutionConfig:
    """Configuration for paper execution engine."""
    starting_equity_usd: Decimal
    execution_model: ExecutionModel
    slippage_bps: Decimal
    fee_bps: Decimal
    max_paper_positions: int
    duplicate_tid_window_hours: int
    persist_state: bool
    enabled: bool = True

    @classmethod
    def from_config(cls) -> "PaperExecutionConfig":
        """Load from config.yaml."""
        cfg = get_config()
        exec_cfg = cfg.execution
        paper_cfg = exec_cfg.paper

        model_map = {
            "source_price": ExecutionModel.SOURCE_PRICE,
            "source_price_with_slippage": ExecutionModel.SOURCE_PRICE_WITH_SLIPPAGE,
        }
        model = model_map.get(paper_cfg.execution_model, ExecutionModel.SOURCE_PRICE)

        return cls(
            enabled=paper_cfg.enabled,
            starting_equity_usd=Decimal(str(paper_cfg.starting_equity_usd)),
            execution_model=model,
            slippage_bps=Decimal(str(paper_cfg.slippage_bps)),
            fee_bps=Decimal(str(paper_cfg.fee_bps)),
            max_paper_positions=paper_cfg.max_paper_positions,
            duplicate_tid_window_hours=paper_cfg.duplicate_tid_window_hours,
            persist_state=paper_cfg.persist_state,
        )