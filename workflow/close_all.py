"""بستن همه پوزیشن‌های باز paper در دیتابیس (برای استفاده هنگام توقف ایجنت).

اجرا:
    python workflow/close_all.py            # بستن واقعی با قیمت لحظه‌ای
    python workflow/close_all.py --dry-run  # فقط نمایش، بدون تغییر

ایجنت باید قبل از اجرا متوقف باشد (systemctl stop whale-agent) تا
وضعیت درون حافظه‌اش روی دیتابیس بازنویسی نکند.
فقط جداول portfolio_states تغییر می‌کنند؛ تاریخچه نهنگ‌ها و seen_tids دست‌نخورده می‌ماند.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
MIDS_URL = "https://api.hyperliquid.xyz/info"

# متناسب با execution.paper در config.yaml
FEE_BPS = 2.5
SLIPPAGE_BPS = 5.0


def fetch_mids() -> dict:
    """قیمت لحظه‌ای (mid) همه بازارها از Hyperliquid."""
    try:
        req = urllib.request.Request(
            MIDS_URL,
            data=json.dumps({"type": "allMids"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode())
        mids = payload.get("mids", payload)
        return {str(k): float(v) for k, v in mids.items() if v is not None}
    except Exception as exc:  # noqa: BLE001
        print(f"اخطار: دریافت قیمت لحظه‌ای ناموفق ({exc})؛ از mark_price ذخیره‌شده استفاده می‌شود.")
        return {}


def close_all(dry_run: bool) -> int:
    mids = fetch_mids()
    db = sqlite3.connect(DB_PATH)
    now_ms = int(time.time() * 1000)
    total_closed = 0
    total_pnl = 0.0

    rows = db.execute(
        "SELECT id, session_id, open_positions_data, closed_positions_data FROM portfolio_states"
    ).fetchall()

    for row_id, session_id, open_raw, closed_raw in rows:
        open_pos = json.loads(open_raw) if open_raw else {}
        closed = json.loads(closed_raw) if closed_raw else []
        if not open_pos:
            continue

        session_pnl = 0.0
        newly_closed = []
        wins = losses = 0
        print(f"\nسشن {session_id[:8]}:")
        for coin, pos in list(open_pos.items()):
            qty = float(pos.get("quantity") or 0)
            if qty == 0:
                continue
            entry = float(pos.get("avg_entry_price") or 0)
            mark = mids.get(coin)
            if mark is None:
                mark = float(pos.get("mark_price") or entry)
            slip = mark * (SLIPPAGE_BPS / 10000.0)
            exit_px = (mark - slip) if qty > 0 else (mark + slip)  # خروج در جهت نامساعد
            pnl = (exit_px - entry) * qty if qty > 0 else (entry - exit_px) * abs(qty)
            fee = abs(qty) * exit_px * (FEE_BPS / 10000.0)
            net = pnl - fee
            session_pnl += net
            total_pnl += net
            total_closed += 1
            if net > 0:
                wins += 1
            elif net < 0:
                losses += 1
            direction = "لانگ" if qty > 0 else "شورت"
            print(f"  بسته شد: {coin} ({direction}) | ورود {entry:.4f} → خروج {exit_px:.4f} | سود/زیان خالص {net:+.4f} دلار")

            pos.update(
                quantity=0,
                total_notional=0,
                realized_pnl=float(pos.get("realized_pnl") or 0) + pnl,
                unrealized_pnl=0,
                mark_price=exit_px,
                mark_price_ts=now_ms,
                updated_at=now_ms,
                is_open=False,
            )
            newly_closed.append(pos)
            closed.append(pos)

        if dry_run:
            print(f"  (dry-run — تغییری ثبت نشد؛ جمع سشن: {session_pnl:+.4f} دلار)")
            continue

        db.execute(
            """UPDATE portfolio_states SET
                 open_positions_data = ?,
                 closed_positions_data = ?,
                 realized_pnl = realized_pnl + ?,
                 unrealized_pnl = 0,
                 total_exposure_usd = 0,
                 trade_count = trade_count + ?,
                 winning_trades = winning_trades + ?,
                 losing_trades = losing_trades + ?,
                 last_update_ms = ?,
                 updated_at = ?
               WHERE id = ?""",
            (
                json.dumps({}),
                json.dumps(closed),
                session_pnl,
                len(newly_closed),
                wins,
                losses,
                now_ms,
                time.strftime("%Y-%m-%d %H:%M:%S"),
                row_id,
            ),
        )

    if dry_run:
        print(f"\nخلاصه dry-run: {total_closed} پوزیشن باز، جمع شناور {total_pnl:+.4f} دلار")
        return 0

    db.commit()
    print(f"\n{total_closed} پوزیشن بسته شد | جمع سود/زیان محقق {total_pnl:+.4f} دلار")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="بستن همه پوزیشن‌های باز paper")
    parser.add_argument("--dry-run", action="store_true", help="فقط نمایش بدون تغییر")
    args = parser.parse_args()
    return close_all(args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
