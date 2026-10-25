"""
ساخت و ارسال گزارش زندهٔ ایجنت paper (هم برای UI محلی، هم برای سایت عمومی).

سایت آدرس /api/report را دارد که با هدر «x-report-token» و توکن
SITE_REPORT_TOKEN یک گزارش کامل می‌گیرد و همان را در /api/scanner
برای صفحهٔ عمومی سرو می‌کند.

اجرا:
    python workflow/push_site_report.py            # ارسال همین حالا
    python workflow/push_site_report.py --dry-run  # فقط نشان بده، ارسال نکن

تنظیمات (در .env):
    SITE_URL=https://site-d0f7bee781a74daa8e0b02bc11f76aee.freebuff.page
    SITE_REPORT_TOKEN=...        # همان مقدار secret سایت (REPORT_TOKEN)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
CONFIG_FILE = PROJECT_ROOT / "config.yaml"
STATE_FILE = PROJECT_ROOT / "state" / "agent_status.json"
TOKEN_FILE = PROJECT_ROOT / ".site_report_token"

DEFAULT_SITE_URL = "https://site-d0f7bee781a74daa8e0b02bc11f76aee.freebuff.page"
USER_AGENT = "whale-agent-pusher/1.0"
CYCLE_WINDOW_HOURS = 6
MAX_TRADES = 80


# --------------------------------------------------------------------- helpers


def load_env_file(path: Path = PROJECT_ROOT / ".env") -> None:
    """Minimal .env loader (no dependency). Never overrides existing env vars."""
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def site_url() -> str:
    return (os.environ.get("SITE_URL", "").strip() or DEFAULT_SITE_URL).rstrip("/")


def report_token() -> str:
    token = os.environ.get("SITE_REPORT_TOKEN", "").strip()
    if token:
        return token
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _iso(ms: Any) -> Optional[str]:
    try:
        return dt.datetime.fromtimestamp(float(ms) / 1000.0, dt.timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _to_ms(iso: str) -> float:
    try:
        return dt.datetime.fromisoformat(iso).timestamp() * 1000
    except Exception:
        return 0.0


def _read_config() -> Dict[str, Any]:
    try:
        import yaml  # type: ignore

        return yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8", errors="replace")) or {}
    except Exception:
        return {}


def _cfg(config: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    node: Any = config
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


FILTER_KEYS = (
    "age_max_hours", "at_least_one_social", "bonding_curve_pct_max", "bonding_curve_pct_min",
    "bot_users_min", "bundle_pct_max", "dev_holding_pct_max", "exclude_keywords",
    "fees_pct_min", "holders_max", "holders_min", "insiders_pct_max", "liquidity_usd_min",
    "market_cap_usd_max", "market_cap_usd_min", "must_end_in_pump", "num_buys_min",
    "num_dev_pairs_max", "num_migrations_max", "num_sells_min", "protocols", "quote_tokens",
    "require_dex_paid", "require_streaming", "require_telegram", "require_twitter",
    "require_website", "search_keywords", "snipers_pct_max", "tab", "top10_holders_pct_max",
    "tweet_age_mins_max", "twitter_followers_max", "twitter_followers_min", "txns_max",
    "txns_min", "volume_usd_min",
)


def _empty_filters(name: str) -> Dict[str, Any]:
    """کلیدهای فیلتر سایت را کامل می‌سازد (همه خالی، فقط نام پروفایل)."""
    filters: Dict[str, Any] = {key: None for key in FILTER_KEYS}
    filters.update(
        {
            "name": name,
            "exclude_keywords": [],
            "search_keywords": [],
            "protocols": [],
            "quote_tokens": [],
            "at_least_one_social": False,
            "must_end_in_pump": False,
            "require_dex_paid": False,
            "require_streaming": False,
            "require_telegram": False,
            "require_twitter": False,
            "require_website": False,
            "tab": "paper",
        }
    )
    return filters


# ------------------------------------------------------------------ data layer


def _load_portfolio() -> Optional[Dict[str, Any]]:
    if not DB_PATH.exists():
        return None
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=10)
        con.row_factory = sqlite3.Row
        try:
            row = con.execute(
                "SELECT * FROM portfolio_states ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    return dict(row) if row else None


def _count_recent_fills(since_ms: float) -> int:
    if not DB_PATH.exists():
        return 0
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=10)
        try:
            row = con.execute(
                "SELECT COUNT(*) FROM trades WHERE timestamp >= ?", (int(since_ms),)
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            con.close()
    except Exception:
        return 0


def _positions(raw: Any) -> List[Dict[str, Any]]:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:
        return []
    items = data.values() if isinstance(data, dict) else data
    return [item for item in items if isinstance(item, dict)]


def _trade_row(pos: Dict[str, Any], is_open: bool) -> Dict[str, Any]:
    entry = _float(pos.get("avg_entry_price"), 0.0)
    mark = _float(pos.get("mark_price"), entry)
    qty = _float(pos.get("quantity"), 0.0)
    signals = pos.get("source_tids") or []
    if not isinstance(signals, list):
        signals = []

    if is_open:
        pnl = (
            (mark - entry) * qty
            if (mark and entry and qty)
            else _float(pos.get("unrealized_pnl"), 0.0)
        )
        notional = _float(pos.get("total_notional"), 0.0) or abs(qty * entry)
    else:
        pnl = _float(pos.get("realized_pnl"), 0.0)
        notional = _float(pos.get("total_notional"), 0.0) or None

    # «امتیاز» = تعداد سیگنال‌های نهنگی که پشت این پوزیشن بوده × ۱۰ (سقف ۱۰۰)
    score = min(100, 10 * len(signals)) if signals else None

    return {
        "id": str(pos.get("position_id") or ""),
        "symbol": str(pos.get("coin") or "?"),
        "address": str(pos.get("wallet_address") or ""),
        "entry_price": round(entry, 8) if entry else None,
        "exit_price": round(mark, 8) if (not is_open and mark) else None,
        "size_usd": round(notional, 2) if notional else None,
        "score": score,
        "status": "open" if is_open else "closed",
        "pnl_usd": round(pnl, 6),
        "reason": f"{len(signals)} سیگنال نهنگ" if signals else "سیگنال نهنگ",
        "close_reason": "" if is_open else "بسته‌شده توسط ایجنت",
        "source": "paper-agent",
        "opened_at": _iso(pos.get("opened_at")),
        "closed_at": _iso(pos.get("updated_at")) if not is_open else None,
        "meta": {},
    }


def build_report() -> Optional[Dict[str, Any]]:
    """گزارش کامل سایت را از دادهٔ محلی می‌سازد. اگر دیتابیس نباشد None."""
    portfolio = _load_portfolio()
    if portfolio is None:
        return None

    config = _read_config()
    open_positions = [
        p for p in _positions(portfolio.get("open_positions_data")) if p.get("is_open", True)
    ]
    closed_positions = [
        p for p in _positions(portfolio.get("closed_positions_data")) if not p.get("is_open", False)
    ]

    open_rows = [_trade_row(p, True) for p in open_positions]
    closed_rows = [_trade_row(p, False) for p in closed_positions]
    open_rows.sort(key=lambda r: r["opened_at"] or "", reverse=True)
    closed_rows.sort(key=lambda r: r["closed_at"] or "", reverse=True)
    trades = (open_rows + closed_rows)[:MAX_TRADES]

    pnls = [row["pnl_usd"] for row in closed_rows]
    wins = [v for v in pnls if v > 0]
    losses = [v for v in pnls if v < 0]
    realized = round(sum(pnls), 6)
    unrealized = round(sum(row["pnl_usd"] for row in open_rows), 6)

    last_update_ms = _float(portfolio.get("last_update_ms"), 0.0)
    if not last_update_ms:
        last_update_ms = dt.datetime.now(dt.timezone.utc).timestamp() * 1000
    window_start = last_update_ms - CYCLE_WINDOW_HOURS * 3600 * 1000

    opened_cycle = [
        row
        for row in closed_rows + open_rows
        if row["opened_at"] and _to_ms(row["opened_at"]) >= window_start
    ]
    closed_cycle = [
        row
        for row in closed_rows
        if row["closed_at"] and _to_ms(row["closed_at"]) >= window_start
    ]

    try:
        status = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        status = {}

    return {
        "ok": True,
        "state_file": "data/whale_agent.db (paper portfolio)",
        "settings": {
            "enabled": bool(_cfg(config, "pipeline", "enabled", default=True)),
            "filter_profile": "whale_copy",
            "max_hold_hours": None,
            "max_open_positions": _cfg(config, "risk", "max_simultaneous_positions", default=None),
            "max_trade_usd": _cfg(config, "execution", "fixed_notional_usd", default=None),
            "min_score": None,
            "stop_loss_pct": None,
            "take_profit_pct": None,
        },
        "filters": _empty_filters("کپی‌ترید نهنگ‌ها — Hyperliquid"),
        "summary": {
            "total": len(closed_rows) + len(open_rows),
            "open": len(open_rows),
            "closed": len(closed_rows),
            "open_size_usd": round(sum(row["size_usd"] or 0.0 for row in open_rows), 2),
            "realized_pnl_usd": realized,
        },
        "performance": {
            "closed": len(closed_rows),
            "wins": len(wins),
            "losses": len(losses),
            "flat": len([v for v in pnls if v == 0]),
            "win_rate_pct": (
                round(100.0 * len(wins) / len(closed_rows), 1) if closed_rows else None
            ),
            "realized_pnl_usd": realized,
            "avg_pnl_usd": round(realized / len(closed_rows), 6) if closed_rows else None,
            "best_pnl_usd": round(max(pnls), 6) if pnls else None,
            "worst_pnl_usd": round(min(pnls), 6) if pnls else None,
        },
        "open_unrealized_pnl_usd": unrealized,
        "last_cycle": {
            "candidates_seen": _count_recent_fills(window_start),
            "opened": opened_cycle[:10],
            "closed": closed_cycle[:10],
            "skipped": [],
            "enabled": True,
            "halted": status.get("state") not in ("running",),
            "ok": True,
            "errors": [],
        },
        "trades": trades,
    }


# --------------------------------------------------------------------- sending


def push(report: Dict[str, Any]) -> str:
    """گزارش را به سایت می‌فرستد. در موفقیت پیام کوتاه، در خطا استثنا."""
    token = report_token()
    if not token:
        raise RuntimeError("توکن سایت پیدا نشد: SITE_REPORT_TOKEN در .env را تنظیم کنید.")
    request = urllib.request.Request(
        f"{site_url()}/api/report",
        data=json.dumps(report, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-report-token": token,
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8", "replace")
            return f"HTTP {response.status} {payload[:120]}"
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None


def push_current_snapshot() -> tuple[bool, str]:
    """نسخهٔ ساده برای استفاده در گردش‌کار/اپ (هرگز استثنا نمی‌دهد)."""
    try:
        report = build_report()
        if report is None:
            return False, "دیتابیس paper پیدا نشد."
        return True, push(report)
    except Exception as exc:  # noqa: BLE001 - گزارش‌دهی نباید اجرا را بشکند
        return False, str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="ارسال گزارش زندهٔ ایجنت به سایت")
    parser.add_argument("--dry-run", action="store_true", help="فقط چاپ کن، ارسال نکن")
    args = parser.parse_args()

    load_env_file()
    report = build_report()
    if report is None:
        print("دیتابیس paper پیدا نشد: data/whale_agent.db")
        return 1

    summary = report["summary"]
    print(
        f"گزارش آماده شد: {summary['total']} معامله "
        f"(باز {summary['open']} / بسته {summary['closed']}) | "
        f"سود محقق {summary['realized_pnl_usd']:.2f} USD"
    )
    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2)[:1500])
        print("dry-run: ارسال نشد.")
        return 0

    try:
        print("نتیجه:", push(report))
    except Exception as exc:
        print("ارسال ناموفق بود:", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
