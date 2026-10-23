"""
Database models for Whale Copy-Trading Agent.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import (
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from whale_agent.database.connection import Base


class Wallet(Base):
    """Tracked wallet addresses."""
    __tablename__ = "wallets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    address: Mapped[str] = mapped_column(String(66), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)

    # Relationships
    trades: Mapped[list["Trade"]] = relationship(back_populates="wallet", lazy="dynamic")
    positions: Mapped[list["Position"]] = relationship(back_populates="wallet", lazy="dynamic")
    snapshots: Mapped[list["AccountSnapshot"]] = relationship(back_populates="wallet", lazy="dynamic")
    portfolio_states: Mapped[list["PortfolioState"]] = relationship(back_populates="wallet", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<Wallet(address={self.address[:10]}...)>"


class Trade(Base):
    """Normalized Hyperliquid fill/trade data."""
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    coin: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    timestamp: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)  # ms since epoch
    side: Mapped[str] = mapped_column(String(1), nullable=False)  # "B" or "A"
    price: Mapped[float] = mapped_column(Float, nullable=False)
    size: Mapped[float] = mapped_column(Float, nullable=False)
    notional_value: Mapped[float] = mapped_column(Float, nullable=False)
    tid: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    raw_data: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # JSON raw response
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    wallet: Mapped["Wallet"] = relationship(back_populates="trades")

    # Constraints
    __table_args__ = (
        UniqueConstraint("tid", name="uq_trades_tid"),
        Index("ix_trades_wallet_timestamp", "wallet_id", "timestamp"),
        Index("ix_trades_coin_timestamp", "coin", "timestamp"),
    )

    def __repr__(self) -> str:
        return f"<Trade(tid={self.tid}, coin={self.coin}, side={self.side}, sz={self.size})>"


class Position(Base):
    """Open positions from account state snapshots."""
    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    coin: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    size: Mapped[float] = mapped_column(Float, nullable=False)  # signed: positive=long, negative=short
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    leverage: Mapped[int] = mapped_column(Integer, nullable=False)
    position_value: Mapped[float] = mapped_column(Float, nullable=False)
    unrealized_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    margin_type: Mapped[str] = mapped_column(String(20), nullable=False)  # "isolated" or "cross"
    snapshot_time: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    raw_data: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    wallet: Mapped["Wallet"] = relationship(back_populates="positions")

    __table_args__ = (
        Index("ix_positions_wallet_coin", "wallet_id", "coin"),
        Index("ix_positions_wallet_snapshot", "wallet_id", "snapshot_time"),
    )

    def __repr__(self) -> str:
        return f"<Position(coin={self.coin}, size={self.size}, lev={self.leverage}x)>"


class AccountSnapshot(Base):
    """Account state snapshots (margin summary, equity)."""
    __tablename__ = "account_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_value: Mapped[float] = mapped_column(Float, nullable=False)
    total_margin_used: Mapped[float] = mapped_column(Float, nullable=False)
    total_ntl_pos: Mapped[float] = mapped_column(Float, nullable=False)
    total_raw_usd: Mapped[float] = mapped_column(Float, nullable=False)
    snapshot_time: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    raw_data: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    wallet: Mapped["Wallet"] = relationship(back_populates="snapshots")

    __table_args__ = (
        Index("ix_snapshots_wallet_time", "wallet_id", "snapshot_time"),
    )

    def __repr__(self) -> str:
        return f"<AccountSnapshot(wallet={self.wallet_id}, equity={self.account_value:.2f})>"


class ProcessedTid(Base):
    """Processed transaction IDs for duplicate protection (Stage 10)."""
    __tablename__ = "processed_tids"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tid: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    coin: Mapped[str] = mapped_column(String(20), nullable=False)
    wallet_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    wallet: Mapped["Wallet"] = relationship()

    __table_args__ = (
        UniqueConstraint("tid", name="uq_processed_tids_tid"),
        Index("ix_processed_tids_wallet", "wallet_id"),
    )

    def __repr__(self) -> str:
        return f"<ProcessedTid(tid={self.tid}, coin={self.coin})>"


@dataclass
class PortfolioState(Base):
    """Persistent paper trading portfolio state for Stage 14."""
    __tablename__ = "portfolio_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    wallet: Mapped["Wallet"] = relationship(back_populates="portfolio_states")
    
    # Portfolio identity
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    starting_equity_usd: Mapped[float] = mapped_column(Float, nullable=False)
    cash_usd: Mapped[float] = mapped_column(Float, nullable=False)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    unrealized_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    total_exposure_usd: Mapped[float] = mapped_column(Float, nullable=False)
    trade_count: Mapped[int] = mapped_column(Integer, nullable=False)
    winning_trades: Mapped[int] = mapped_column(Integer, nullable=False)
    losing_trades: Mapped[int] = mapped_column(Integer, nullable=False)
    last_update_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    
    # JSON serialized state for complex fields
    open_positions_data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON serialized dict
    closed_positions_data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON serialized list
    orders_data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON serialized dict
    seen_tids_data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON serialized set
    
    # Metadata
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    
    __table_args__ = (
        Index("ix_portfolio_states_wallet_session", "wallet_id", "session_id"),
        Index("ix_portfolio_states_wallet_updated", "wallet_id", "updated_at"),
    )

    def __repr__(self) -> str:
        return f"<PortfolioState(wallet={self.wallet_id}, session={self.session_id}, equity={self.starting_equity_usd:.2f})>"

    def to_dict(self) -> dict:
        """Convert to dictionary for easy access."""
        import json
        from decimal import Decimal
        
        def default_serializer(obj):
            if isinstance(obj, Decimal):
                return float(obj)
            elif isinstance(obj, set):
                return list(obj)
            raise TypeError(f"Type {type(obj)} not serializable")
        
        return {
            "starting_equity_usd": self.starting_equity_usd,
            "cash_usd": self.cash_usd,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl,
            "total_exposure_usd": self.total_exposure_usd,
            "trade_count": self.trade_count,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "last_update_ms": self.last_update_ms,
            "open_positions_data": json.loads(self.open_positions_data) if self.open_positions_data else {},
            "closed_positions_data": json.loads(self.closed_positions_data) if self.closed_positions_data else [],
            "orders_data": json.loads(self.orders_data) if self.orders_data else {},
            "seen_tids_data": json.loads(self.seen_tids_data) if self.seen_tids_data else set(),
        }

    @classmethod
    def from_dict(cls, wallet_id: int, session_id: str, data: dict) -> "PortfolioState":
        """Create PortfolioState from dictionary."""
        import json
        from decimal import Decimal
        
        def default_serializer(obj):
            if isinstance(obj, Decimal):
                return float(obj)
            elif isinstance(obj, set):
                return list(obj)
            raise TypeError(f"Type {type(obj)} not serializable")
        
        return cls(
            wallet_id=wallet_id,
            session_id=session_id,
            starting_equity_usd=data["starting_equity_usd"],
            cash_usd=data["cash_usd"],
            realized_pnl=data["realized_pnl"],
            unrealized_pnl=data["unrealized_pnl"],
            total_exposure_usd=data["total_exposure_usd"],
            trade_count=data["trade_count"],
            winning_trades=data["winning_trades"],
            losing_trades=data["losing_trades"],
            last_update_ms=data["last_update_ms"],
            open_positions_data=json.dumps(data["open_positions_data"], default=default_serializer),
            closed_positions_data=json.dumps(data["closed_positions_data"], default=default_serializer),
            orders_data=json.dumps(data["orders_data"], default=default_serializer),
            seen_tids_data=json.dumps(data["seen_tids_data"], default=default_serializer),
            # Must be set explicitly: leaving it None makes SQLAlchemy send
            # NULL on UPDATE and the NOT NULL constraint rejects the save.
            updated_at=datetime.now(timezone.utc),
        )