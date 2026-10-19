"""
Risk Engine models for Stage 7.
Deterministic risk evaluation and position sizing for copy-trading signals.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Optional, List, Dict, Any, Literal
from typing_extensions import Self

from whale_agent.strategy.models import StrategyDecision, Decision, Action
from whale_agent.config import get_config


class RiskDecisionType(Enum):
    """Risk engine decision outcomes."""
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class SizingMode(Enum):
    """Position sizing modes."""
    FIXED_NOTIONAL = "fixed_notional"
    PERCENTAGE_OF_EQUITY = "percentage_of_equity"
    PROPORTIONAL_TO_SOURCE = "proportional_to_source"


@dataclass
class RiskCheck:
    """Individual risk check result."""
    name: str
    passed: bool
    limit_value: Decimal
    current_value: Decimal
    reason: Optional[str] = None


@dataclass
class RiskLimits:
    """Hard risk limits configuration."""
    # Portfolio-level limits
    max_total_exposure_usd: Decimal = Decimal("10000")
    max_daily_loss_usd: Decimal = Decimal("500")
    max_drawdown_pct: Decimal = Decimal("10")
    min_account_equity_usd: Decimal = Decimal("1000")

    # Per-trade limits
    max_single_trade_notional_usd: Decimal = Decimal("2000")
    max_leverage: int = 3

    # Concentration limits
    max_exposure_per_asset_pct: Decimal = Decimal("30")
    max_exposure_per_trader_pct: Decimal = Decimal("20")
    max_simultaneous_positions: int = 5

    # Kill switch
    kill_switch_enabled: bool = True

    # Safety overrides (fail-closed defaults)
    # If False (default): reject when AccountState unavailable for daily-loss/drawdown checks
    # If True (UNSAFE): allow trading with warning when AccountState unavailable
    allow_trading_without_account_state: bool = False

    # If False (default): reject when source leverage unknown
    # If True (UNSAFE): allow trading with warning when leverage unknown
    assume_safe_leverage_when_unknown: bool = False

    @classmethod
    def from_config(cls) -> Self:
        """Load risk limits from config.yaml."""
        cfg = get_config()
        risk = cfg.risk

        return cls(
            max_total_exposure_usd=Decimal(str(risk.max_total_capital_usd)),
            max_daily_loss_usd=Decimal(str(risk.max_daily_loss_usd)),
            max_drawdown_pct=Decimal(str(risk.max_drawdown_pct)),
            min_account_equity_usd=Decimal(str(risk.min_account_equity_usd)),
            max_single_trade_notional_usd=Decimal(str(risk.max_position_size_usd)),
            max_leverage=risk.max_leverage,
            max_exposure_per_asset_pct=Decimal(str(risk.max_exposure_per_asset_pct)),
            max_exposure_per_trader_pct=Decimal(str(risk.max_exposure_per_trader_pct)),
            max_simultaneous_positions=risk.max_simultaneous_positions,
            kill_switch_enabled=risk.kill_switch_enabled,
            allow_trading_without_account_state=risk.allow_trading_without_account_state,
            assume_safe_leverage_when_unknown=risk.assume_safe_leverage_when_unknown,
        )


@dataclass
class SizingConfig:
    """Position sizing configuration."""
    mode: SizingMode = SizingMode.FIXED_NOTIONAL

    # Fixed notional mode
    fixed_notional_usd: Decimal = Decimal("1000")

    # Percentage of equity mode
    equity_percentage_pct: Decimal = Decimal("1.0")  # 1% of equity per trade

    # Proportional to source mode
    source_proportion_pct: Decimal = Decimal("1.0")  # 1% of source notional
    max_proportion_notional_usd: Decimal = Decimal("5000")  # Cap

    # Common limits
    min_trade_notional_usd: Decimal = Decimal("10")
    max_trade_notional_usd: Decimal = Decimal("2000")

    @classmethod
    def from_config(cls) -> Self:
        """Load sizing config from config.yaml."""
        cfg = get_config()
        risk = cfg.risk

        # Parse sizing mode
        mode_map = {
            "fixed_notional": SizingMode.FIXED_NOTIONAL,
            "percentage_of_equity": SizingMode.PERCENTAGE_OF_EQUITY,
            "proportional_to_source": SizingMode.PROPORTIONAL_TO_SOURCE,
        }
        mode = mode_map.get(risk.sizing_mode, SizingMode.FIXED_NOTIONAL)

        return cls(
            mode=mode,
            fixed_notional_usd=Decimal(str(risk.fixed_notional_usd)),
            equity_percentage_pct=Decimal(str(risk.equity_percentage_pct)),
            source_proportion_pct=Decimal(str(risk.source_proportion_pct)),
            max_proportion_notional_usd=Decimal(str(risk.max_proportion_notional_usd)),
            min_trade_notional_usd=Decimal(str(risk.min_trade_notional_usd)),
            max_trade_notional_usd=Decimal(str(risk.max_trade_notional_usd)),
        )


@dataclass
class AccountState:
    """Current account state for risk evaluation."""
    equity_usd: Decimal
    total_exposure_usd: Decimal
    daily_pnl_usd: Decimal
    current_drawdown_pct: Decimal
    open_positions: Dict[str, Decimal]  # coin -> notional
    trader_exposures: Dict[str, Decimal]  # wallet_address -> notional
    position_count: int
    available_leverage: Optional[int] = None
    last_update_ms: int = 0

    def is_data_available(self) -> bool:
        """Check if account state has valid data."""
        return self.equity_usd > 0 and self.last_update_ms > 0


@dataclass
class RiskDecision:
    """Complete risk decision for a copy-trade signal."""
    decision: RiskDecisionType
    source_tid: int
    wallet_address: str
    coin: str
    direction: str
    requested_notional: Decimal
    approved_notional: Decimal
    risk_checks: List[RiskCheck]
    reasons: List[str]
    warnings: List[str]
    sizing_mode: SizingMode
    source_price: Decimal = Decimal("0")
    timestamp: int = 0
    account_equity_at_evaluation: Optional[Decimal] = None

    @property
    def is_approved(self) -> bool:
        return self.decision == RiskDecisionType.APPROVED

    @property
    def rejection_reasons(self) -> List[str]:
        reasons = [c.reason for c in self.risk_checks if not c.passed and c.reason]
        # Also include explicit reasons if no risk checks have reasons
        if not reasons and self.reasons:
            reasons = self.reasons
        return reasons

    def get_summary(self) -> str:
        """Get human-readable summary."""
        base = f"Trader {self.wallet_address[:10]}... on {self.coin} -> {self.decision.value}"
        if self.is_approved:
            base += f", Approved: ${self.approved_notional:.2f} (requested: ${self.requested_notional:.2f})"
        else:
            base += f", Reasons: {', '.join(self.rejection_reasons)}"
        return base


@dataclass
class RiskEngineConfig:
    """Configuration for the risk engine."""
    limits: RiskLimits
    sizing: SizingConfig
    enabled: bool = True

    @classmethod
    def from_config(cls) -> Self:
        """Load from config.yaml."""
        return cls(
            limits=RiskLimits.from_config(),
            sizing=SizingConfig.from_config(),
            enabled=True,
        )