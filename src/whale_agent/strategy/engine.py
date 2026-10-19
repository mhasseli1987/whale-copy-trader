"""
Strategy engine - deterministic decision-making for copy-trading signals.
Stage 6 implementation.
"""
from __future__ import annotations
from typing import Optional, List, Dict, Any
from datetime import datetime
from decimal import Decimal

from whale_agent.analytics.metrics import TraderAnalytics
from whale_agent.ranking.ranking import TraderRanking
from whale_agent.analytics.reconstruction import ClosedTrade, Fill, Direction
from whale_agent.database.models import Position
from whale_agent.strategy.models import (
    StrategyDecision,
    StrategyConfig,
    Decision,
    Action,
    DuplicateTracker,
)


class StrategyEngine:
    """
    Deterministic strategy engine for evaluating trader trades.

    Evaluates whether a newly detected trader trade meets configured strategy
    conditions and produces COPY_CANDIDATE or REJECT signals.

    Features:
    - Deterministic filtering based on trader ranking/eligibility
    - Configurable trade size, asset, and timing filters
    - Duplicate protection and rapid-fire trade prevention
    - Position context awareness for add/reduce/close/reverse actions
    - No LLM involvement - 100% deterministic
    """

    def __init__(self) -> None:
        """Initialize the StrategyEngine with configuration."""
        self.config = StrategyConfig.from_config()
        self.duplicate_tracker = DuplicateTracker()
        self.processed_tids: set[int] = set()
        self.last_signal_time: Dict[str, int] = {}

    def evaluate_trade(
        self,
        trade: ClosedTrade,
        analytics: TraderAnalytics,
        ranking: TraderRanking,
        wallet_address: str,
        existing_positions: List[Position],
        source_fill: Optional[Fill] = None,
    ) -> StrategyDecision:
        """
        Evaluate a trader trade against strategy criteria.

        Args:
            trade: The reconstructed closed trade to evaluate
            analytics: Trader analytics from Stage 3
            ranking: Trader ranking from Stage 5
            wallet_address: Source trader wallet address
            existing_positions: Current open positions for this wallet
            source_fill: Optional source fill data

        Returns:
            StrategyDecision: COPY_CANDIDATE or REJECT with detailed reasoning
        """
        reasons: List[str] = []
        filters: Dict[str, Any] = {}

        # Validate core input data
        validation_result = self._validate_inputs(
            trade, analytics, ranking, wallet_address
        )
        reasons.extend(validation_result["reasons"])
        filters.update(validation_result["filters"])
        if not validation_result["valid"]:
            return self._create_reject_decision(
                trade, wallet_address, reasons, filters,
                analytics, ranking
            )

        # Check duplicate and rapid-fire protection
        duplicate_result = self._check_duplicates(trade, wallet_address, filters)
        reasons.extend(duplicate_result["reasons"])
        filters.update(duplicate_result["filters"])
        if not duplicate_result["valid"]:
            return self._create_reject_decision(
                trade, wallet_address, reasons, filters,
                analytics, ranking
            )

        # Apply strategy filters
        filter_result = self._apply_strategy_filters(
            trade, analytics, ranking, wallet_address,
            existing_positions, filters
        )
        reasons.extend(filter_result["reasons"])
        filters.update(filter_result["filters"])

        if not filter_result["valid"]:
            return self._create_reject_decision(
                trade, wallet_address, reasons, filters,
                analytics, ranking
            )

        # Determine position action if eligible
        position_action = self._determine_position_action(
            trade, analytics, ranking, wallet_address,
            existing_positions, filters
        )

        if position_action is None:
            reasons.append("No suitable position action found")
            return self._create_reject_decision(
                trade, wallet_address, reasons, filters,
                analytics, ranking
            )

        # All checks passed - create COPY_CANDIDATE signal
        decision = StrategyDecision(
            decision=Decision.COPY_CANDIDATE,
            wallet_address=wallet_address,
            source_tid=trade.wallet_id,
            coin=trade.coin,
            direction="LONG" if trade.direction == Direction.LONG else "SHORT",
            source_price=trade.exit_price,
            source_size=trade.quantity,
            source_notional=trade.quantity * trade.exit_price,
            timestamp=trade.exit_time,
            reasons=reasons,
            filters=filters,
            source_analytics=analytics,
            source_ranking=ranking,
            source_trade=trade,
            source_fill=source_fill,
            current_position=existing_positions[0] if existing_positions else None,
            existing_positions=existing_positions,
            position_action=position_action,
            trader_score=ranking.final_score,
            trader_confidence=ranking.sample_confidence,
        )

        # Record the last signal time for cooldown tracking
        self.last_signal_time[wallet_address] = trade.exit_time

        self._record_successful_decision(decision)
        return decision

    def _validate_inputs(
        self,
        trade: ClosedTrade,
        analytics: TraderAnalytics,
        ranking: TraderRanking,
        wallet_address: str,
    ) -> Dict[str, Any]:
        """Validate input data and return validation result."""
        reasons: List[str] = []
        filters: Dict[str, Any] = {}

        # Check for None values
        if trade is None:
            reasons.append("Missing trade data")
            return {"valid": False, "reasons": reasons, "filters": filters}

        if analytics is None:
            reasons.append("Missing analytics data")
            return {"valid": False, "reasons": reasons, "filters": filters}

        if ranking is None:
            reasons.append("Missing ranking data")
            return {"valid": False, "reasons": reasons, "filters": filters}

        # Verify wallet identity: trade.wallet_id and ranking.wallet_id are the DB
        # integer ids of the *source trader*; they must refer to the same wallet.
        if str(trade.wallet_id) != str(ranking.wallet_id):
            reasons.append(
                f"Wallet ID mismatch: trade has {trade.wallet_id}, "
                f"ranking has {ranking.wallet_id}"
            )
            filters["wallet_id_mismatch"] = True
            return {"valid": False, "reasons": reasons, "filters": filters}

        # The caller-provided wallet_address must match the ranked wallet address.
        if ranking.wallet_address and wallet_address.lower() != ranking.wallet_address.lower():
            reasons.append("Wallet address does not match ranking wallet")
            filters["wallet_address_mismatch"] = True
            return {"valid": False, "reasons": reasons, "filters": filters}

        # Add validation filters
        filters["input_validated"] = True
        filters["trade_valid"] = trade is not None
        filters["analytics_valid"] = analytics is not None
        filters["ranking_valid"] = ranking is not None

        return {"valid": True, "reasons": reasons, "filters": filters}

    def _check_duplicates(
        self,
        trade: ClosedTrade,
        wallet_address: str,
        existing_filters: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Check for duplicate trades, cooldown and rapid-fire protection."""
        reasons: List[str] = []
        filters = existing_filters.copy()
        cooldown_sec = self.config.cooldown_seconds

        # Check duplicate TID (this should happen BEFORE cooldown to prevent multiple trades from same source)
        # Key: the real fill TID when available — NOT wallet_id (wallet-level
        # keying wrongly rejected every 2nd+ trade from the same wallet).
        fills = getattr(trade, "entry_fills", None) or []
        trade_key = fills[-1].tid if fills else trade.wallet_id
        if self.config.duplicate_policy == "reject_same_tid":
            if trade_key in self.processed_tids:
                reasons.append("Duplicate trade ID rejected")
                filters["duplicate_tid"] = True
                filters["duplicate_tid_rejected"] = True
                return {"valid": False, "reasons": reasons, "filters": filters}

        # Cooldown: reject trades from the same wallet arriving too soon after the
        # last accepted signal. This is non-permanent - once the cooldown elapses,
        # subsequent legitimate trades are evaluated normally again.
        if self.config.rapid_trade_policy == "cooldown":
            last_time = self.last_signal_time.get(wallet_address)
            if last_time is not None:
                elapsed_sec = (trade.exit_time - last_time) / 1000.0
                if elapsed_sec < cooldown_sec:
                    reasons.append(
                        f"Trade within cooldown window ({elapsed_sec:.1f}s < {cooldown_sec}s)"
                    )
                    filters["cooldown_active"] = True
                    filters["cooldown_rejected"] = True
                    filters["elapsed_seconds"] = elapsed_sec
                    return {"valid": False, "reasons": reasons, "filters": filters}

        # Check rapid-fire trades
        if self.config.rapid_trade_policy != "none":
            if self.duplicate_tracker.is_rapid_trade(wallet_address, trade.exit_time):
                reasons.append("Rapid-fire trade protection")
                filters["rapid_trade_detected"] = True
                filters["rapid_trade_rejected"] = True
                return {"valid": False, "reasons": reasons, "filters": filters}

        # Record this trade (only for valid decisions, not rejections)
        # This happens AFTER all checks to ensure valid trades are tracked
        self.processed_tids.add(trade_key)
        self.duplicate_tracker.record_tid(trade_key)

        # Add duplicate filter info (now showing the current state after recording)
        filters["duplicate_tid"] = trade_key in self.processed_tids
        filters["rapid_trade_detected"] = False

        return {"valid": True, "reasons": reasons, "filters": filters}

    def _apply_strategy_filters(
        self,
        trade: ClosedTrade,
        analytics: TraderAnalytics,
        ranking: TraderRanking,
        wallet_address: str,
        existing_positions: List[Position],
        existing_filters: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Apply all deterministic strategy filters."""
        reasons: List[str] = []
        filters = existing_filters.copy()

        # Trader eligibility filters
        if ranking.final_score < self.config.min_trader_score:
            reasons.append(
                f"Trader score {ranking.final_score:.3f} below minimum {self.config.min_trader_score}"
            )
            filters["trader_score_below_minimum"] = True

        if ranking.sample_confidence < self.config.min_sample_confidence:
            reasons.append(
                f"Trader confidence {ranking.sample_confidence:.3f} below minimum {self.config.min_sample_confidence}"
            )
            filters["trader_confidence_below_minimum"] = True

        # Trade size filters
        trade_notional = trade.quantity * trade.exit_price
        if trade_notional < self.config.min_trade_notional:
            reasons.append(
                f"Trade notional {trade_notional:.2f} below minimum {self.config.min_trade_notional}"
            )
            filters["trade_notional_below_minimum"] = True

        if trade_notional > self.config.max_trade_notional:
            reasons.append(
                f"Trade notional {trade_notional:.2f} above maximum {self.config.max_trade_notional}"
            )
            filters["trade_notional_above_maximum"] = True

        # Asset filters
        if self.config.supported_assets and trade.coin not in self.config.supported_assets:
            reasons.append(f"Asset {trade.coin} not in supported assets list")
            filters["asset_not_supported"] = True

        if trade.coin in self.config.blocked_assets:
            reasons.append(f"Asset {trade.coin} is blocked")
            filters["asset_blocked"] = True

        # Position context filters
        if existing_positions:
            position = existing_positions[0]
            if position.coin == trade.coin:
                if position.size > 0 and trade.direction != Direction.LONG:
                    reasons.append("Cannot add to short position with long trade")
                    filters["position_mismatch"] = True
                elif position.size < 0 and trade.direction != Direction.SHORT:
                    reasons.append("Cannot add to long position with short trade")
                    filters["position_mismatch"] = True

        # Add filter info
        filters["trader_score"] = ranking.final_score
        filters["trader_confidence"] = ranking.sample_confidence
        filters["trade_notional"] = trade_notional
        filters["asset_supported"] = (
            not self.config.supported_assets or trade.coin in self.config.supported_assets
        ) and trade.coin not in self.config.blocked_assets

        # Determine if all filters passed
        all_filters_passed = all([
            ranking.final_score >= self.config.min_trader_score,
            ranking.sample_confidence >= self.config.min_sample_confidence,
            trade_notional >= self.config.min_trade_notional,
            trade_notional <= self.config.max_trade_notional,
            not self.config.supported_assets or trade.coin in self.config.supported_assets,
            trade.coin not in self.config.blocked_assets,
        ])

        return {
            "valid": all_filters_passed,
            "reasons": reasons,
            "filters": filters,
        }

    def _determine_position_action(
        self,
        trade: ClosedTrade,
        analytics: TraderAnalytics,
        ranking: TraderRanking,
        wallet_address: str,
        existing_positions: List[Position],
        existing_filters: Dict[str, Any],
    ) -> Optional[Action]:
        """Determine the appropriate position action based on trade and context."""
        # Check if strategy is enabled
        if not self.config.enabled:
            return None

        # Find existing position for this coin
        existing_position = None
        for pos in existing_positions:
            if pos.coin == trade.coin:
                existing_position = pos
                break

        trade_notional = trade.quantity * trade.exit_price

        # No existing position - try to open new position
        if existing_position is None:
            if self.config.allow_position_adds and trade_notional >= self.config.position_add_min_notional:
                action = Action.OPEN_LONG if trade.direction == Direction.LONG else Action.OPEN_SHORT
                existing_filters["position_action"] = action.value
                return action

        # Has existing position - determine action
        if existing_position is not None:
            existing_size = existing_position.size
            is_long_position = existing_size > 0
            is_short_position = existing_size < 0

            # Trade direction matches position direction - consider adding
            if (trade.direction == Direction.LONG and is_long_position) or (
                trade.direction == Direction.SHORT and is_short_position
            ):
                if self.config.allow_position_adds and trade_notional >= self.config.position_add_min_notional:
                    # Check if adding would exceed max size multiplier
                    trade_size = abs(trade.quantity)
                    current_size = abs(existing_size)
                    max_allowed_size = current_size * self.config.position_add_max_size_multiplier

                    if trade_size <= (max_allowed_size - current_size):
                        action = Action.ADD_TO_LONG if trade.direction == Direction.LONG else Action.ADD_TO_SHORT
                        existing_filters["position_action"] = action.value
                        return action

            # Trade direction reverses position - consider reversal
            if self.config.allow_direction_reversals:
                if (trade.direction == Direction.LONG and is_short_position) or (
                    trade.direction == Direction.SHORT and is_long_position
                ):
                    action = Action.REVERSE
                    existing_filters["position_action"] = action.value
                    return action

            # Consider reducing position
            if self.config.allow_position_reduces:
                if trade_notional >= self.config.position_reduce_min_notional:
                    action = Action.REDUCE_LONG if is_long_position else Action.REDUCE_SHORT
                    existing_filters["position_action"] = action.value
                    return action

            # Consider closing position
            if self.config.allow_position_closes:
                if trade_notional >= self.config.position_reduce_min_notional:
                    action = Action.CLOSE
                    existing_filters["position_action"] = action.value
                    return action

        return None

    def _create_reject_decision(
        self,
        trade: ClosedTrade,
        wallet_address: str,
        reasons: List[str],
        filters: Dict[str, Any],
        analytics: Optional[TraderAnalytics] = None,
        ranking: Optional[TraderRanking] = None,
    ) -> StrategyDecision:
        """Create a REJECT decision with detailed reasoning."""
        decision = StrategyDecision(
            decision=Decision.REJECT,
            wallet_address=wallet_address,
            source_tid=trade.wallet_id,
            coin=trade.coin,
            direction="LONG" if trade.direction == Direction.LONG else "SHORT",
            source_price=trade.exit_price,
            source_size=trade.quantity,
            source_notional=trade.quantity * trade.exit_price,
            timestamp=trade.exit_time,
            reasons=reasons,
            filters=filters,
            source_analytics=analytics,
            source_ranking=ranking,
            source_trade=trade,
            trader_score=ranking.final_score if ranking else Decimal("0"),
            trader_confidence=ranking.sample_confidence if ranking else Decimal("0"),
        )

        self._record_rejected_decision(decision)
        return decision

    def _record_successful_decision(self, decision: StrategyDecision) -> None:
        """Record successful decisions for tracking."""
        pass  # Can be extended with database persistence later

    def _record_rejected_decision(self, decision: StrategyDecision) -> None:
        """Record rejected decisions for tracking."""
        pass  # Can be extended with database persistence later

    def get_strategy_summary(self) -> Dict[str, Any]:
        """Get a summary of strategy state and configuration."""
        return {
            "config": {
                "enabled": self.config.enabled,
                "min_trader_score": self.config.min_trader_score,
                "min_sample_confidence": self.config.min_sample_confidence,
                "min_trade_notional": self.config.min_trade_notional,
                "max_trade_notional": self.config.max_trade_notional,
                "supported_assets": self.config.supported_assets,
                "blocked_assets": self.config.blocked_assets,
                "duplicate_policy": self.config.duplicate_policy,
                "rapid_trade_policy": self.config.rapid_trade_policy,
                "cooldown_seconds": self.config.cooldown_seconds,
            },
            "stats": {
                "processed_tids_count": len(self.processed_tids),
                "tracked_wallets": len(self.last_signal_time),
            },
        }
