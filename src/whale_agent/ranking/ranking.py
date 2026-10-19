"""
Trader Ranking & Selection - Deterministic evaluation of wallet candidates.

All calculations are deterministic - no AI/LLM involved.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
import math
import statistics


@dataclass
class ComponentScores:
    """Individual component scores (0-1 scale)."""
    performance_score: Decimal
    risk_score: Decimal
    consistency_score: Decimal
    activity_score: Decimal
    data_quality_score: Decimal


@dataclass
class TraderRanking:
    """Complete ranking result for a trader."""
    wallet_id: int
    wallet_address: str
    rank: int
    final_score: Decimal
    sample_confidence: Decimal
    
    # Component scores
    performance_score: Decimal
    risk_score: Decimal
    consistency_score: Decimal
    activity_score: Decimal
    data_quality_score: Decimal
    
    # Raw metrics for transparency
    total_closed_trades: int
    win_rate: Decimal
    profit_factor: Optional[Decimal]
    max_drawdown_pct: Decimal
    avg_return_pct: Decimal
    avg_holding_hours: Decimal
    trades_per_day: Decimal
    observation_days: float
    data_quality_issues: list[str]
    
    # Explanation
    explanation: list[str]


@dataclass
class RankingConfig:
    """Ranking configuration parameters."""
    # Component weights
    performance_weight: float = 0.30
    risk_weight: float = 0.25
    consistency_weight: float = 0.15
    activity_weight: float = 0.15
    data_quality_weight: float = 0.15

    # Sample confidence
    half_life_trades: int = 100
    max_confidence: float = 0.95

    # Normalization caps
    profit_factor_cap: float = 5.0
    max_drawdown_cap: float = 50.0
    avg_return_cap: float = 5.0
    return_std_cap: float = 10.0
    trades_per_day_cap: float = 10.0

    # Eligibility thresholds
    min_closed_trades: int = 10
    min_observation_days: float = 30.0
    max_data_quality_issues: int = 5
    min_trading_days: int = 7

    # Tie-breaking
    tiebreaker_order: list[str] = field(default_factory=lambda: [
        "final_score", "sample_confidence", "total_closed_trades", "wallet_address"
    ])


def _clamp(value: float, min_val: float = 0.0, max_val: float = 1.0) -> float:
    """Clamp value to range [min_val, max_val]."""
    return max(min_val, min(max_val, value))


def _normalize_win_rate(win_rate: Decimal) -> Decimal:
    """
    Normalize win rate (0-100%) to 0-1 scale.
    Linear mapping: 0% -> 0, 100% -> 1
    """
    return (win_rate / Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_profit_factor(profit_factor: Optional[Decimal], cap: float) -> Decimal:
    """
    Normalize profit factor using log scale with cap.
    Formula: log(1 + min(pf, cap)) / log(1 + cap)
    This gives diminishing returns for very high profit factors.
    """
    if profit_factor is None or profit_factor <= 0:
        return Decimal("0")
    
    pf_val = float(profit_factor)
    capped_pf = min(pf_val, cap)
    normalized = math.log(1 + capped_pf) / math.log(1 + cap)
    return Decimal(str(normalized)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_max_drawdown(max_drawdown_pct: Decimal, cap: float) -> Decimal:
    """
    Normalize max drawdown (inverse risk score).
    Lower drawdown -> higher score.
    Formula: 1 - min(dd, cap) / cap
    """
    dd_val = float(max_drawdown_pct)
    if dd_val <= 0:
        return Decimal("1")
    capped_dd = min(dd_val, cap)
    normalized = 1.0 - (capped_dd / cap)
    return Decimal(str(normalized)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_avg_return(avg_return_pct: Decimal, cap: float) -> Decimal:
    """
    Normalize average return per trade.
    Linear mapping with cap: capped_return / cap
    """
    return_val = float(avg_return_pct)
    if return_val <= 0:
        return Decimal("0")
    capped_return = min(return_val, cap)
    normalized = capped_return / cap
    return Decimal(str(normalized)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_consistency(closed_trades: list, return_std_cap: float) -> Decimal:
    """
    Normalize consistency based on return standard deviation.
    Lower std dev -> higher consistency score.
    Formula: 1 - min(std_dev, cap) / cap
    """
    if len(closed_trades) < 2:
        return Decimal("0")
    
    returns = [float(t.return_pct) for t in closed_trades]
    std_dev = statistics.stdev(returns) if len(returns) > 1 else 0.0
    capped_std = min(std_dev, return_std_cap)
    normalized = 1.0 - (capped_std / return_std_cap)
    return Decimal(str(normalized)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_activity(trades_per_day: Decimal, cap: float) -> Decimal:
    """
    Normalize trading activity (trades per day) using log scale.
    Formula: log(1 + min(tpd, cap)) / log(1 + cap)
    """
    tpd_val = float(trades_per_day)
    if tpd_val <= 0:
        return Decimal("0")
    capped_tpd = min(tpd_val, cap)
    normalized = math.log(1 + capped_tpd) / math.log(1 + cap)
    return Decimal(str(normalized)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _calculate_sample_confidence(total_closed_trades: int, half_life: int, max_conf: float) -> Decimal:
    """
    Calculate sample confidence factor.
    
    Formula: min(max_conf, n / (n + half_life))
    
    This gives:
    - Diminishing returns as sample size increases
    - 50% confidence at half_life trades
    - Capped at max_conf to prevent unlimited advantage
    
    Examples with half_life=100, max_conf=0.95:
    - 10 trades: ~9%
    - 50 trades: ~33%
    - 100 trades: ~47.5%
    - 500 trades: ~79%
    - 1000 trades: ~90%
    """
    if total_closed_trades <= 0:
        return Decimal("0")
    
    n = float(total_closed_trades)
    confidence = n / (n + half_life)
    confidence = min(confidence, max_conf)
    return Decimal(str(confidence)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _normalize_data_quality(
    issues: list[str],
    missing_timestamps: int,
    invalid_prices: int,
    zero_quantities: int,
    duplicate_fills: int,
    max_issues: int,
    observation_days: Optional[float],
    min_observation_days: float
) -> Decimal:
    """
    Normalize data quality to 0-1 scale.
    
    Considers:
    - Total issues (reconstruction + fill-level)
    - Observation period adequacy
    """
    total_issues = (
        len(issues) +
        missing_timestamps +
        invalid_prices +
        zero_quantities +
        duplicate_fills
    )
    
    # Issue penalty: linear, capped at max_issues
    issue_score = 1.0 - min(total_issues / max_issues, 1.0) if max_issues > 0 else 1.0
    
    # Observation period score
    obs_score = 1.0
    if observation_days is not None and min_observation_days > 0:
        obs_score = min(observation_days / min_observation_days, 1.0)
    
    # Combine (weighted average)
    final_score = (issue_score * 0.7) + (obs_score * 0.3)
    return Decimal(str(final_score)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _calculate_component_scores(
    analytics,
    closed_trades: list,
    config: RankingConfig
) -> ComponentScores:
    """Calculate all component scores from analytics."""
    
    # Performance score: win_rate (40%) + profit_factor (40%) + avg_return (20%)
    win_rate_norm = _normalize_win_rate(analytics.win_rate)
    pf_norm = _normalize_profit_factor(analytics.profit_factor, config.profit_factor_cap)
    avg_return_norm = _normalize_avg_return(analytics.avg_return_pct, config.avg_return_cap)
    
    performance_score = (
        win_rate_norm * Decimal("0.4") +
        pf_norm * Decimal("0.4") +
        avg_return_norm * Decimal("0.2")
    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    
    # Risk score: inverse of drawdown (70%) + inverse of consecutive losses (30%)
    dd_norm = _normalize_max_drawdown(analytics.max_drawdown_pct, config.max_drawdown_cap)
    max_losses = 10  # reasonable cap for consecutive losses
    consec_loss_norm = Decimal("1") - (Decimal(str(analytics.consecutive_losses)) / Decimal(str(max_losses)))
    consec_loss_norm = _clamp(consec_loss_norm)
    
    risk_score = (
        dd_norm * Decimal("0.7") +
        consec_loss_norm * Decimal("0.3")
    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    
    # Consistency score: based on return std dev
    consistency_score = _normalize_consistency(closed_trades, config.return_std_cap)
    
    # Activity score: trades per day
    activity_score = _normalize_activity(analytics.trades_per_day, config.trades_per_day_cap)
    
    # Data quality score
    dq = analytics.data_quality
    data_quality_score = _normalize_data_quality(
        issues=dq.issues,
        missing_timestamps=dq.missing_timestamps,
        invalid_prices=dq.invalid_prices,
        zero_quantities=dq.zero_quantities,
        duplicate_fills=dq.duplicate_fills,
        max_issues=config.max_data_quality_issues,
        observation_days=dq.observation_days,
        min_observation_days=config.min_observation_days
    )
    
    return ComponentScores(
        performance_score=performance_score,
        risk_score=risk_score,
        consistency_score=consistency_score,
        activity_score=activity_score,
        data_quality_score=data_quality_score
    )


def _generate_explanation(
    analytics,
    components: ComponentScores,
    sample_confidence: Decimal,
    config: RankingConfig
) -> list[str]:
    """Generate deterministic explanation from metrics."""
    explanations = []
    
    # Performance
    if float(components.performance_score) > 0.7:
        explanations.append(f"strong profit factor ({float(analytics.profit_factor):.2f})" if analytics.profit_factor else "positive PnL")
    elif float(components.performance_score) > 0.4:
        explanations.append("moderate performance")
    else:
        explanations.append("weak performance")
    
    # Risk
    if float(components.risk_score) > 0.7:
        explanations.append(f"low max drawdown ({float(analytics.max_drawdown_pct):.1f}%)")
    elif float(components.risk_score) > 0.4:
        explanations.append(f"moderate drawdown ({float(analytics.max_drawdown_pct):.1f}%)")
    else:
        explanations.append(f"high drawdown ({float(analytics.max_drawdown_pct):.1f}%)")
    
    # Consistency
    if float(components.consistency_score) > 0.7:
        explanations.append("consistent returns")
    elif float(components.consistency_score) > 0.4:
        explanations.append("moderately consistent returns")
    else:
        explanations.append("volatile returns")
    
    # Sample confidence
    if float(sample_confidence) > 0.7:
        explanations.append(f"large trade sample ({analytics.total_closed_trades} trades)")
    elif float(sample_confidence) > 0.4:
        explanations.append(f"adequate trade sample ({analytics.total_closed_trades} trades)")
    else:
        explanations.append(f"small trade sample ({analytics.total_closed_trades} trades)")
    
    # Data quality
    if float(components.data_quality_score) > 0.7:
        explanations.append("good data quality")
    elif float(components.data_quality_score) > 0.4:
        explanations.append("acceptable data quality")
    else:
        issues_count = (len(analytics.data_quality.issues) + 
                       analytics.data_quality.missing_timestamps +
                       analytics.data_quality.invalid_prices +
                       analytics.data_quality.zero_quantities +
                       analytics.data_quality.duplicate_fills)
        explanations.append(f"data quality issues ({issues_count} issues)")
    
    return explanations


def rank_candidates(
    candidates_analytics: list[tuple],  # (wallet_id, address, analytics, closed_trades)
    config: Optional[RankingConfig] = None
) -> list[TraderRanking]:
    """
    Rank candidate traders deterministically.
    
    Args:
        candidates_analytics: List of (wallet_id, address, analytics, closed_trades)
        config: Ranking configuration (uses defaults if None)
        
    Returns:
        List of TraderRanking sorted by rank (1 = best)
    """
    if config is None:
        config = RankingConfig()
    
    ranked = []
    
    for wallet_id, address, analytics, closed_trades in candidates_analytics:
        # Skip ineligible
        if analytics.total_closed_trades < config.min_closed_trades:
            continue
        if analytics.data_quality.observation_days and analytics.data_quality.observation_days < config.min_observation_days:
            continue
        
        # Count total data quality issues
        dq = analytics.data_quality
        total_dq_issues = (
            len(dq.issues) +
            dq.missing_timestamps +
            dq.invalid_prices +
            dq.zero_quantities +
            dq.duplicate_fills
        )
        if total_dq_issues > config.max_data_quality_issues:
            continue
        if analytics.data_quality.observation_days and analytics.data_quality.observation_days < config.min_trading_days:
            continue
        
        # Calculate component scores
        components = _calculate_component_scores(analytics, closed_trades, config)
        
        # Sample confidence
        sample_confidence = _calculate_sample_confidence(
            analytics.total_closed_trades,
            config.half_life_trades,
            config.max_confidence
        )
        
        # Weighted final score
        final_score = (
            components.performance_score * Decimal(str(config.performance_weight)) +
            components.risk_score * Decimal(str(config.risk_weight)) +
            components.consistency_score * Decimal(str(config.consistency_weight)) +
            components.activity_score * Decimal(str(config.activity_weight)) +
            components.data_quality_score * Decimal(str(config.data_quality_weight))
        ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        
        # Apply sample confidence as a multiplier on final score
        # This ensures low-sample traders don't rank artificially high
        confidence_adjusted_score = (final_score * sample_confidence).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        
        # Generate explanation
        explanation = _generate_explanation(analytics, components, sample_confidence, config)
        
        ranked.append(TraderRanking(
            wallet_id=wallet_id,
            wallet_address=address,
            rank=0,  # Will be set after sorting
            final_score=confidence_adjusted_score,
            sample_confidence=sample_confidence,
            performance_score=components.performance_score,
            risk_score=components.risk_score,
            consistency_score=components.consistency_score,
            activity_score=components.activity_score,
            data_quality_score=components.data_quality_score,
            total_closed_trades=analytics.total_closed_trades,
            win_rate=analytics.win_rate,
            profit_factor=analytics.profit_factor,
            max_drawdown_pct=analytics.max_drawdown_pct,
            avg_return_pct=analytics.avg_return_pct,
            avg_holding_hours=analytics.avg_holding_hours,
            trades_per_day=analytics.trades_per_day,
            observation_days=analytics.data_quality.observation_days or 0.0,
            data_quality_issues=analytics.data_quality.issues,
            explanation=explanation
        ))
    
    # Sort by final_score desc, then sample_confidence desc, then trades desc, then address
    def sort_key(r: TraderRanking):
        return (
            -float(r.final_score),
            -float(r.sample_confidence),
            -r.total_closed_trades,
            r.wallet_address
        )
    
    ranked.sort(key=sort_key)
    
    # Assign ranks (1-indexed, ties get same rank)
    if ranked:
        ranked[0].rank = 1
        for i in range(1, len(ranked)):
            prev = ranked[i-1]
            curr = ranked[i]
            if (curr.final_score == prev.final_score and 
                curr.sample_confidence == prev.sample_confidence and
                curr.total_closed_trades == prev.total_closed_trades):
                curr.rank = prev.rank
            else:
                curr.rank = i + 1
    
    return ranked