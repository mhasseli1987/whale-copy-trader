"""
Quick test script to verify Hyperliquid ingestion works.
Run: python -m tests.test_ingestion
"""
import asyncio
from pathlib import Path
import sys

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.config import load_config
from whale_agent.ingestion import IngestionService


async def main() -> None:
    # Load config
    load_config()

    async with IngestionService() as svc:
        print("Fetching markets...")
        markets = await svc.fetch_markets()
        print(f"Found {len(markets)} markets")
        for m in markets[:5]:
            print(f"  {m.name}: max_lev={m.max_leverage}, sz_decimals={m.sz_decimals}")

        print("\nFetching all mids...")
        mids = await svc.fetch_all_mids()
        print(f"Mids for {len(mids)} coins")
        for coin in ["BTC", "ETH", "SOL"]:
            if coin in mids:
                print(f"  {coin}: {mids[coin]}")

        print("\nFetching recent BTC trades...")
        trades = await svc.fetch_recent_trades("BTC", limit=10)
        print(f"Got {len(trades)} trades")
        for t in trades[:3]:
            print(f"  {t.side} {t.sz} @ {t.px} (user: {t.user[:8]}...)")

    print("\n✅ Ingestion test passed")


if __name__ == "__main__":
    asyncio.run(main())