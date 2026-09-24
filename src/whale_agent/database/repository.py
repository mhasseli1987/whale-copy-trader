"""
Database repository operations.
"""
from __future__ import annotations
from typing import Optional, List, TYPE_CHECKING
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from whale_agent.database.models import Wallet, Trade, Position, AccountSnapshot

if TYPE_CHECKING:
    from whale_agent.ingestion.hyperliquid_client import Trade as HLTrade


class WalletRepository:
    """Wallet CRUD operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create(self, address: str) -> Wallet:
        """Get wallet by address or create if not exists."""
        result = await self.session.execute(select(Wallet).where(Wallet.address == address))
        wallet = result.scalar_one_or_none()
        if wallet is None:
            wallet = Wallet(address=address)
            self.session.add(wallet)
            await self.session.flush()
        return wallet

    async def get_by_address(self, address: str) -> Optional[Wallet]:
        result = await self.session.execute(select(Wallet).where(Wallet.address == address))
        return result.scalar_one_or_none()

    async def get_all_active(self) -> List[Wallet]:
        result = await self.session.execute(select(Wallet).where(Wallet.is_active == True))
        return list(result.scalars().all())

    async def set_active(self, address: str, active: bool) -> Optional[Wallet]:
        wallet = await self.get_by_address(address)
        if wallet:
            wallet.is_active = active
            await self.session.flush()
        return wallet


class TradeRepository:
    """Trade/Fill CRUD operations with duplicate handling."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_trades(self, trades: List[HLTrade], wallet_id: int) -> int:
        """
        Insert trades, ignoring duplicates (by tid).
        Returns count of newly inserted trades.
        """
        inserted = 0
        for t in trades:
            # Check if trade with this tid already exists
            existing = await self.get_by_tid(t.tid)
            if existing:
                continue
            
            try:
                trade = Trade(
                    wallet_id=wallet_id,
                    coin=t.coin,
                    timestamp=t.time,
                    side=t.side,
                    price=t.px,
                    size=t.sz,
                    notional_value=t.px * t.sz,
                    tid=t.tid,
                    raw_data=None,
                )
                self.session.add(trade)
                await self.session.flush()
                inserted += 1
            except IntegrityError:
                # Race condition: another process inserted same tid
                await self.session.rollback()
                continue
        return inserted

    async def get_by_tid(self, tid: int) -> Optional[Trade]:
        result = await self.session.execute(select(Trade).where(Trade.tid == tid))
        return result.scalar_one_or_none()

    async def get_by_wallet(self, wallet_id: int, limit: int = 1000) -> List[Trade]:
        result = await self.session.execute(
            select(Trade).where(Trade.wallet_id == wallet_id).order_by(Trade.timestamp.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def get_by_wallet_and_coin(self, wallet_id: int, coin: str, limit: int = 1000) -> List[Trade]:
        result = await self.session.execute(
            select(Trade)
            .where(Trade.wallet_id == wallet_id, Trade.coin == coin)
            .order_by(Trade.timestamp.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def count_by_wallet(self, wallet_id: int) -> int:
        from sqlalchemy import func
        result = await self.session.execute(
            select(func.count(Trade.id)).where(Trade.wallet_id == wallet_id)
        )
        return result.scalar_one()


class PositionRepository:
    """Position CRUD operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_positions(self, positions: List[dict], wallet_id: int, snapshot_time: int) -> int:
        """Insert positions from account state snapshot."""
        inserted = 0
        for p in positions:
            # Parse position data from Hyperliquid format
            pos_data = p.get("position", {})
            coin = pos_data.get("coin", "")
            if not coin:
                continue
                
            pos = Position(
                wallet_id=wallet_id,
                coin=coin,
                size=float(pos_data.get("szi", 0)),
                entry_price=float(pos_data.get("entryPx", 0)),
                leverage=int(pos_data.get("leverage", {}).get("value", 1)) if isinstance(pos_data.get("leverage"), dict) else 1,
                position_value=float(pos_data.get("positionValue", 0)),
                unrealized_pnl=float(pos_data.get("unrealizedPnl", 0)),
                margin_type=pos_data.get("leverage", {}).get("type", "cross") if isinstance(pos_data.get("leverage"), dict) else "cross",
                snapshot_time=snapshot_time,
                raw_data=None,
            )
            self.session.add(pos)
            inserted += 1
        if inserted > 0:
            await self.session.flush()
        return inserted

    async def get_latest_by_wallet(self, wallet_id: int) -> List[Position]:
        # Get latest snapshot time
        from sqlalchemy import select, func
        subq = select(func.max(Position.snapshot_time)).where(Position.wallet_id == wallet_id)
        latest_time = await self.session.scalar(subq)
        if latest_time is None:
            return []
        result = await self.session.execute(
            select(Position).where(Position.wallet_id == wallet_id, Position.snapshot_time == latest_time)
        )
        return list(result.scalars().all())


class AccountSnapshotRepository:
    """Account snapshot CRUD operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def insert_snapshot(
        self,
        wallet_id: int,
        margin_summary: dict,
        snapshot_time: int,
    ) -> AccountSnapshot:
        snap = AccountSnapshot(
            wallet_id=wallet_id,
            account_value=float(margin_summary.get("accountValue", 0)),
            total_margin_used=float(margin_summary.get("totalMarginUsed", 0)),
            total_ntl_pos=float(margin_summary.get("totalNtlPos", 0)),
            total_raw_usd=float(margin_summary.get("totalRawUsd", 0)),
            snapshot_time=snapshot_time,
            raw_data=None,
        )
        self.session.add(snap)
        await self.session.flush()
        return snap

    async def get_latest(self, wallet_id: int) -> Optional[AccountSnapshot]:
        result = await self.session.execute(
            select(AccountSnapshot)
            .where(AccountSnapshot.wallet_id == wallet_id)
            .order_by(AccountSnapshot.snapshot_time.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()