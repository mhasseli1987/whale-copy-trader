"""
Wallet Discovery - Pluggable interface for discovering Hyperliquid wallet candidates.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from decimal import Decimal


@dataclass
class WalletCandidate:
    """A discovered wallet candidate with basic activity info."""
    address: str
    first_observed_ms: int
    last_observed_ms: int
    total_fills: int
    total_closed_trades: int
    traded_assets: list[str]
    observation_days: float
    data_quality_issues: list[str]
    state: str  # DISCOVERED, COLLECTING_DATA, SUFFICIENT_DATA, INSUFFICIENT_DATA, INACTIVE
    
    @property
    def first_observed(self) -> datetime:
        return datetime.fromtimestamp(self.first_observed_ms / 1000, tz=timezone.utc)
    
    @property
    def last_observed(self) -> datetime:
        return datetime.fromtimestamp(self.last_observed_ms / 1000, tz=timezone.utc)


class WalletDiscoveryProvider(ABC):
    """Abstract base for wallet discovery providers."""
    
    @abstractmethod
    async def discover_wallets(self) -> list[str]:
        """Return list of wallet addresses to evaluate."""
        pass
    
    @abstractmethod
    def name(self) -> str:
        """Provider identifier."""
        pass


class DatabaseDiscoveryProvider(WalletDiscoveryProvider):
    """Discover wallets already stored in the database."""
    
    def __init__(self, min_fills: int = 1) -> None:
        self.min_fills = min_fills
    
    def name(self) -> str:
        return "database"
    
    async def discover_wallets(self) -> list[str]:
        from whale_agent.database import get_session, WalletRepository, TradeRepository
        
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            trade_repo = TradeRepository(session)
            
            wallets = await wallet_repo.get_all_active()
            addresses = []
            
            for wallet in wallets:
                count = await trade_repo.count_by_wallet(wallet.id)
                if count >= self.min_fills:
                    addresses.append(wallet.address)
            
            return addresses


class ConfiguredDiscoveryProvider(WalletDiscoveryProvider):
    """Discover wallets from explicit configuration."""
    
    def __init__(self, addresses: list[str]) -> None:
        self.addresses = [addr.lower() for addr in addresses]
    
    def name(self) -> str:
        return "configured"
    
    async def discover_wallets(self) -> list[str]:
        return self.addresses


class WalletDiscovery:
    """
    Main discovery orchestrator.
    
    Combines multiple providers, applies filters, and maintains candidate pool.
    
    Current Hyperliquid limitation: There is NO public API endpoint to enumerate
    all active traders. Discovery is limited to:
    1. Wallets already in database (from prior ingestion)
    2. Explicitly configured wallet addresses
    3. Future: external leaderboard/indexer providers
    """
    
    def __init__(self) -> None:
        from whale_agent.config import get_config
        cfg = get_config().discovery
        
        self.providers: list[WalletDiscoveryProvider] = []
        
        if "database" in cfg.providers:
            self.providers.append(DatabaseDiscoveryProvider(min_fills=cfg.min_fills))
        if "configured" in cfg.providers:
            self.providers.append(ConfiguredDiscoveryProvider(cfg.configured_addresses))
        
        self.min_fills = cfg.min_fills
        self.min_closed_trades = cfg.min_closed_trades
        self.min_observation_days = cfg.min_observation_days
        self.max_data_quality_issues = cfg.max_data_quality_issues
        self.min_trading_days = cfg.min_trading_days
    
    async def discover_and_filter(self) -> list[WalletCandidate]:
        """Discover wallets from all providers, apply filters, return candidates."""
        all_addresses = set()
        
        for provider in self.providers:
            try:
                addresses = await provider.discover_wallets()
                all_addresses.update(addr.lower() for addr in addresses)
            except Exception as e:
                from loguru import logger
                logger.warning(f"Discovery provider {provider.name()} failed: {e}")
        
        candidates = []
        for address in all_addresses:
            candidate = await self._analyze_candidate(address)
            if candidate:
                candidates.append(candidate)
        
        return candidates
    
    async def _analyze_candidate(self, address: str) -> Optional[WalletCandidate]:
        """Analyze a single wallet and determine if it passes filters."""
        from whale_agent.database import get_session, WalletRepository, TradeRepository
        from whale_agent.analytics import analyze_wallet, Fill
        from whale_agent.analytics.reconstruction import reconstruct_positions
        from decimal import Decimal
        
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            trade_repo = TradeRepository(session)
            
            # Get or create wallet
            wallet = await wallet_repo.get_or_create(address)
            
            # Get fills
            trades = await trade_repo.get_by_wallet(wallet.id)
            
            if len(trades) < self.min_fills:
                return None
            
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
            
            # Run analytics
            analytics = analyze_wallet(fills)
            
            # Apply filters
            if analytics.total_closed_trades < self.min_closed_trades:
                state = "INSUFFICIENT_DATA"
            else:
                # Count total data quality issues: reconstruction issues + fill-level issues
                dq = analytics.data_quality
                total_dq_issues = (
                    len(dq.issues) +
                    dq.missing_timestamps +
                    dq.invalid_prices +
                    dq.zero_quantities +
                    dq.duplicate_fills
                )
                if total_dq_issues > self.max_data_quality_issues:
                    state = "INSUFFICIENT_DATA"
                elif analytics.data_quality.observation_days and analytics.data_quality.observation_days < self.min_observation_days:
                    state = "COLLECTING_DATA"
                else:
                    state = "SUFFICIENT_DATA"
            
            # Check for inactivity - only applies to wallets with sufficient data
            # A wallet is INACTIVE if it has SUFFICIENT_DATA but the total observation span
            # is less than min_trading_days (meaning it traded briefly then stopped)
            if state == "SUFFICIENT_DATA" and analytics.data_quality.observation_days and analytics.data_quality.observation_days > 0:
                total_observation_days = analytics.data_quality.observation_days
                if total_observation_days < self.min_trading_days:
                    state = "INACTIVE"
            
            traded_assets = list(set(f.coin for f in fills))
            
            return WalletCandidate(
                address=address,
                first_observed_ms=analytics.data_quality.observation_start_ms or 0,
                last_observed_ms=analytics.data_quality.observation_end_ms or 0,
                total_fills=analytics.data_quality.total_fills,
                total_closed_trades=analytics.total_closed_trades,
                traded_assets=traded_assets,
                observation_days=analytics.data_quality.observation_days or 0.0,
                data_quality_issues=analytics.data_quality.issues,
                state=state,
            )
    
    async def refresh_candidate(self, address: str) -> Optional[WalletCandidate]:
        """Refresh a single candidate (used for periodic updates)."""
        return await self._analyze_candidate(address)