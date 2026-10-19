"""
Database repository operations.
"""
from __future__ import annotations
from typing import Optional, List, TYPE_CHECKING
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from whale_agent.database.models import Wallet, Trade, Position, AccountSnapshot, ProcessedTid, PortfolioState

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


class PortfolioStateRepository:
    """Portfolio state persistence for Stage 14."""
    
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
    
    async def save(self, portfolio_state: PortfolioState) -> None:
        """Save portfolio state to database."""
        self.session.add(portfolio_state)
        await self.session.flush()
    
    async def get_latest_by_wallet(self, wallet_id: int) -> Optional[PortfolioState]:
        """Get the latest portfolio state for a wallet."""
        from sqlalchemy import select, desc
        result = await self.session.execute(
            select(PortfolioState)
            .where(PortfolioState.wallet_id == wallet_id)
            .order_by(desc(PortfolioState.updated_at))
            .limit(1)
        )
        return result.scalar_one_or_none()
    
    async def get_by_session(self, wallet_id: int, session_id: str) -> Optional[PortfolioState]:
        """Get portfolio state by wallet and session ID."""
        result = await self.session.execute(
            select(PortfolioState)
            .where(
                PortfolioState.wallet_id == wallet_id,
                PortfolioState.session_id == session_id
            )
        )
        return result.scalar_one_or_none()
    
    async def exists(self, wallet_id: int, session_id: str) -> bool:
        """Check if portfolio state exists for wallet and session."""
        state = await self.get_by_session(wallet_id, session_id)
        return state is not None
    
    async def get_all_sessions_by_wallet(self, wallet_id: int) -> List[str]:
        """Get all session IDs for a wallet."""
        from sqlalchemy import select, distinct
        result = await self.session.execute(
            select(distinct(PortfolioState.session_id))
            .where(PortfolioState.wallet_id == wallet_id)
        )
        return list(result.scalars().all())
    
    async def cleanup_old_sessions(self, wallet_id: int, keep_sessions: List[str]) -> int:
        """Delete portfolio states for a wallet except the ones to keep."""
        from sqlalchemy import delete
        # First get all existing session IDs
        existing_sessions = await self.get_all_sessions_by_wallet(wallet_id)
        # Delete those not in keep_sessions
        sessions_to_delete = set(existing_sessions) - set(keep_sessions)
        
        if not sessions_to_delete:
            return 0
        
        delete_stmt = delete(PortfolioState).where(
            PortfolioState.wallet_id == wallet_id,
            PortfolioState.session_id.in_(list(sessions_to_delete))
        )
        result = await self.session.execute(delete_stmt)
        await self.session.flush()
        return result.rowcount or 0


class ProcessedTidRepository:
    """Processed TID CRUD operations for duplicate protection (Stage 10)."""
    
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
    
    async def is_processed(self, tid: int) -> bool:
        """Check if a TID has been processed."""
        result = await self.session.execute(select(ProcessedTid).where(ProcessedTid.tid == tid))
        return result.scalar_one_or_none() is not None
    
    async def mark_processed(self, tid: int, coin: str, wallet_id: int) -> bool:
        """Mark a TID as processed. Returns True if newly inserted."""
        # Check if already exists
        existing = await self.is_processed(tid)
        if existing:
            return False
        
        try:
            processed_tid = ProcessedTid(
                tid=tid,
                coin=coin,
                wallet_id=wallet_id,
            )
            self.session.add(processed_tid)
            await self.session.flush()
            return True
        except IntegrityError:
            await self.session.rollback()
            return False
    
    async def load_all_tids(self) -> List[int]:
        """Load all processed TIDs from database."""
        result = await self.session.execute(select(ProcessedTid.tid))
        return [row[0] for row in result.fetchall()]