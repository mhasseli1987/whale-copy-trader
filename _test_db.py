import asyncio
import os
import sys

os.environ["DATABASE_URL"] = "postgresql://whale_copy_trader_user:9eTXPOB4vZPAIxzEszf3o5E3roFM0BuE@dpg-dbb98ae7bikc73ffsve0-a/whale_copy_trader"
sys.path.insert(0, "src")

from whale_agent.database.connection import get_engine, init_db, close_db

async def main():
    e = get_engine()
    print("engine:", e)
    await init_db()
    print("init_db ok")
    await close_db()
    print("closed ok")

asyncio.run(main())