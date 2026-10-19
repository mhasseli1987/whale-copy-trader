"""
Unit tests for wallet discovery and candidate filtering.
All tests use deterministic fixtures - no live API.
"""
from __future__ import annotations
import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, patch, MagicMock

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.discovery.discovery import (
    WalletCandidate,
    WalletDiscoveryProvider,
    DatabaseDiscoveryProvider,
    ConfiguredDiscoveryProvider,
    WalletDiscovery,
)
from whale_agent.analytics.reconstruction import Fill
from whale_agent.analytics.metrics import analyze_wallet
from whale_agent.database import WalletRepository, TradeRepository, get_session
from whale_agent.database.models import Wallet, Trade


# =============================================================================
# Test Fixtures
# =============================================================================

def make_fill(tid: int, wallet_id: int, coin: str, timestamp: int, side: str, price: float, size: float) -> Fill:
    """Create a Fill object for testing."""
    return Fill(
        tid=tid,
        wallet_id=wallet_id,
        coin=coin,
        timestamp=timestamp,
        side=side,
        price=Decimal(str(price)),
        size=Decimal(str(size)),
        notional_value=Decimal(str(price * size)),
    )


def make_analytics(fills: list[Fill]):
    """Create analytics from fills."""
    return analyze_wallet(fills)


def make_mock_wallet(wallet_id: int, address: str) -> Wallet:
    """Create a mock wallet object."""
    wallet = MagicMock(spec=Wallet)
    wallet.id = wallet_id
    wallet.address = address
    wallet.is_active = True
    return wallet


def make_mock_trade(trade_id: int, wallet_id: int, coin: str, tid: int, timestamp: int, side: str, price: float, size: float, notional: float) -> Trade:
    """Create a mock trade object."""
    trade = MagicMock(spec=Trade)
    trade.id = trade_id
    trade.wallet_id = wallet_id
    trade.coin = coin
    trade.tid = tid
    trade.timestamp = timestamp
    trade.side = side
    trade.price = price
    trade.size = size
    trade.notional_value = notional
    return trade


class MockDiscoveryContext:
    """Context manager to mock all database dependencies for _analyze_candidate."""
    
    def __init__(self, fills: list[Fill], wallet_id: int = 1, wallet_address: str = "0x123"):
        self.fills = fills
        self.wallet_id = wallet_id
        self.wallet_address = wallet_address
        self.mock_session = None
        self.mock_wallet_repo = None
        self.mock_trade_repo = None
        self.mock_get_session = None
        self.mock_wallet_repo_class = None
        self.mock_trade_repo_class = None
        self.mock_analyze = None
    
    def __enter__(self):
        # Create mock trades from fills
        mock_trades = []
        for i, f in enumerate(self.fills):
            mock_trades.append(make_mock_trade(
                trade_id=i + 1,
                wallet_id=self.wallet_id,
                coin=f.coin,
                tid=f.tid,
                timestamp=f.timestamp,
                side=f.side,
                price=float(f.price),
                size=float(f.size),
                notional=float(f.notional_value)
            ))
        
        # Set up mocks
        self.mock_session = AsyncMock()
        self.mock_wallet_repo = AsyncMock()
        self.mock_trade_repo = AsyncMock()
        
        mock_wallet = make_mock_wallet(self.wallet_id, self.wallet_address)
        self.mock_wallet_repo.get_or_create.return_value = mock_wallet
        self.mock_trade_repo.get_by_wallet.return_value = mock_trades
        
        # Patch the database module functions/classes - the function imports from whale_agent.database
        self.mock_get_session = patch('whale_agent.database.get_session')
        self.mock_wallet_repo_class = patch('whale_agent.database.WalletRepository')
        self.mock_trade_repo_class = patch('whale_agent.database.TradeRepository')
        self.mock_analyze = patch('whale_agent.analytics.analyze_wallet')
        
        mock_get_session_cm = self.mock_get_session.__enter__()
        mock_get_session_cm.return_value.__aenter__.return_value = self.mock_session
        
        self.mock_wallet_repo_class.__enter__().return_value = self.mock_wallet_repo
        self.mock_trade_repo_class.__enter__().return_value = self.mock_trade_repo
        
        mock_analyze_fn = self.mock_analyze.__enter__()
        analytics = make_analytics(self.fills)
        mock_analyze_fn.return_value = analytics
        
        return self
    
    def __exit__(self, *args):
        self.mock_get_session.__exit__(*args)
        self.mock_wallet_repo_class.__exit__(*args)
        self.mock_trade_repo_class.__exit__(*args)
        self.mock_analyze.__exit__(*args)


# =============================================================================
# Discovery Provider Tests
# =============================================================================

class TestConfiguredDiscoveryProvider:
    """Tests for ConfiguredDiscoveryProvider."""

    @pytest.mark.asyncio
    async def test_configured_discovery_returns_addresses(self):
        """Test that configured provider returns configured addresses."""
        addresses = ["0x123", "0x456", "0x789"]
        provider = ConfiguredDiscoveryProvider(addresses)
        
        result = await provider.discover_wallets()
        
        assert result == ["0x123", "0x456", "0x789"]
    
    @pytest.mark.asyncio
    async def test_configured_discovery_lowercases_addresses(self):
        """Test that addresses are lowercased."""
        addresses = ["0xABC", "0xDEF"]
        provider = ConfiguredDiscoveryProvider(addresses)
        
        result = await provider.discover_wallets()
        
        assert result == ["0xabc", "0xdef"]
    
    @pytest.mark.asyncio
    async def test_configured_discovery_empty_list(self):
        """Test empty configured list."""
        provider = ConfiguredDiscoveryProvider([])
        
        result = await provider.discover_wallets()
        
        assert result == []


class TestDatabaseDiscoveryProvider:
    """Tests for DatabaseDiscoveryProvider (mocked)."""

    @pytest.mark.asyncio
    async def test_database_discovery_filters_by_min_fills(self):
        """Test database provider filters wallets by minimum fills."""
        provider = DatabaseDiscoveryProvider(min_fills=10)
        
        # Mock database session and repositories
        mock_session = AsyncMock()
        mock_wallet_repo = AsyncMock()
        mock_trade_repo = AsyncMock()
        
        # Mock wallets
        wallet1 = MagicMock(id=1, address="0x111")
        wallet2 = MagicMock(id=2, address="0x222")
        wallet3 = MagicMock(id=3, address="0x333")
        
        mock_wallet_repo.get_all_active.return_value = [wallet1, wallet2, wallet3]
        mock_trade_repo.count_by_wallet.side_effect = [5, 15, 20]  # wallet1 has 5, wallet2 has 15, wallet3 has 20
        
        with patch('whale_agent.database.get_session') as mock_get_session:
            mock_get_session.return_value.__aenter__.return_value = mock_session
            with patch('whale_agent.database.WalletRepository', return_value=mock_wallet_repo):
                with patch('whale_agent.database.TradeRepository', return_value=mock_trade_repo):
                    result = await provider.discover_wallets()
        
        assert result == ["0x222", "0x333"]  # Only wallets with >= 10 fills


# =============================================================================
# Candidate Filtering Tests
# =============================================================================

class TestWalletDiscoveryFiltering:
    """Tests for candidate filtering logic."""

    def _create_test_fills(self, wallet_id: int = 1):
        """Create test fills for a wallet."""
        day_ms = 86400000  # 1 day in milliseconds
        return [
            # Trade 1: Winning long
            make_fill(1, wallet_id, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, wallet_id, "BTC", 1000000 + 1*day_ms, "A", 51000, 0.1),
            # Trade 2: Losing long
            make_fill(3, wallet_id, "BTC", 1000000 + 2*day_ms, "B", 52000, 0.1),
            make_fill(4, wallet_id, "BTC", 1000000 + 3*day_ms, "A", 51000, 0.1),
            # Trade 3: Winning short
            make_fill(5, wallet_id, "BTC", 1000000 + 4*day_ms, "A", 51000, 0.1),
            make_fill(6, wallet_id, "BTC", 1000000 + 5*day_ms, "B", 50000, 0.1),
            # Trade 4: Winning long
            make_fill(7, wallet_id, "ETH", 1000000 + 6*day_ms, "B", 3000, 1.0),
            make_fill(8, wallet_id, "ETH", 1000000 + 7*day_ms, "A", 3100, 1.0),
            # Trade 5: Losing long
            make_fill(9, wallet_id, "ETH", 1000000 + 8*day_ms, "B", 3200, 1.0),
            make_fill(10, wallet_id, "ETH", 1000000 + 9*day_ms, "A", 3100, 1.0),
        ]

    @pytest.mark.asyncio
    async def test_sufficient_data_wallet(self):
        """Test wallet with sufficient data passes filters."""
        fills = self._create_test_fills()
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "SUFFICIENT_DATA"
        assert candidate.total_fills == 10
        assert candidate.total_closed_trades >= 3
        assert "BTC" in candidate.traded_assets
        assert "ETH" in candidate.traded_assets

    @pytest.mark.asyncio
    async def test_insufficient_fills_rejected(self):
        """Test wallet with insufficient fills is rejected."""
        fills = [
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000000, "A", 51000, 0.1),
        ]
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is None

    @pytest.mark.asyncio
    async def test_insufficient_closed_trades_rejected(self):
        """Test wallet with insufficient closed trades is INSUFFICIENT_DATA."""
        # Create fills that don't close properly (open position at end)
        fills = [
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            # No closing fill
        ]
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 1
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 0.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "INSUFFICIENT_DATA"

    @pytest.mark.asyncio
    async def test_insufficient_observation_period(self):
        """Test wallet with short observation period is COLLECTING_DATA."""
        fills = [
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000000, "A", 51000, 0.1),
        ]
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 1
        discovery.min_closed_trades = 1
        discovery.min_observation_days = 30.0  # 30 days required
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "COLLECTING_DATA"

    @pytest.mark.asyncio
    async def test_data_quality_issues_rejected(self):
        """Test wallet with too many data quality issues is rejected."""
        day_ms = 86400000
        fills = [
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 1000000 + day_ms, "A", 51000, 0.1),
            make_fill(3, 1, "BTC", 1000000 + 2*day_ms, "B", 50000, 0.1),
            make_fill(4, 1, "BTC", 1000000 + 3*day_ms, "A", 51000, 0.1),
            make_fill(5, 1, "BTC", 1000000 + 4*day_ms, "B", 50000, 0.1),
            make_fill(6, 1, "BTC", 1000000 + 5*day_ms, "A", 51000, 0.1),
            make_fill(7, 1, "BTC", 1000000 + 6*day_ms, "B", 50000, 0.1),
            make_fill(8, 1, "BTC", 1000000 + 7*day_ms, "A", 51000, 0.1),
            # Add data quality issues
            make_fill(9, 1, "BTC", 0, "B", 50000, 0.1),  # Missing timestamp
            make_fill(10, 1, "BTC", 1000000 + 8*day_ms, "A", 0, 0.1),   # Invalid price
            make_fill(11, 1, "BTC", 1000000 + 9*day_ms, "B", 50000, 0),  # Zero quantity
            make_fill(11, 1, "BTC", 1000000 + 10*day_ms, "A", 52000, 0.1), # Duplicate tid
        ]
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 1
        discovery.min_closed_trades = 1
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 2
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "INSUFFICIENT_DATA"

    @pytest.mark.asyncio
    async def test_inactive_wallet(self):
        """Test wallet with no recent activity is INACTIVE."""
        fills = [
            make_fill(1, 1, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, 1, "BTC", 2000000, "A", 51000, 0.1),
        ]
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 1
        discovery.min_closed_trades = 1
        discovery.min_observation_days = 0
        discovery.min_trading_days = 10  # Need 10 days of activity
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        # With only 1ms between trades, it's less than 10 days
        assert candidate is not None
        assert candidate.state == "INACTIVE"

    @pytest.mark.asyncio
    async def test_multiple_wallets_independent(self):
        """Test multiple wallets are evaluated independently."""
        fills1 = self._create_test_fills(1)
        fills2 = self._create_test_fills(2)
        
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        with MockDiscoveryContext(fills1, wallet_id=1, wallet_address="0x111") as ctx:
            candidates = await discovery._analyze_candidate("0x111")
        
        with MockDiscoveryContext(fills2, wallet_id=2, wallet_address="0x222") as ctx:
            candidates2 = await discovery._analyze_candidate("0x222")
        
        assert candidates is not None
        assert candidates2 is not None
        assert candidates.address == "0x111"
        assert candidates2.address == "0x222"


# =============================================================================
# Duplicate Wallet Handling Tests
# =============================================================================

class TestDuplicateWalletHandling:
    """Tests for duplicate wallet prevention and refresh."""

    @pytest.mark.asyncio
    async def test_duplicate_wallet_not_duplicated(self):
        """Test that discovering same wallet twice doesn't create duplicates."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        fills = self._create_test_fills()
        
        with MockDiscoveryContext(fills) as ctx:
            candidate1 = await discovery._analyze_candidate("0x123")
        
        with MockDiscoveryContext(fills) as ctx:
            candidate2 = await discovery._analyze_candidate("0x123")
        
        assert candidate1 is not None
        assert candidate2 is not None
        assert candidate1.address == candidate2.address
    
    def _create_test_fills(self, wallet_id: int = 1):
        day_ms = 86400000
        return [
            make_fill(1, wallet_id, "BTC", 1000000, "B", 50000, 0.1),
            make_fill(2, wallet_id, "BTC", 1000000 + day_ms, "A", 51000, 0.1),
            make_fill(3, wallet_id, "BTC", 1000000 + 2*day_ms, "B", 52000, 0.1),
            make_fill(4, wallet_id, "BTC", 1000000 + 3*day_ms, "A", 51000, 0.1),
            make_fill(5, wallet_id, "BTC", 1000000 + 4*day_ms, "A", 51000, 0.1),
            make_fill(6, wallet_id, "BTC", 1000000 + 5*day_ms, "B", 50000, 0.1),
            make_fill(7, wallet_id, "ETH", 1000000 + 6*day_ms, "B", 3000, 1.0),
            make_fill(8, wallet_id, "ETH", 1000000 + 7*day_ms, "A", 3100, 1.0),
            make_fill(9, wallet_id, "ETH", 1000000 + 8*day_ms, "B", 3200, 1.0),
            make_fill(10, wallet_id, "ETH", 1000000 + 9*day_ms, "A", 3100, 1.0),
        ]

    @pytest.mark.asyncio
    async def test_refresh_candidate_updates_state(self):
        """Test refreshing a candidate updates its state."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        # Use the class's _create_test_fills which now spans 9 days
        fills = self._create_test_fills()
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery.refresh_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "SUFFICIENT_DATA"


# =============================================================================
# Candidate State Tests
# =============================================================================

class TestCandidateStates:
    """Tests for candidate state transitions."""

    @pytest.mark.asyncio
    async def test_state_sufficient_data(self):
        """Test SUFFICIENT_DATA state."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        
        fills = [
            make_fill(i, 1, "BTC", 1000000 + i*86400000, "B" if i%2==1 else "A", 50000, 0.1)
            for i in range(1, 11)
        ]
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "SUFFICIENT_DATA"

    @pytest.mark.asyncio
    async def test_state_collecting_data(self):
        """Test COLLECTING_DATA state (insufficient observation period)."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 30.0  # 30 days required
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        # 10 fills spanning only 1 day - should be COLLECTING_DATA (insufficient observation period)
        day_ms = 86400000
        fills = [
            make_fill(i, 1, "BTC", 1000000 + (i//2)*day_ms, "B" if i%2==1 else "A", 50000, 0.1)
            for i in range(1, 11)
        ]
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "COLLECTING_DATA"

    @pytest.mark.asyncio
    async def test_state_insufficient_data_few_trades(self):
        """Test INSUFFICIENT_DATA state (too few closed trades)."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 5
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        # 10 fills spanning 9 days but only 1 closed trade (need 5)
        # Use all BUY fills to create open positions (no closes)
        day_ms = 86400000
        fills = [
            make_fill(i, 1, "BTC", 1000000 + i*day_ms, "B", 50000, 0.1)
            for i in range(1, 11)
        ]
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "INSUFFICIENT_DATA"

    @pytest.mark.asyncio
    async def test_state_insufficient_data_quality(self):
        """Test INSUFFICIENT_DATA state (too many data quality issues)."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 2
        discovery.min_trading_days = 3
        
        # 10 good fills spanning 9 days + 4 bad ones = 14 fills, 4 quality issues (>2)
        day_ms = 86400000
        fills = [
            make_fill(i, 1, "BTC", 1000000 + i*day_ms, "B" if i%2==1 else "A", 50000, 0.1)
            for i in range(1, 11)
        ]
        # Add data quality issues
        fills.extend([
            make_fill(11, 1, "BTC", 0, "B", 50000, 0.1),  # Missing timestamp
            make_fill(12, 1, "BTC", 1000000 + 11*day_ms, "A", 0, 0.1),   # Invalid price
            make_fill(13, 1, "BTC", 1000000 + 12*day_ms, "B", 50000, 0),  # Zero quantity
            make_fill(13, 1, "BTC", 1000000 + 13*day_ms, "A", 52000, 0.1), # Duplicate tid
        ])
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "INSUFFICIENT_DATA"

    @pytest.mark.asyncio
    async def test_state_inactive(self):
        """Test INACTIVE state (no recent activity)."""
        discovery = WalletDiscovery()
        discovery.providers = []
        discovery.min_fills = 10
        discovery.min_closed_trades = 3
        discovery.min_observation_days = 7.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 10  # Need 10 days of activity
        
        # 10 fills spanning 8 days (sufficient for min_observation_days=7)
        # but less than min_trading_days=10, and with enough closed trades
        day_ms = 86400000
        fills = [
            make_fill(i, 1, "BTC", 1000000 + i*day_ms, "B" if i%2==1 else "A", 50000, 0.1)
            for i in range(1, 11)
        ]
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "INACTIVE"


# =============================================================================
# Invalid Address Tests
# =============================================================================

class TestInvalidAddresses:
    """Tests for invalid wallet address handling."""

    @pytest.mark.asyncio
    async def test_invalid_address_handled_gracefully(self):
        """Test that invalid addresses don't crash."""
        discovery = WalletDiscovery()
        discovery.providers = []
        
        # Empty fills should return None
        with MockDiscoveryContext([]) as ctx:
            candidate = await discovery._analyze_candidate("")
        
        # Should handle gracefully (returns None for empty fills)
        assert candidate is None


# =============================================================================
# Empty Discovery Result Tests
# =============================================================================

class TestEmptyDiscovery:
    """Tests for empty discovery results."""

    @pytest.mark.asyncio
    async def test_discover_and_filter_empty(self):
        """Test discovery with no providers returns empty list."""
        discovery = WalletDiscovery()
        discovery.providers = []
        
        candidates = await discovery.discover_and_filter()
        
        assert candidates == []

    @pytest.mark.asyncio
    async def test_provider_failure_handled_gracefully(self):
        """Test that provider failures don't crash discovery."""
        provider = AsyncMock()
        provider.discover_wallets = AsyncMock(side_effect=Exception("Provider failed"))
        provider.name = MagicMock(return_value="failing")
        
        discovery = WalletDiscovery()
        discovery.providers = [provider]
        
        candidates = await discovery.discover_and_filter()
        
        assert candidates == []


# =============================================================================
# Configurable Thresholds Tests
# =============================================================================

class TestConfigurableThresholds:
    """Tests that thresholds are configurable."""

    @pytest.mark.asyncio
    async def test_thresholds_from_config(self):
        """Test that discovery reads thresholds from config."""
        discovery = WalletDiscovery()
        
        # Config should have been loaded
        assert discovery.min_fills == 50  # from config.yaml
        assert discovery.min_closed_trades == 10
        assert discovery.min_observation_days == 30.0
        assert discovery.max_data_quality_issues == 5
        assert discovery.min_trading_days == 7

    @pytest.mark.asyncio
    async def test_thresholds_can_be_overridden(self):
        """Test that thresholds can be overridden for testing."""
        discovery = WalletDiscovery()
        discovery.min_fills = 5
        discovery.min_closed_trades = 2
        discovery.min_observation_days = 5.0
        discovery.max_data_quality_issues = 5
        discovery.min_trading_days = 3
        
        # 6 fills spanning 5 days - enough for observation and closed trades
        day_ms = 86400000
        fills = [
            make_fill(i, 1, "BTC", 1000000 + i*day_ms, "B" if i%2==1 else "A", 50000, 0.1)
            for i in range(1, 7)
        ]
        
        with MockDiscoveryContext(fills) as ctx:
            candidate = await discovery._analyze_candidate("0x123")
        
        assert candidate is not None
        assert candidate.state == "SUFFICIENT_DATA"


# =============================================================================
# Run
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])