"""
Trader Ranking Service - Main entry point for ranking candidates.
"""
from __future__ import annotations
from typing import Optional

from whale_agent.config import get_config
from whale_agent.database import get_session, WalletRepository, TradeRepository
from whale_agent.analytics import analyze_wallet, Fill
from whale_agent.analytics.reconstruction import reconstruct_positions
from whale_agent.ranking.ranking import (
    TraderRanking,
    RankingConfig,
    rank_candidates
)
from whale_agent.discovery.discovery import WalletCandidate, WalletDiscovery
from decimal import Decimal


class TraderRankingService:
    """Service for discovering, analyzing, and ranking traders."""
    
    def __init__(self) -> None:
        cfg = get_config()
        self.ranking_cfg = RankingConfig(
            performance_weight=cfg.ranking.performance_weight,
            risk_weight=cfg.ranking.risk_weight,
            consistency_weight=cfg.ranking.consistency_weight,
            activity_weight=cfg.ranking.activity_weight,
            data_quality_weight=cfg.ranking.data_quality_weight,
            half_life_trades=cfg.ranking.half_life_trades,
            max_confidence=cfg.ranking.max_confidence,
            profit_factor_cap=cfg.ranking.profit_factor_cap,
            max_drawdown_cap=cfg.ranking.max_drawdown_cap,
            avg_return_cap=cfg.ranking.avg_return_cap,
            return_std_cap=cfg.ranking.return_std_cap,
            trades_per_day_cap=cfg.ranking.trades_per_day_cap,
            min_closed_trades=cfg.ranking.min_closed_trades,
            min_observation_days=cfg.ranking.min_observation_days,
            max_data_quality_issues=cfg.ranking.max_data_quality_issues,
            min_trading_days=cfg.ranking.min_trading_days,
            tiebreaker_order=cfg.ranking.tiebreaker_order,
        )
        self.discovery = WalletDiscovery()
    
    async def discover_and_rank(self, limit: Optional[int] = None) -> list[TraderRanking]:
        """
        Discover candidates and rank them.
        
        Args:
            limit: Optional limit on number of results
            
        Returns:
            Ranked list of traders
        """
        # Discover candidates
        candidates = await self.discovery.discover_and_filter()
        
        # Get analytics for each candidate
        candidates_analytics = []
        
        for candidate in candidates:
            analytics, closed_trades = await self._get_analytics(candidate.address)
            if analytics and analytics.total_closed_trades > 0:
                candidates_analytics.append((
                    analytics.wallet_id,
                    candidate.address,
                    analytics,
                    closed_trades
                ))
        
        # Rank
        ranked = rank_candidates(candidates_analytics, self.ranking_cfg)
        
        if limit:
            ranked = ranked[:limit]
        
        return ranked
    
    async def rank_addresses(self, addresses: list[str], limit: Optional[int] = None) -> list[TraderRanking]:
        """
        Rank specific wallet addresses.
        
        Args:
            addresses: List of wallet addresses to rank
            limit: Optional limit on number of results
            
        Returns:
            Ranked list of traders
        """
        candidates_analytics = []
        
        for address in addresses:
            analytics, closed_trades = await self._get_analytics(address)
            if analytics and analytics.total_closed_trades > 0:
                candidates_analytics.append((
                    analytics.wallet_id,
                    address.lower(),
                    analytics,
                    closed_trades
                ))
        
        ranked = rank_candidates(candidates_analytics, self.ranking_cfg)
        
        if limit:
            ranked = ranked[:limit]
        
        return ranked
    
    async def _get_analytics(self, address: str) -> tuple:
        """Get analytics and closed trades for a wallet address."""
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            trade_repo = TradeRepository(session)
            
            # Get wallet
            wallet = await wallet_repo.get_or_create(address)
            
            # Get fills
            trades = await trade_repo.get_by_wallet(wallet.id)
            
            if not trades:
                return None, []
            
            # Convert to Fill objects
            fills = [
                Fill(
                    tid=t.tid,
                    wallet_id=t.wallet_id,
                    coin=t.coin,
                    timestamp=t.timestamp,
                    side=t.side,
                    price=Decimal(str(t.price)),
                    size=Decimal(str(t.size)),
                    notional_value=Decimal(str(t.notional_value)),
                )
                for t in trades
            ]
            
            # Get analytics (this includes reconstruction)
            analytics = analyze_wallet(fills)
            
            # Also get closed trades for consistency scoring
            closed_trades, _, _ = reconstruct_positions(fills)
            
            return analytics, closed_trades