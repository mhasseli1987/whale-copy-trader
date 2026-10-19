import asyncio, json
import websockets

async def main():
    async with websockets.connect('wss://api.hyperliquid.xyz/ws', ping_interval=20, ping_timeout=10) as ws:
        await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": "BTC"}}))
        n = 0
        while n < 3:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if msg.get('channel') == 'trades':
                data = msg['data']
                print('COUNT:', len(data))
                print('ITEM_KEYS:', sorted(data[0].keys()))
                print('HAS_user:', 'user' in data[0], '| HAS_users:', 'users' in data[0])
                print('SAMPLE:', json.dumps(data[0])[:600])
                n += 1
            else:
                print('OTHER_CHANNEL:', msg.get('channel'), str(msg.get('data'))[:200])

asyncio.run(main())
