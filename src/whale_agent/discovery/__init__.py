"""
Discovery package for Whale Copy-Trading Agent.
"""
from whale_agent.discovery.discovery import (
    WalletCandidate,
    WalletDiscoveryProvider,
    DatabaseDiscoveryProvider,
    ConfiguredDiscoveryProvider,
    WalletDiscovery,
)

__all__ = [
    "WalletCandidate",
    "WalletDiscoveryProvider",
    "DatabaseDiscoveryProvider",
    "ConfiguredDiscoveryProvider",
    "WalletDiscovery",
]