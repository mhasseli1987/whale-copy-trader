"""
Database package for Whale Copy-Trading Agent.
"""
from whale_agent.database.connection import (
    Base,
    get_engine,
    get_session_factory,
    get_session,
    init_db,
    close_db,
)
from whale_agent.database.models import Wallet, Trade, Position, AccountSnapshot
from whale_agent.database.repository import (
    WalletRepository,
    TradeRepository,
    PositionRepository,
    AccountSnapshotRepository,
)

__all__ = [
    "Base",
    "get_engine",
    "get_session_factory",
    "get_session",
    "init_db",
    "close_db",
    "Wallet",
    "Trade",
    "Position",
    "AccountSnapshot",
    "WalletRepository",
    "TradeRepository",
    "PositionRepository",
    "AccountSnapshotRepository",
]