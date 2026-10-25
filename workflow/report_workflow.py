"""
Hermes Whale Copy-Trading — خودکارسازی «اجرا + گزارش + ایمیل».

این اسکریپت:
  ۱) ایجنت حالت آزمایشی (paper) را روشن نگه می‌دارد و اگر مرد، دوباره اجرا می‌کند.
  ۲) هر N ساعت (پیش‌فرض ۶) از دیتابیس و state، خلاصه عملکرد را در یک گزارش
     HTML فارسی (راست‌چین) می‌سازد و در پوشه reports/ ذخیره می‌کند.
  ۳) همان گزارش را با ایمیل (SMTP) برایتان می‌فرستد.
  ۴) با REPORT_MAX_REPORTS=12 (یعنی ۴ گزارش در روز × ۳ روز) بعد از سه روز خودش متوقف می‌شود.

مهم درباره ایمنی:
  - این گردش‌کار فقط حالت paper (معامله شبیه‌سازی‌شده) را اجرا می‌کند.
  - اگر execution.mode در config مقدار live داشته باشد، اسکریپت اصلاً اجرا نمی‌شود.
  - هیچ کلید خصوصی خوانده یا ارسال نمی‌شود؛ فقط رمز عبور ایمیل (SMTP) از env خوانده می‌شود.

اجرا:
    python workflow/report_workflow.py                # حلقه دائمی (هر ۶ ساعت گزارش)
    python workflow/report_workflow.py --once         # یک گزارش همین حالا
    python workflow/report_workflow.py --once --dry-run   # فقط فایل بسازد، ایمیل نفرستد

تنظیمات (در فایل .env — هرگز کامیت نشود):
    REPORT_TO=you@example.com
    REPORT_FROM=you@example.com
    SMTP_HOST=smtp.gmail.com
    SMTP_PORT=587
    SMTP_USER=you@example.com
    SMTP_PASSWORD=xxxx          # برای جیمیل: App Password
    REPORT_INTERVAL_HOURS=6
    REPORT_MAX_REPORTS=12       # ۱۲ گزارش = ۳ روز؛ صفر یعنی بدون محدودیت
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import smtplib
import sqlite3
import subprocess
import sys
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
STATE_FILE = PROJECT_ROOT / "state" / "agent_status.json"
CONFIG_FILE = PROJECT_ROOT / "config.yaml"
LOG_FILE = PROJECT_ROOT / "logs" / "whale_agent.log"
AGENT_LOG = PROJECT_ROOT / "logs" / "agent_managed.log"
WORKFLOW_LOG = PROJECT_ROOT / "logs" / "workflow.log"
REPORTS_DIR = PROJECT_ROOT / "reports"
LAST_SNAPSHOT = REPORTS_DIR / ".last_report.json"

# --------------------------------------------------------------------- utils


def log(msg: str) -> None:
    line = f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {msg}"
    print(line, flush=True)
    try:
        WORKFLOW_LOG.parent.mkdir(parents=True, exist_ok=True)
        with WORKFLOW_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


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


def pid_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - windows path
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def read_json(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def execution_mode_from_config() -> str:
    """Best-effort read of execution.mode from config.yaml (yaml optional)."""
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return "paper"
    try:
        import yaml  # type: ignore

        cfg = yaml.safe_load(text) or {}
        return str(((cfg.get("execution") or {}).get("mode")) or "paper").lower()
    except Exception:
        m = re.search(r"^\s*mode:\s*[\"']?([a-zA-Z_]+)", text, re.M)
        return (m.group(1) if m else "paper").lower()


# ------------------------------------------------------------- agent lifecycle


def agent_process_alive() -> bool:
    status = read_json(STATE_FILE)
    return status.get("state") == "running" and pid_alive(status.get("pid"))


def start_agent() -> Optional[int]:
    env = dict(os.environ)
    env.setdefault("WHALE_MODE", "paper")
    src = str(PROJECT_ROOT / "src")
    if (PROJECT_ROOT / "src" / "whale_agent").exists():
        env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    try:
        AGENT_LOG.parent.mkdir(parents=True, exist_ok=True)
        out = AGENT_LOG.open("ab", buffering=0)
        proc = subprocess.Popen(
            [sys.executable, "-m", "whale_agent.cli", "start"],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        log(f"ایجنت paper اجرا شد (pid={proc.pid})")
        return proc.pid
    except Exception as exc:
        log(f"خطا در اجرای ایجنت: {exc}")
        return None


def ensure_agent() -> None:
    if agent_process_alive():
        return
    log("ایجنت در حال اجرا نبود؛ دوباره اجرا می‌شود.")
    start_agent()
    time.sleep(10)


# ----------------------------------------------------------------- data layer


def db_connect() -> Optional[sqlite3.Connection]:
    if not DB_PATH.exists():
        return None
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=5)
        con.row_factory = sqlite3.Row
        return con
    except Exception:
        return None


def table_count(con: Optional[sqlite3.Connection], table: str) -> int:
    if con is None:
        return 0
    try:
        return int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except Exception:
        return 0


def collect_stats() -> Dict[str, Any]:
    con = db_connect()
    status = read_json(STATE_FILE)
    stats: Dict[str, Any] = {
        "time": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "agent_state": status.get("state", "-"),
        "agent_mode": status.get("mode", "-"),
        "started_at": str(status.get("started_at", "-"))[:19],
        "execution": status.get("execution", "-"),
        "wallets": table_count(con, "wallets"),
        "trades": table_count(con, "trades"),
        "signals": table_count(con, "processed_tids"),
        "positions_rows": table_count(con, "positions"),
        "closed": [],
        "open": [],
        "log_tail": [],
    }

    portfolio: Dict[str, Any] = {}
    if con is not None:
        try:
            # Freshest row wins: the agent keeps updating its own session's
            # row, while stray rows (old sessions/tests) stay stale.
            row = con.execute(
                "SELECT * FROM portfolio_states ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if row:
                portfolio = dict(row)
        except Exception:
            portfolio = {}

    def _f(v: Any, default: float = 0.0) -> float:
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    cash = _f(portfolio.get("cash_usd"))
    unreal = _f(portfolio.get("unrealized_pnl"))
    stats["cash_usd"] = cash
    stats["realized_pnl"] = _f(portfolio.get("realized_pnl"))
    stats["unrealized_pnl"] = unreal
    stats["equity_usd"] = cash + unreal
    stats["starting_equity"] = _f(portfolio.get("starting_equity_usd"))
    stats["copied_trades"] = int(_f(portfolio.get("trade_count")))
    wins = int(_f(portfolio.get("winning_trades")))
    losses = int(_f(portfolio.get("losing_trades")))
    stats["wins"], stats["losses"] = wins, losses
    stats["win_rate"] = (100.0 * wins / (wins + losses)) if (wins + losses) else None

    for key, target in (("closed_positions_data", "closed"), ("open_positions_data", "open")):
        raw = portfolio.get(key)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        items = data.values() if isinstance(data, dict) else data
        for item in items:
            if not isinstance(item, dict):
                continue
            pnl = item.get("realized_pnl", item.get("unrealized_pnl", item.get("pnl")))
            stats[target].append(
                {
                    "coin": item.get("coin", item.get("symbol", "?")),
                    "size": item.get("quantity", item.get("size")),
                    "entry": item.get("entry_price", item.get("avg_entry_price")),
                    "pnl": None if pnl is None else _f(pnl),
                }
            )

    # Prefer the agent's own log; fall back to the workflow-managed log, then
    # to the most recently written log file in logs/ (agent may be started
    # manually, e.g. logs/test_agent.log).
    log_path = LOG_FILE if LOG_FILE.exists() else (AGENT_LOG if AGENT_LOG.exists() else None)
    if log_path is None and LOG_FILE.parent.exists():
        # Skip this workflow's own log: the agent's log is what matters here.
        candidates = [
            p
            for p in LOG_FILE.parent.glob("*.log")
            if p.is_file() and p != WORKFLOW_LOG
        ]
        if candidates:
            log_path = max(candidates, key=lambda p: p.stat().st_mtime)
    if log_path is not None and log_path.exists():
        try:
            stats["log_tail"] = log_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()[-12:]
        except Exception:
            stats["log_tail"] = []

    if con is not None:
        con.close()
    return stats


def deltas(stats: Dict[str, Any]) -> Dict[str, Any]:
    """Compare with the previous report, to answer 'what did it do since last time'."""
    prev = read_json(LAST_SNAPSHOT)
    if not prev:
        return {}
    out = {
        "trades": stats["trades"] - int(prev.get("trades", 0)),
        "signals": stats["signals"] - int(prev.get("signals", 0)),
        "copied": stats["copied_trades"] - int(prev.get("copied_trades", 0)),
        "pnl": stats["realized_pnl"] - float(prev.get("realized_pnl", 0.0)),
        "hours": None,
    }
    try:
        last = dt.datetime.fromisoformat(str(prev.get("time")))
        now = dt.datetime.strptime(stats["time"], "%Y-%m-%d %H:%M")
        out["hours"] = round((now - last).total_seconds() / 3600, 1)
    except Exception:
        pass
    return out


def save_snapshot(stats: Dict[str, Any]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    LAST_SNAPSHOT.write_text(
        json.dumps(
            {k: stats[k] for k in
             ("time", "trades", "signals", "copied_trades", "realized_pnl")},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


# --------------------------------------------------------------------- report

CSS = """
<style>
 body{font-family:'Vazirmatn',Tahoma,'Segoe UI',sans-serif;background:#0b0f17;color:#e8eef7;
      direction:rtl;text-align:right;margin:0;padding:24px;}
 .wrap{max-width:820px;margin:0 auto;}
 h1{font-size:20px;margin:0 0 4px;}
 .sub{color:#8b9bb4;font-size:12px;margin-bottom:18px;}
 .kpis{display:flex;flex-wrap:wrap;gap:10px;}
 .kpi{flex:1 1 170px;background:#101a2b;border:1px solid #1c2942;border-radius:12px;padding:12px 14px;}
 .kpi .l{color:#8b9bb4;font-size:11px;}
 .kpi .v{font-size:19px;font-weight:800;margin-top:4px;}
 .pos{color:#2ecc71;} .neg{color:#ff5c6c;}
 h2{font-size:15px;margin:24px 0 8px;}
 table{width:100%;border-collapse:collapse;font-size:12.5px;}
 th,td{border:1px solid #1c2942;padding:7px 9px;text-align:right;}
 th{background:#101a2b;color:#8b9bb4;font-weight:600;}
 .note{background:rgba(245,179,1,.08);border:1px solid rgba(245,179,1,.35);color:#ffe6a8;
       border-radius:10px;padding:10px 14px;font-size:12px;line-height:2;margin-top:22px;}
 pre{background:#0a101a;border:1px solid #1c2942;border-radius:10px;padding:10px;
     direction:ltr;text-align:left;font-size:11px;color:#9fb3c8;overflow-x:auto;}
 .foot{color:#8b9bb4;font-size:11px;margin-top:18px;border-top:1px solid #1c2942;padding-top:10px;}
</style>
"""


def money(v: Optional[float]) -> str:
    if v is None:
        return "-"
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def build_html(stats: Dict[str, Any], delta: Dict[str, Any]) -> str:
    def kpi(label: str, value: str, cls: str = "") -> str:
        return (f'<div class="kpi"><div class="l">{label}</div>'
                f'<div class="v {cls}">{value}</div></div>')

    def cls_for(v: Optional[float]) -> str:
        return "pos" if (v or 0) > 0 else ("neg" if (v or 0) < 0 else "")

    kpis = [
        kpi("ارزش پرتفوی (آزمایشی)", money(stats["equity_usd"]), "pos"
            if stats["equity_usd"] >= stats["starting_equity"] else "neg"),
        kpi("سود/زیان محقق‌شده", money(stats["realized_pnl"]), cls_for(stats["realized_pnl"])),
        kpi("سود/زیان باز", money(stats["unrealized_pnl"]), cls_for(stats["unrealized_pnl"])),
        kpi("نرخ برد",
            f"{stats['win_rate']:.1f}%" if stats["win_rate"] is not None else "-"),
        kpi("معاملات کپی‌شده", str(stats["copied_trades"])),
        kpi("سیگنال‌های پردازش‌شده", f"{stats['signals']:,}"),
        kpi("معاملات نهنگ‌ها", f"{stats['trades']:,}"),
        kpi("کیف‌پول‌های ردیابی‌شده", str(stats["wallets"])),
    ]

    delta_html = ""
    if delta:
        delta_html = (
            f"<h2>آنچه از آخرین گزارش گذشته</h2>"
            f"<table><tr><th>شاخص</th><th>تغییر</th></tr>"
            f"<tr><td>سیگنال جدید پردازش‌شده</td><td>{delta['signals']:,}</td></tr>"
            f"<tr><td>معامله جدید نهنگ‌ها</td><td>{delta['trades']:,}</td></tr>"
            f"<tr><td>معامله کپی‌شده جدید</td><td>{delta['copied']:,}</td></tr>"
            f"<tr><td>تغییر سود محقق‌شده</td>"
            f"<td class='{cls_for(delta['pnl'])}'>{money(delta['pnl'])}</td></tr>"
            f"</table>"
        )

    def table(rows: List[Dict[str, Any]], title: str, with_pnl: bool = True) -> str:
        if not rows:
            return (f"<h2>{title}</h2>"
                    "<p style='color:#8b9bb4;font-size:12.5px'>موردی ثبت نشده است.</p>")
        heads = ["نماد", "اندازه", "قیمت ورود"]
        if with_pnl:
            heads.append("سود/زیان ($)")
        head = "<tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr>"
        body = ""
        for r in rows:
            cells = [r["coin"], r["size"], "-" if r["entry"] is None else r["entry"]]
            if with_pnl:
                cells.append(
                    f"<span class='{cls_for(r['pnl'])}'>{money(r['pnl'])}</span>"
                )
            body += "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        return f"<h2>{title}</h2><table>{head}{body}</table>"

    logs = "\n".join(stats["log_tail"]) or "(هنوز لاگی ثبت نشده است)"

    # دکمه بستن همه — فقط وقتی CONTROL_URL در .env تنظیم شده باشد (VPS)
    control_url = os.environ.get("CONTROL_URL", "").strip()
    close_btn = ""
    if control_url:
        close_btn = (
            f'<div style="margin:18px 0;text-align:center">'
            f'<a href="{control_url}" style="display:inline-block;background:#da3633;color:#fff;'
            f'text-decoration:none;font-weight:bold;font-size:15px;padding:14px 28px;'
            f'border-radius:10px">🔴 بستن همه معاملات باز</a>'
            f'<div style="color:#8b9bb4;font-size:11.5px;margin-top:6px">'
            f'با قیمت لحظه‌ای می‌بندد؛ ایجنت خودش ادامه می‌دهد.</div></div>'
        )

    return f"""<!doctype html><html lang="fa"><head><meta charset="utf-8">
<title>گزارش کپی‌ترید نهنگ‌ها</title>{CSS}</head><body><div class="wrap">
<h1>🐋 گزارش خودکار کپی‌ترید نهنگ‌ها</h1>
<div class="sub">زمان گزارش: {stats['time']} · وضعیت ایجنت: {stats['agent_state']} ·
حالت اجرا: {stats['execution']} · ایجنت از {stats['started_at']} فعال است</div>
<div class="kpis">{''.join(kpis)}</div>
{delta_html}
{table(stats['closed'], 'معاملات بسته‌شده')}
{table(stats['open'], 'پوزیشن‌های باز')}
{close_btn}
<h2>آخرین رویدادها</h2><pre>{logs}</pre>
<div class="note">⚠️ این گزارش مربوط به حالت <b>آزمایشی (paper)</b> است؛ یعنی معامله‌ها
شبیه‌سازی می‌شوند و پول واقعی جابه‌جا نمی‌شود. معامله واقعی در این نسخه عمداً غیرفعال است.</div>
<div class="foot">Hermes Whale Copy-Trading Agent · گزارش خودکار · فایل در reports/ نیز ذخیره شده است.</div>
</div></body></html>"""


def build_plain(stats: Dict[str, Any]) -> str:
    return (
        f"گزارش کپی‌ترید نهنگ‌ها — {stats['time']}\n"
        f"وضعیت ایجنت: {stats['agent_state']} | حالت: {stats['execution']}\n"
        f"ارزش پرتفوی: {money(stats['equity_usd'])} | سود محقق: {money(stats['realized_pnl'])} "
        f"| سود باز: {money(stats['unrealized_pnl'])}\n"
        f"معاملات کپی‌شده: {stats['copied_trades']} | سیگنال‌ها: {stats['signals']} | "
        f"معاملات نهنگ‌ها: {stats['trades']} | کیف‌پول‌ها: {stats['wallets']}\n"
        "این گزارش مربوط به حالت آزمایشی (paper) است؛ معامله واقعی نیست.\n"
    )


# ----------------------------------------------------------------- email part


def send_email(subject: str, html_body: str, plain: str) -> None:
    host = os.environ.get("SMTP_HOST", "").strip()
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    mail_from = os.environ.get("REPORT_FROM", "").strip() or user
    mail_to = os.environ.get("REPORT_TO", "").strip()

    if not host or not mail_to:
        raise RuntimeError(
            "تنظیمات ایمیل کامل نیست. در فایل .env بنویسید: "
            "SMTP_HOST و REPORT_TO (و در صورت نیاز SMTP_USER/SMTP_PASSWORD/REPORT_FROM)"
        )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = mail_from
    msg["To"] = mail_to
    msg.attach(MIMEText(plain, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    try:
        if user and password:
            server.login(user, password)
        server.sendmail(mail_from, [a.strip() for a in mail_to.split(",") if a.strip()],
                        msg.as_string())
    finally:
        try:
            server.quit()
        except Exception:
            pass


# ------------------------------------------------------------------ main loop


def report_once(dry_run: bool, counter: int, total: int) -> bool:
    """Build + save + send one report. Returns True when the email was sent."""
    # Agent management stays in main(): --no-agent must never spawn a second agent
    stats = collect_stats()
    delta = deltas(stats)
    html = build_html(stats, delta)
    plain = build_plain(stats)

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    name = dt.datetime.now().strftime("report_%Y-%m-%d_%H%M.html")
    out = REPORTS_DIR / name
    out.write_text(html, encoding="utf-8")
    log(f"گزارش ذخیره شد: {out}")

    prefix = os.environ.get("REPORT_SUBJECT_PREFIX", "[Hermes]").strip() or "[Hermes]"
    subject = (f"{prefix} گزارش {counter}/{total} — {stats['time']} — "
               f"سود محقق {money(stats['realized_pnl'])} (آزمایشی)")

    sent = False
    if dry_run:
        log("حالت dry-run: ایمیل ارسال نشد.")
    else:
        try:
            send_email(subject, html, plain)
            sent = True
            log("ایمیل با موفقیت ارسال شد.")
        except Exception as exc:
            log(f"ارسال ایمیل ناموفق بود: {exc}")
    save_snapshot(stats)
    return sent


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermes — اجرای paper + گزارش ۶ ساعته + ایمیل")
    parser.add_argument("--once", action="store_true", help="فقط یک گزارش همین حالا")
    parser.add_argument("--dry-run", action="store_true", help="بدون ارسال ایمیل")
    parser.add_argument("--no-agent", action="store_true", help="ایجنت را مدیریت نکن")
    parser.add_argument("--interval", type=float, default=None,
                        help="فاصله گزارش‌ها به ساعت (پیش‌فرض از REPORT_INTERVAL_HOURS)")
    parser.add_argument("--max-reports", type=int, default=None,
                        help="توقف بعد از N گزارش (پیش‌فرض از REPORT_MAX_REPORTS؛ صفر = نامحدود)")
    args = parser.parse_args()

    load_env_file()

    mode = execution_mode_from_config()
    if mode in ("live", "real"):
        log("توقف: execution.mode برابر live است؛ این گردش‌کار فقط paper را اجرا می‌کند.")
        return 2

    interval_h = args.interval if args.interval is not None else float(
        os.environ.get("REPORT_INTERVAL_HOURS", "6") or 6)
    max_reports = args.max_reports if args.max_reports is not None else int(
        os.environ.get("REPORT_MAX_REPORTS", "12") or 0)
    total_txt = str(max_reports) if max_reports else "∞"

    log(f"گردش‌کار شروع شد | حالت config: {mode} | هر {interval_h} ساعت | "
        f"حداکثر گزارش: {total_txt} | dry-run={args.dry_run}")

    if args.no_agent:
        log("مدیریت ایجنت غیرفعال است (--no-agent).")
    else:
        ensure_agent()

    counter = 0
    while True:
        counter += 1
        try:
            sent = report_once(args.dry_run, counter, total_txt)
        except KeyboardInterrupt:
            log("توسط کاربر متوقف شد.")
            return 0
        except Exception as exc:
            log(f"خطا در ساخت/ارسال گزارش: {exc}")
            sent = False

        if args.once:
            return 0 if (sent or args.dry_run) else 1
        if max_reports and counter >= max_reports:
            log(f"همه گزارش‌ها ({max_reports}) ارسال شد؛ گردش‌کار متوقف می‌شود.")
            return 0

        next_at = dt.datetime.now() + dt.timedelta(hours=interval_h)
        log(f"گزارش بعدی: {next_at.strftime('%Y-%m-%d %H:%M')}")
        target = time.time() + interval_h * 3600
        while time.time() < target:
            time.sleep(15)
            if not args.no_agent and counter % 4 == 0:
                ensure_agent()


if __name__ == "__main__":
    raise SystemExit(main())
