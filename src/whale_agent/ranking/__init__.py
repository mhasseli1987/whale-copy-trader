"""
Ranking package for Whale Copy-Trading Agent.
"""
from whale_agent.ranking.ranking import (
    TraderRanking,
    ComponentScores,
    RankingConfig,
    rank_candidates,
    _normalize_win_rate,
    _normalize_profit_factor,
    _normalize_max_drawdown,
    _normalize_avg_return,
    _normalize_consistency,
    _normalize_activity,
    _calculate_sample_confidence,
    _normalize_data_quality,
    _calculate_component_scores,
    _generate_explanation,
)
from whale_agent.ranking.service import TraderRankingService

__all__ = [
    "TraderRanking",
    "ComponentScores",
    "RankingConfig",
    "rank_candidates",
    "TraderRankingService",
    "_normalize_win_rate",
    "_normalize_profit_factor",
    "_normalize_max_drawdown",
    "_normalize_avg_return",
    "_normalize_consistency",
    "_normalize_activity",
    "_calculate_sample_confidence",
    "_normalize_data_quality",
    "_calculate_component_scores",
    "_generate_explanation",
]