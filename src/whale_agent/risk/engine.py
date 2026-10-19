"""
Risk Engine - Deterministic risk evaluation and position sizing.
Stage 7 implementation.

Evaluates StrategyDecision signals against hard risk limits and computes
deterministic position sizes. NEVER executes orders - only produces
APPROVED/REJECTED decisions with approved notionals.
"""
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, List, Dict, Any

from whale_agent.strategy.models import StrategyDecision, Decision, Action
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
from whale_agent.config import get_config


class RiskEngine:
    """
    Deterministic risk engine for evaluating copy-trade signals.

    Features:
    - Hard risk limits that can NEVER be bypassed
    - Deterministic position sizing (3 modes)
    - Kill switch that rejects ALL new signals
    - Trader/asset concentration limits
    - Position count limits
    - Leverage limits
    - Daily loss / drawdown limits (when data available)
    - Precision-safe Decimal arithmetic
    - No LLM involvement - 100% deterministic

    The Risk Engine is AUTHORITATIVE. No future component may bypass:
    - kill switch
    - maximum exposure
    - maximum trade size
    - maximum leverage
    - daily loss limit
    - drawdown limit
    """

    def __init__(self) -> None:
        """Initialize the RiskEngine with configuration."""
        self.config = RiskEngineConfig.from_config()
        self.limits = self.config.limits
        self.sizing = self.config.sizing

    def evaluate(
        self,
        strategy_decision: StrategyDecision,
        account_state: AccountState,
    ) -> RiskDecision:
        """
        Evaluate a StrategyDecision against risk limits and determine position size.

        Args:
            strategy_decision: COPY_CANDIDATE or REJECT from StrategyEngine
            account_state: Current portfolio/account state

        Returns:
            RiskDecision with APPROVED/REJECTED, approved notional, and reasons
        """
        if not self.config.enabled:
            return self._create_rejected_decision(
                strategy_decision,
                ["Risk engine disabled"],
                [],
                "Risk engine is disabled",
            )

        # Start with the source notional as the baseline requested size
        requested_notional = strategy_decision.source_notional

        # Apply sizing to get the base requested size for THIS copy trade
        requested_notional = self._calculate_requested_size(
            strategy_decision, account_state
        )

        # Run all risk checks
        risk_checks: List[RiskCheck] = []
        reasons: List[str] = []
        warnings: List[str] = []

        # 1. Kill switch check (must be first - absolute authority)
        kill_switch_check = self._check_kill_switch()
        risk_checks.append(kill_switch_check)
        if not kill_switch_check.passed:
            reasons.append(kill_switch_check.reason)

        # 2. Account equity minimum
        equity_check = self._check_min_equity(account_state)
        risk_checks.append(equity_check)
        if not equity_check.passed:
            reasons.append(equity_check.reason)
        elif equity_check.reason:
            warnings.append(equity_check.reason)

        # 3. Maximum single trade notional
        single_trade_check = self._check_single_trade_limit(requested_notional)
        risk_checks.append(single_trade_check)
        if not single_trade_check.passed:
            reasons.append(single_trade_check.reason)

        # 4. Maximum total portfolio exposure
        exposure_check = self._check_total_exposure(requested_notional, account_state)
        risk_checks.append(exposure_check)
        if not exposure_check.passed:
            reasons.append(exposure_check.reason)
        elif exposure_check.reason:
            warnings.append(exposure_check.reason)

        # 5. Maximum exposure per asset
        asset_check = self._check_asset_exposure(
            requested_notional, strategy_decision.coin, account_state
        )
        risk_checks.append(asset_check)
        if not asset_check.passed:
            reasons.append(asset_check.reason)
        elif asset_check.reason:
            warnings.append(asset_check.reason)

        # 6. Maximum exposure per trader
        trader_check = self._check_trader_exposure(
            requested_notional, strategy_decision.wallet_address, account_state
        )
        risk_checks.append(trader_check)
        if not trader_check.passed:
            reasons.append(trader_check.reason)
        elif trader_check.reason:
            warnings.append(trader_check.reason)

        # 7. Maximum simultaneous positions
        position_count_check = self._check_position_count(account_state)
        risk_checks.append(position_count_check)
        if not position_count_check.passed:
            reasons.append(position_count_check.reason)
        elif position_count_check.reason:
            warnings.append(position_count_check.reason)

        # 8. Leverage limit (if available)
        leverage_check = self._check_leverage(strategy_decision, account_state)
        risk_checks.append(leverage_check)
        if not leverage_check.passed:
            reasons.append(leverage_check.reason)
        elif leverage_check.reason:
            warnings.append(leverage_check.reason)

        # 9. Daily loss limit (when data available)
        daily_loss_check = self._check_daily_loss(account_state)
        risk_checks.append(daily_loss_check)
        if not daily_loss_check.passed:
            reasons.append(daily_loss_check.reason)
        elif daily_loss_check.reason:
            warnings.append(daily_loss_check.reason)

        # 10. Drawdown limit (when data available)
        drawdown_check = self._check_drawdown(account_state)
        risk_checks.append(drawdown_check)
        if not drawdown_check.passed:
            reasons.append(drawdown_check.reason)
        elif drawdown_check.reason:
            warnings.append(drawdown_check.reason)

        # Determine final decision
        all_passed = all(check.passed for check in risk_checks)

        if not all_passed:
            return RiskDecision(
                decision=RiskDecisionType.REJECTED,
                source_tid=strategy_decision.source_tid,
                wallet_address=strategy_decision.wallet_address,
                coin=strategy_decision.coin,
                direction=strategy_decision.direction,
                requested_notional=requested_notional,
                approved_notional=Decimal("0"),
                risk_checks=risk_checks,
                reasons=reasons,
                warnings=warnings,
                sizing_mode=self.sizing.mode,
                source_price=strategy_decision.source_price,
                timestamp=strategy_decision.timestamp,
                account_equity_at_evaluation=account_state.equity_usd if account_state.is_data_available() else None,
            )

        # All checks passed - calculate final approved size
        approved_notional = self._apply_hard_limits(
            requested_notional, strategy_decision, account_state, risk_checks
        )

        # Final check: if approved size is zero or below minimum, reject
        if approved_notional <= 0 or approved_notional < self.sizing.min_trade_notional_usd:
            return RiskDecision(
                decision=RiskDecisionType.REJECTED,
                source_tid=strategy_decision.source_tid,
                wallet_address=strategy_decision.wallet_address,
                coin=strategy_decision.coin,
                direction=strategy_decision.direction,
                requested_notional=requested_notional,
                approved_notional=Decimal("0"),
                risk_checks=risk_checks,
                reasons=reasons + [f"Approved notional {approved_notional:.2f} below minimum {self.sizing.min_trade_notional_usd}"],
                warnings=warnings,
                sizing_mode=self.sizing.mode,
                source_price=strategy_decision.source_price,
                timestamp=strategy_decision.timestamp,
                account_equity_at_evaluation=account_state.equity_usd if account_state.is_data_available() else None,
            )

        return RiskDecision(
            decision=RiskDecisionType.APPROVED,
            source_tid=strategy_decision.source_tid,
            wallet_address=strategy_decision.wallet_address,
            coin=strategy_decision.coin,
            direction=strategy_decision.direction,
            requested_notional=requested_notional,
            approved_notional=approved_notional,
            risk_checks=risk_checks,
            reasons=reasons,
            warnings=warnings,
            sizing_mode=self.sizing.mode,
            source_price=strategy_decision.source_price,
            timestamp=strategy_decision.timestamp,
            account_equity_at_evaluation=account_state.equity_usd if account_state.is_data_available() else None,
        )

    def _calculate_requested_size(
        self,
        strategy_decision: StrategyDecision,
        account_state: AccountState,
    ) -> Decimal:
        """Calculate the initial requested copy-trade notional based on sizing mode."""
        source_notional = strategy_decision.source_notional

        if self.sizing.mode == SizingMode.FIXED_NOTIONAL:
            raw_size = self.sizing.fixed_notional_usd

        elif self.sizing.mode == SizingMode.PERCENTAGE_OF_EQUITY:
            if not account_state.is_data_available() or account_state.equity_usd <= 0:
                # Fallback to fixed notional if equity unknown
                raw_size = self.sizing.fixed_notional_usd
            else:
                raw_size = account_state.equity_usd * (self.sizing.equity_percentage_pct / Decimal("100"))

        elif self.sizing.mode == SizingMode.PROPORTIONAL_TO_SOURCE:
            proportional = source_notional * (self.sizing.source_proportion_pct / Decimal("100"))
            # Cap at max_proportion_notional
            raw_size = min(proportional, self.sizing.max_proportion_notional_usd)

        else:
            # Unknown mode - fallback
            raw_size = self.sizing.fixed_notional_usd

        # Reject negative or zero calculated sizes before clamping
        if raw_size <= 0:
            return Decimal("0")

        return self._clamp_size(raw_size)

    def _clamp_size(self, size: Decimal) -> Decimal:
        """Clamp size to configured min only (max is enforced by risk checks)."""
        return max(self.sizing.min_trade_notional_usd, size)

    def _apply_hard_limits(
        self,
        requested_notional: Decimal,
        strategy_decision: StrategyDecision,
        account_state: AccountState,
        risk_checks: List[RiskCheck],
    ) -> Decimal:
        """
        Apply hard limits in sequence to determine final approved size.

        Flow:
        requested_size
        → account exposure limit
        → asset exposure limit
        → trader exposure limit
        → single-trade limit
        → leverage limit
        → final approved size
        """
        approved = requested_notional

        # 1. Account exposure limit
        remaining_exposure = self.limits.max_total_exposure_usd - account_state.total_exposure_usd
        if remaining_exposure <= 0:
            return Decimal("0")
        approved = min(approved, remaining_exposure)

        # 2. Asset exposure limit
        current_asset_exposure = account_state.open_positions.get(strategy_decision.coin, Decimal("0"))
        max_asset_exposure = self.limits.max_total_exposure_usd * (self.limits.max_exposure_per_asset_pct / Decimal("100"))
        remaining_asset = max_asset_exposure - current_asset_exposure
        if remaining_asset <= 0:
            return Decimal("0")
        approved = min(approved, remaining_asset)

        # 3. Trader exposure limit
        current_trader_exposure = account_state.trader_exposures.get(strategy_decision.wallet_address, Decimal("0"))
        max_trader_exposure = self.limits.max_total_exposure_usd * (self.limits.max_exposure_per_trader_pct / Decimal("100"))
        remaining_trader = max_trader_exposure - current_trader_exposure
        if remaining_trader <= 0:
            return Decimal("0")
        approved = min(approved, remaining_trader)

        # 4. Single trade limit
        approved = min(approved, self.limits.max_single_trade_notional_usd)

        # 5. Leverage limit (if leverage info available)
        source_leverage = None
        if strategy_decision.source_fill:
            # Check if leverage attribute exists on the fill object
            if hasattr(strategy_decision.source_fill, 'leverage'):
                source_leverage = strategy_decision.source_fill.leverage

        if source_leverage is not None:
            if source_leverage > self.limits.max_leverage:
                # Reduce size proportionally to meet leverage limit
                leverage_ratio = Decimal(str(self.limits.max_leverage)) / Decimal(str(source_leverage))
                approved = (approved * leverage_ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        # Ensure minimum
        if approved < self.sizing.min_trade_notional_usd:
            return Decimal("0")

        return approved.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def _check_kill_switch(self) -> RiskCheck:
        """Check global kill switch."""
        passed = not self.limits.kill_switch_enabled
        return RiskCheck(
            name="kill_switch",
            passed=passed,
            limit_value=Decimal("0" if self.limits.kill_switch_enabled else "1"),
            current_value=Decimal("1" if self.limits.kill_switch_enabled else "0"),
            reason="Global kill switch is enabled" if self.limits.kill_switch_enabled else None,
        )

    def _check_min_equity(self, account_state: AccountState) -> RiskCheck:
        """Check minimum account equity."""
        if not account_state.is_data_available():
            return RiskCheck(
                name="min_equity",
                passed=True,
                limit_value=self.limits.min_account_equity_usd,
                current_value=Decimal("0"),
                reason="Account equity unknown - cannot verify minimum",
            )

        passed = account_state.equity_usd >= self.limits.min_account_equity_usd
        return RiskCheck(
            name="min_equity",
            passed=passed,
            limit_value=self.limits.min_account_equity_usd,
            current_value=account_state.equity_usd,
            reason=f"Account equity ${account_state.equity_usd:.2f} below minimum ${self.limits.min_account_equity_usd:.2f}" if not passed else None,
        )

    def _check_single_trade_limit(self, requested_notional: Decimal) -> RiskCheck:
        """Check maximum single trade notional."""
        passed = requested_notional <= self.limits.max_single_trade_notional_usd
        return RiskCheck(
            name="max_single_trade",
            passed=passed,
            limit_value=self.limits.max_single_trade_notional_usd,
            current_value=requested_notional,
            reason=f"Requested notional ${requested_notional:.2f} exceeds max single trade ${self.limits.max_single_trade_notional_usd:.2f}" if not passed else None,
        )

    def _check_total_exposure(
        self,
        requested_notional: Decimal,
        account_state: AccountState,
    ) -> RiskCheck:
        """Check maximum total portfolio exposure - pass if there's any room, warn if capping needed."""
        remaining_exposure = self.limits.max_total_exposure_usd - account_state.total_exposure_usd
        passed = remaining_exposure > 0
        reason = None
        if not passed:
            reason = f"No remaining portfolio exposure capacity (used ${account_state.total_exposure_usd:.2f} of ${self.limits.max_total_exposure_usd:.2f})"
        elif requested_notional > remaining_exposure:
            reason = f"Requested ${requested_notional:.2f} exceeds remaining exposure ${remaining_exposure:.2f} - will be capped"
        return RiskCheck(
            name="max_total_exposure",
            passed=passed,
            limit_value=self.limits.max_total_exposure_usd,
            current_value=account_state.total_exposure_usd + requested_notional,
            reason=reason,
        )

    def _check_asset_exposure(
        self,
        requested_notional: Decimal,
        coin: str,
        account_state: AccountState,
    ) -> RiskCheck:
        """Check maximum exposure per asset - pass if there's any room, warn if capping needed."""
        current_asset_exposure = account_state.open_positions.get(coin, Decimal("0"))
        max_asset_exposure = self.limits.max_total_exposure_usd * (self.limits.max_exposure_per_asset_pct / Decimal("100"))
        remaining_asset = max_asset_exposure - current_asset_exposure
        passed = remaining_asset > 0
        reason = None
        if not passed:
            reason = f"Asset {coin} at exposure limit (${current_asset_exposure:.2f} of ${max_asset_exposure:.2f})"
        elif requested_notional > remaining_asset:
            reason = f"Requested ${requested_notional:.2f} exceeds remaining asset exposure ${remaining_asset:.2f} - will be capped"
        return RiskCheck(
            name="max_asset_exposure",
            passed=passed,
            limit_value=max_asset_exposure,
            current_value=current_asset_exposure + requested_notional,
            reason=reason,
        )

    def _check_trader_exposure(
        self,
        requested_notional: Decimal,
        wallet_address: str,
        account_state: AccountState,
    ) -> RiskCheck:
        """Check maximum exposure per trader - pass if there's any room, warn if capping needed."""
        current_trader_exposure = account_state.trader_exposures.get(wallet_address, Decimal("0"))
        max_trader_exposure = self.limits.max_total_exposure_usd * (self.limits.max_exposure_per_trader_pct / Decimal("100"))
        remaining_trader = max_trader_exposure - current_trader_exposure
        passed = remaining_trader > 0
        reason = None
        if not passed:
            reason = f"Trader {wallet_address[:10]}... at exposure limit (${current_trader_exposure:.2f} of ${max_trader_exposure:.2f})"
        elif requested_notional > remaining_trader:
            reason = f"Requested ${requested_notional:.2f} exceeds remaining trader exposure ${remaining_trader:.2f} - will be capped"
        return RiskCheck(
            name="max_trader_exposure",
            passed=passed,
            limit_value=max_trader_exposure,
            current_value=current_trader_exposure + requested_notional,
            reason=reason,
        )

    def _check_position_count(self, account_state: AccountState) -> RiskCheck:
        """Check maximum simultaneous copied positions."""
        # An active position is defined as: open position with notional > 0
        active_count = sum(1 for v in account_state.open_positions.values() if v > 0)
        projected_count = active_count + 1
        passed = projected_count <= self.limits.max_simultaneous_positions
        return RiskCheck(
            name="max_positions",
            passed=passed,
            limit_value=Decimal(str(self.limits.max_simultaneous_positions)),
            current_value=Decimal(str(projected_count)),
            reason=f"Position count {projected_count} exceeds max {self.limits.max_simultaneous_positions}" if not passed else None,
        )

    def _check_leverage(
        self,
        strategy_decision: StrategyDecision,
        account_state: AccountState,
    ) -> RiskCheck:
        """Check leverage limit (only if leverage data available)."""
        source_leverage = None
        if strategy_decision.source_fill and hasattr(strategy_decision.source_fill, 'leverage'):
            source_leverage = strategy_decision.source_fill.leverage
        elif strategy_decision.source_trade:
            # Source trade may have leverage info
            pass

        if source_leverage is None:
            # FAIL CLOSED by default - reject when leverage unknown
            if self.limits.assume_safe_leverage_when_unknown:
                # UNSAFE OVERRIDE - only for controlled simulation/testing
                return RiskCheck(
                    name="max_leverage",
                    passed=True,
                    limit_value=Decimal(str(self.limits.max_leverage)),
                    current_value=Decimal("0"),
                    reason="UNSAFE OVERRIDE: Source leverage unknown - assume_safe_leverage_when_unknown=true",
                )
            else:
                return RiskCheck(
                    name="max_leverage",
                    passed=False,
                    limit_value=Decimal(str(self.limits.max_leverage)),
                    current_value=Decimal("0"),
                    reason="Source leverage unknown - reject (fail-closed). Set assume_safe_leverage_when_unknown=true to override (UNSAFE).",
                )

        passed = source_leverage <= self.limits.max_leverage
        return RiskCheck(
            name="max_leverage",
            passed=passed,
            limit_value=Decimal(str(self.limits.max_leverage)),
            current_value=Decimal(str(source_leverage)),
            reason=f"Source leverage {source_leverage}x exceeds max {self.limits.max_leverage}x" if not passed else None,
        )

    def _check_daily_loss(self, account_state: AccountState) -> RiskCheck:
        """Check maximum daily loss (when data available)."""
        if not account_state.is_data_available():
            # FAIL CLOSED by default - reject when account state unavailable
            if self.limits.allow_trading_without_account_state:
                # UNSAFE OVERRIDE - only for controlled simulation/testing
                return RiskCheck(
                    name="max_daily_loss",
                    passed=True,
                    limit_value=self.limits.max_daily_loss_usd,
                    current_value=Decimal("0"),
                    reason="UNSAFE OVERRIDE: Account state unavailable - allow_trading_without_account_state=true",
                )
            else:
                return RiskCheck(
                    name="max_daily_loss",
                    passed=False,
                    limit_value=self.limits.max_daily_loss_usd,
                    current_value=Decimal("0"),
                    reason="Account state unavailable - reject (fail-closed). Set allow_trading_without_account_state=true to override (UNSAFE).",
                )

        # Daily loss is negative PnL
        daily_loss = abs(min(account_state.daily_pnl_usd, Decimal("0")))
        passed = daily_loss <= self.limits.max_daily_loss_usd
        return RiskCheck(
            name="max_daily_loss",
            passed=passed,
            limit_value=self.limits.max_daily_loss_usd,
            current_value=daily_loss,
            reason=f"Daily loss ${daily_loss:.2f} exceeds max ${self.limits.max_daily_loss_usd:.2f}" if not passed else None,
        )

    def _check_drawdown(self, account_state: AccountState) -> RiskCheck:
        """Check maximum drawdown (when data available)."""
        if not account_state.is_data_available():
            # FAIL CLOSED by default - reject when account state unavailable
            if self.limits.allow_trading_without_account_state:
                # UNSAFE OVERRIDE - only for controlled simulation/testing
                return RiskCheck(
                    name="max_drawdown",
                    passed=True,
                    limit_value=self.limits.max_drawdown_pct,
                    current_value=Decimal("0"),
                    reason="UNSAFE OVERRIDE: Account state unavailable - allow_trading_without_account_state=true",
                )
            else:
                return RiskCheck(
                    name="max_drawdown",
                    passed=False,
                    limit_value=self.limits.max_drawdown_pct,
                    current_value=Decimal("0"),
                    reason="Account state unavailable - reject (fail-closed). Set allow_trading_without_account_state=true to override (UNSAFE).",
                )

        passed = account_state.current_drawdown_pct <= self.limits.max_drawdown_pct
        return RiskCheck(
            name="max_drawdown",
            passed=passed,
            limit_value=self.limits.max_drawdown_pct,
            current_value=account_state.current_drawdown_pct,
            reason=f"Current drawdown {account_state.current_drawdown_pct:.2f}% exceeds max {self.limits.max_drawdown_pct:.2f}%" if not passed else None,
        )

    def _create_rejected_decision(
        self,
        strategy_decision: StrategyDecision,
        reasons: List[str],
        warnings: List[str],
        primary_reason: str,
    ) -> RiskDecision:
        """Create a REJECTED RiskDecision."""
        return RiskDecision(
            decision=RiskDecisionType.REJECTED,
            source_tid=strategy_decision.source_tid,
            wallet_address=strategy_decision.wallet_address,
            coin=strategy_decision.coin,
            direction=strategy_decision.direction,
            requested_notional=strategy_decision.source_notional,
            approved_notional=Decimal("0"),
            risk_checks=[],
            reasons=reasons,
            warnings=warnings,
            sizing_mode=self.sizing.mode,
            account_equity_at_evaluation=None,
        )

    def get_config_summary(self) -> Dict[str, Any]:
        """Get risk engine configuration summary."""
        return {
            "enabled": self.config.enabled,
            "limits": {
                "max_total_exposure_usd": float(self.limits.max_total_exposure_usd),
                "max_single_trade_notional_usd": float(self.limits.max_single_trade_notional_usd),
                "max_leverage": self.limits.max_leverage,
                "max_exposure_per_asset_pct": float(self.limits.max_exposure_per_asset_pct),
                "max_exposure_per_trader_pct": float(self.limits.max_exposure_per_trader_pct),
                "max_simultaneous_positions": self.limits.max_simultaneous_positions,
                "max_daily_loss_usd": float(self.limits.max_daily_loss_usd),
                "max_drawdown_pct": float(self.limits.max_drawdown_pct),
                "min_account_equity_usd": float(self.limits.min_account_equity_usd),
                "kill_switch_enabled": self.limits.kill_switch_enabled,
            },
            "sizing": {
                "mode": self.sizing.mode.value,
                "fixed_notional_usd": float(self.sizing.fixed_notional_usd),
                "equity_percentage_pct": float(self.sizing.equity_percentage_pct),
                "source_proportion_pct": float(self.sizing.source_proportion_pct),
                "min_trade_notional_usd": float(self.sizing.min_trade_notional_usd),
                "max_trade_notional_usd": float(self.sizing.max_trade_notional_usd),
            },
        }