"""
Database models for Whale Copy-Trading Agent.
"""
from __future__ import annotations
from datetime import datetime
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