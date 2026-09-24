"""
Ingestion service: fetches data from Hyperliquid and stores to database + raw JSON.
"""
from __future__ import annotations
import asyncio
import time
from pathlib import Path
from typing import List, Optional
from datetime import datetime, timezone
import orjson

from whale_agent.ingestion.hyperliquid_client import HyperliquidClient, Trade, MarketInfo, parse_markets
from whale_agent.config import get_config
from whale_agent.database import get_session, WalletRepository, TradeRepository, PositionRepository, AccountSnapshotRepository


class IngestionService:
    """Fetches and caches raw data from Hyperliquid, persists to database."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.cfg = get_config()
        self.data_dir = data_dir or Path("data/raw")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._client: Optional[HyperliquidClient] = None

    async def __aenter__(self) -> IngestionService:
        self._client = HyperliquidClient()
        await self._client.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._client:
            await self._client.__aexit__(exc_type, exc_val, exc_tb)

    def _timestamp_ms(self) -> int:
        return int(time.time() * 1000)

    def _save_json(self, prefix: str, data: dict) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        path = self.data_dir / f"{prefix}_{ts}.json"
        path.write_bytes(orjson.dumps(data, option=orjson.OPT_INDENT_2))
        return path

    # ---------- One-shot fetches with DB persistence ----------

    async def fetch_markets(self) -> List[MarketInfo]:
        """Fetch all perpetual markets."""
        assert self._client is not None
        meta = await self._client.get_meta()
        markets = parse_markets(meta)
        self._save_json("markets", {"meta": meta, "parsed": [m.__dict__ for m in markets]})
        return markets

    async def fetch_all_mids(self) -> dict:
        """Fetch all mid prices."""
        assert self._client is not None
        mids = await self._client.get_all_mids()
        self._save_json("all_mids", mids)
        return mids

    async def fetch_user_state(self, wallet: str) -> dict:
        """Fetch user's current state (positions, margin) and persist to DB."""
        assert self._client is not None
        state = await self._client.get_user_state(wallet)
        timestamp = self._timestamp_ms()
        data = {
            "wallet": wallet,
            "timestamp": timestamp,
            "margin_summary": state.margin_summary,
            "asset_positions": state.asset_positions,
        }
        self._save_json(f"user_state_{wallet[:8]}", data)

        # Persist to database
        async with get_session() as session:
            wallet_repo = WalletRepository(session)
            pos_repo = PositionRepository(session)
            snap_repo = AccountSnapshotRepository(session)

            wallet_obj = await wallet_repo.get_or_create(wallet)
            await pos_repo.upsert_positions(state.asset_positions, wallet_obj.id, timestamp)
            await snap_repo.insert_snapshot(wallet_obj.id, state.margin_summary, timestamp)

        return data

    async def fetch_user_fills(self, wallet: str, start_time: Optional[int] = None) -> List[Trade]:
        """Fetch user's trade history and persist to DB."""
        assert self._client is not None
        trades = await self._client.get_user_fills(wallet, start_time)
        timestamp = self._timestamp_ms()
        data = {
            "wallet": wallet,
            "timestamp": timestamp,
            "start_time": start_time,
            "trades": [t.__dict__ for t in trades],
        }
        self._save_json(f"user_fills_{wallet[:8]}", data)

        # Persist to database
        if trades:
            async with get_session() as session:
                wallet_repo = WalletRepository(session)
                trade_repo = TradeRepository(session)

                wallet_obj = await wallet_repo.get_or_create(wallet)
                inserted = await trade_repo.upsert_trades(trades, wallet_obj.id)
                from loguru import logger
                logger.info(f"Inserted {inserted} new trades for {wallet[:10]}... (total fetched: {len(trades)})")

        return trades

    async def fetch_recent_trades(self, coin: str, limit: int = 100) -> List[Trade]:
        """Fetch recent trades for a coin."""
        assert self._client is not None
        trades = await self._client.get_recent_trades(coin, limit)
        data = {
            "coin": coin,
            "timestamp": self._timestamp_ms(),
            "trades": [t.__dict__ for t in trades],
        }
        self._save_json(f"recent_trades_{coin}", data)
        return trades

    async def fetch_l2_book(self, coin: str) -> dict:
        """Fetch L2 orderbook."""
        assert self._client is not None
        book = await self._client.get_l2_book(coin)
        data = {"coin": coin, "timestamp": self._timestamp_ms(), "book": book}
        self._save_json(f"l2_book_{coin}", data)
        return book

    # ---------- Continuous ingestion ----------

    async def run_snapshot_loop(self, wallets: List[str], interval_sec: Optional[int] = None) -> None:
        """Periodically snapshot user states for tracked wallets."""
        interval = interval_sec or self.cfg.ingestion.snapshot_interval_sec
        assert self._client is not None

        while True:
            start = time.time()
            for wallet in wallets:
                try:
                    await self.fetch_user_state(wallet)
                except Exception as e:
                    from loguru import logger
                    logger.error(f"Snapshot failed for {wallet}: {e}")

            elapsed = time.time() - start
            sleep_time = max(0, interval - elapsed)
            await asyncio.sleep(sleep_time)

    async def run_trade_history_backfill(
        self,
        wallets: List[str],
        lookback_days: Optional[int] = None,
    ) -> None:
        """Backfill trade history for wallets."""
        lookback = lookback_days or self.cfg.ingestion.initial_lookback_days
        start_time = int((time.time() - lookback * 86400) * 1000)

        for wallet in wallets:
            try:
                await self.fetch_user_fills(wallet, start_time)
            except Exception as e:
                from loguru import logger
                logger.error(f"Backfill failed for {wallet}: {e}")