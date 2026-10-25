"""سرور دکمه «بستن همه» — صفحه وب کوچک روی VPS (پورت 8788).

اجرا:
    python workflow/close_server.py            # پیش‌فرض 0.0.0.0:8788
    python workflow/close_server.py --port 8788

امنیت: توکن همان SITE_REPORT_TOKEN فایل .env است؛ صفحه بدون توکن باز نمی‌شود:
    http://SERVER:8788/?token=SITE_REPORT_TOKEN

دکمه «بستن همه» این کارها را می‌کند (به همین ترتیب):
    1) systemctl stop whale-agent      (تا وضعیت حافظه روی دیتابیس بازنویسی نشود)
    2) python workflow/close_all.py    (بستن همه با قیمت لحظه‌ای + کارمزد)
    3) systemctl start whale-agent     (ایجنت با وضعیت بسته‌شده ادامه می‌دهد)
    4) python workflow/push_site_report.py  (سایت همین حالا آپدیت شود)
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
ENV_FILE = PROJECT_ROOT / ".env"
VENV_PY = PROJECT_ROOT / ".venv" / "bin" / "python"

_close_lock = threading.Lock()  # جلوگیری از کلیک همزمان
_last_result: dict = {}

PAGE = """<!doctype html>
<html dir="rtl" lang="fa">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hermes — بستن همه معاملات</title>
<style>
  body {{ font-family: Tahoma, sans-serif; background: #0d1117; color: #e6edf3;
         max-width: 640px; margin: 40px auto; padding: 0 16px; }}
  h1 {{ font-size: 20px; }} h2 {{ font-size: 16px; color: #9be9a8; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 14px; }}
  th, td {{ border: 1px solid #30363d; padding: 8px; text-align: right; }}
  th {{ background: #161b22; }}
  .pos {{ color: #9be9a8; }} .neg {{ color: #ff7b72; }}
  button {{ width: 100%; padding: 18px; font-size: 18px; font-weight: bold;
           background: #da3633; color: #fff; border: 0; border-radius: 10px;
           cursor: pointer; margin-top: 16px; }}
  button:disabled {{ background: #6e4040; cursor: wait; }}
  button.green {{ background: #238636; }}
  .box {{ background: #161b22; border: 1px solid #30363d; border-radius: 10px;
         padding: 16px; margin-top: 16px; white-space: pre-wrap; font-size: 13px; }}
  .ok {{ color: #9be9a8; }} .err {{ color: #ff7b72; }}
  .muted {{ color: #8b949e; font-size: 12px; }}
</style>
</head>
<body>
<h1>🐋 Hermes — مدیریت اضطراری</h1>
{status_html}
<form method="POST" action="/api/close-all?token={token}" onsubmit="b=this.querySelector('button');b.disabled=true;b.textContent='...در حال بستن';">
  <button>🔴 بستن همه معاملات باز</button>
</form>
<div class="box" id="res">{result_html}</div>
<p class="muted">هر دو مرحله خودکار است: بستن با قیمت لحظه‌ای + راه‌اندازی مجدد ایجنت + آپدیت سایت.
ایمیل گزارش هم لینک همین صفحه را دارد.</p>
<script>setTimeout(()=>location.reload(), 30000);</script>
</body>
</html>"""


def load_env() -> None:
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


def token() -> str:
    return os.environ.get("SITE_REPORT_TOKEN", "").strip()


def portfolio_summary() -> tuple[int, float, list]:
    """(تعداد باز، جمع سود شناور، ردیف‌های باز) از همه سشن‌ها."""
    if not DB_PATH.exists():
        return 0, 0.0, []
    db = sqlite3.connect(DB_PATH)
    rows = db.execute("SELECT open_positions_data FROM portfolio_states").fetchall()
    items: list = []
    floating = 0.0
    for (open_raw,) in rows:
        for coin, p in (json.loads(open_raw) if open_raw else {}).items():
            qty = float(p.get("quantity") or 0)
            if qty == 0:
                continue
            entry = float(p.get("avg_entry_price") or 0)
            mark = float(p.get("mark_price") or entry)
            pnl = (mark - entry) * qty if qty > 0 else (entry - mark) * abs(qty)
            floating += pnl
            items.append({
                "coin": coin,
                "dir": "لانگ" if qty > 0 else "شورت",
                "notional": round(float(p.get("total_notional") or 0), 2),
                "pnl": pnl,
                "whale": str(p.get("wallet_address") or "?")[:10] + "…",
            })
    return len(items), floating, items


def run_close_all() -> dict:
    """توقف ایجنت → بستن همه → راه‌اندازی → پوش سایت."""
    steps = []

    def step(name: str, cmd: list) -> bool:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            ok = r.returncode == 0
            steps.append((name, ok, (r.stdout or "") + (r.stderr or "")))
            return ok
        except Exception as exc:  # noqa: BLE001
            steps.append((name, False, str(exc)))
            return False

    ok = step("توقف ایجنت", ["systemctl", "stop", "whale-agent"])
    ok = step("بستن همه پوزیشن‌ها", [str(VENV_PY), "workflow/close_all.py"]) and ok
    step("راه‌اندازی ایجنت", ["systemctl", "start", "whale-agent"])
    step("آپدیت سایت", [str(VENV_PY), "workflow/push_site_report.py"])

    return {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "success": ok,
        "steps": [{"name": n, "ok": o, "out": out.strip()[-2000:]} for n, o, out in steps],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "HermesClose/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _auth(self) -> bool:
        q = parse_qs(urlparse(self.path).query)
        supplied = (q.get("token") or [""])[0] or self.headers.get("X-Token", "")
        return bool(supplied) and supplied == token()

    def _page(self, msg: str, ok_msg: bool) -> None:
        t = token()
        if not self._auth():
            self._send(403, "توکن نامعتبر. لینک کامل را از ایمیل گزارش باز کنید.".encode(),
                       "text/html; charset=utf-8")
            return
        count, floating, items = portfolio_summary()
        rows = "".join(
            f"<tr><td>{i['coin']}</td><td>{i['dir']}</td><td>{i['whale']}</td>"
            f"<td>{i['notional']}$</td>"
            f"<td class=\"{'pos' if i['pnl'] >= 0 else 'neg'}\">{i['pnl']:+.4f}$</td></tr>"
            for i in items
        ) or "<tr><td colspan=5>پوزیشن بازی وجود ندارد ✅</td></tr>"
        status = (
            f"<h2>{count} پوزیشن باز | سود شناور کل: "
            f"<span class=\"{'pos' if floating >= 0 else 'neg'}\">{floating:+.4f}$</span></h2>"
            f"<table><tr><th>نماد</th><th>جهت</th><th>نهنگ</th><th>مبلغ</th><th>سود شناور</th></tr>{rows}</table>"
        )
        result = f"<span class=\"{'ok' if ok_msg else 'err'}\">{msg}</span>" if msg else "نتیجه اینجا نمایش داده می‌شود."
        html = PAGE.format(status_html=status, token=t, result_html=result)
        self._send(200, html.encode(), "text/html; charset=utf-8")

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._page("", True)
            return
        if path == "/api/status" and self._auth():
            count, floating, _ = portfolio_summary()
            self._send(200, json.dumps({"open": count, "floating_pnl": round(floating, 6)},
                                       ensure_ascii=False).encode(), "application/json")
            return
        self._send(404, b"not found", "text/plain")

    def do_POST(self):  # noqa: N802
        global _last_result
        path = urlparse(self.path).path
        if path != "/api/close-all":
            self._send(404, b"not found", "text/plain")
            return
        if not self._auth():
            self._send(403, b"invalid token", "text/plain")
            return
        if not _close_lock.acquire(blocking=False):
            self._send(429, "یک درخواست دیگر در حال اجراست؛ چند لحظه صبر کنید.".encode(),
                       "text/plain; charset=utf-8")
            return
        try:
            _last_result = run_close_all()
        finally:
            _close_lock.release()
        # بعد از بستن، همان صفحه را با نتیجه نشان بده
        if _last_result["success"]:
            msg = "✅ همه پوزیشن‌ها بسته شد، ایجنت دوباره روشن شد و سایت آپدیت شد.\n"
        else:
            msg = "⚠️ یکی از مراحل ناموفق بود — جزئیات:\n"
        for s in _last_result["steps"]:
            icon = "✅" if s["ok"] else "❌"
            msg += f"{icon} {s['name']}\n{s['out']}\n"
        msg += f"\nزمان: {_last_result['at']}"
        self._page(msg, _last_result["success"])


def main() -> int:
    parser = argparse.ArgumentParser(description="سرور دکمه بستن همه")
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args()
    load_env()
    if not token():
        print("SITE_REPORT_TOKEN در .env پیدا نشد.")
        return 1
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"سرور بستن همه آماده است روی پورت {args.port}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
