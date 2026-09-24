"""
Analytics service - high-level interface for trader analytics.
"""
from __future__ import annotations
from typing import Optional, List
from decimal import Decimal

from whale_agent.database import get_session, TradeRepository
from whale_agent.analytics.reconstruction import Fill
from whale_agent.analytics.metrics import analyze_wallet, TraderAnalytics, DataQuality


class AnalyticsService:
    """Service for calculating trader performance analytics."""

    async def analyze_wallet_by_id(self, wallet_id: int) -> TraderAnalytics:
        """Analyze a wallet by database ID."""
        async with get_session() as session:
            trade_repo = TradeRepository(session)
            trades = await trade_repo.get_by_wallet(wallet_id)
            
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
            
            return analyze_wallet(fills)

    async def analyze_wallet_by_address(self, address: str) -> TraderAnalytics:
        """Analyze a wallet by address."""
        from whale_agent.database import WalletRepository
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            wallet = await wallet_repo.get_by_address(address)
            if not wallet:
                raise ValueError(f"Wallet not found: {address}")
            return await self.analyze_wallet_by_id(wallet.id)

    async def get_all_wallet_analytics(self, min_trades: int = 10) -> List[TraderAnalytics]:
        """Get analytics for all wallets with minimum trades."""
        from whale_agent.database import WalletRepository, TradeRepository
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            trade_repo = TradeRepository(session)
            
            wallets = await wallet_repo.get_all_active()
            results = []
            
            for wallet in wallets:
                trades = await trade_repo.get_by_wallet(wallet.id)
                if len(trades) >= min_trades:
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
                    analytics = analyze_wallet(fills)
                    results.append(analytics)
            
            return results