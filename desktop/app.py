"""
Hermes Desktop — با یک کلیک: ایجنت paper + همان UI + ارسال داده به سایت.

اجرا (بدون EXE هم کار می‌کند):
    python desktop/app.py
    python desktop/app.py --no-browser --port 8787

ساخت فایل EXE (روی ویندوز):
    build_exe.bat  →  HermesUI.exe
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional


# ------------------------------------------------------------------- location


def project_root() -> Path:
    """پوشهٔ پروژه: کنار فایل EXE (یا ریشهٔ مخزن هنگام اجرا با پایتون)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


ROOT = project_root()


def asset_dir() -> Path:
    """محل index.html (داخل بستهٔ EXE در _MEIPASS)."""
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "desktop"
    if (bundled / "index.html").exists():
        return bundled
    return Path(__file__).resolve().parent


# workflow/push_site_report.py — خواندن داده + ارسال به سایت
sys.path.insert(0, str(ROOT / "workflow"))
import push_site_report as site_report  # noqa: E402

DB_PATH = ROOT / "data" / "whale_agent.db"
STATE_FILE = ROOT / "state" / "agent_status.json"
AGENT_LOG = ROOT / "logs" / "agent_managed.log"
VENV_PYTHON = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")

PUSH_INTERVAL_SEC = 10 * 60


def log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} | {message}", flush=True)


# ------------------------------------------------------------- agent lifecycle


def pid_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - windows only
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


def agent_status() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def ensure_agent() -> bool:
    status = agent_status()
    if status.get("state") == "running" and pid_alive(status.get("pid")):
        log(f"ایجنت paper در حال اجراست (pid={status.get('pid')}).")
        return True
    if not VENV_PYTHON.exists():
        log(f"پایتون پروژه پیدا نشد: {VENV_PYTHON}")
        log("یک بار fix_venv.bat را اجرا کنید.")
        return False

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("WHALE_MODE", "paper")
    AGENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        out = AGENT_LOG.open("ab", buffering=0)
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        proc = subprocess.Popen(
            [str(VENV_PYTHON), "-m", "whale_agent.cli", "start"],
            cwd=str(ROOT),
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            **kwargs,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"اجرای ایجنت ناموفق بود: {exc}")
        return False
    log(f"ایجنت paper اجرا شد (pid={proc.pid}).")
    time.sleep(5)
    return True


# ---------------------------------------------------------------- site pushing


def push_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        ok, message = site_report.push_current_snapshot()
        log(f"ارسال به سایت: {'موفق' if ok else 'ناموفق'} — {message}")
        stop.wait(PUSH_INTERVAL_SEC)


# ------------------------------------------------------------------ http server


class Handler(BaseHTTPRequestHandler):
    server_version = "HermesUI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # quiet
        return

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            try:
                html = (asset_dir() / "index.html").read_bytes()
            except Exception as exc:  # noqa: BLE001
                self._send(500, f"index.html missing: {exc}".encode(), "text/plain; charset=utf-8")
                return
            self._send(200, html, "text/html; charset=utf-8")
            return
        if path == "/api/health":
            self._json(200, {"service": "whale-copy-trader-ui", "status": "ok"})
            return
        if path == "/api/scanner":
            if not DB_PATH.exists():
                self._json(503, {"ok": False, "error": "دیتابیس paper ساخته نشده است"})
                return
            report = site_report.build_report()
            if report is None:
                self._json(503, {"ok": False, "error": "خواندن پرتفوی paper ممکن نشد"})
                return
            self._json(200, report)
            return
        self._json(404, {"ok": False, "error": "not found"})


def run_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ------------------------------------------------------------------------ main


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermes Desktop — UI محلی + ایجنت paper")
    parser.add_argument("--port", type=int, default=8787, help="پورت UI محلی")
    parser.add_argument("--no-browser", action="store_true", help="مرورگر را باز نکن")
    parser.add_argument("--no-agent", action="store_true", help="ایجنت را اجرا نکن")
    parser.add_argument("--no-push", action="store_true", help="به سایت ارسال نکن")
    args = parser.parse_args()

    site_report.load_env_file()
    log(f"پوشهٔ پروژه: {ROOT}")
    if not args.no_agent:
        ensure_agent()

    try:
        run_server(args.port)
    except OSError as exc:
        log(f"پورت {args.port} آزاد نیست: {exc}")
        return 1

    url = f"http://127.0.0.1:{args.port}/"
    log(f"UI آماده است: {url}")

    stop = threading.Event()
    if not args.no_push:
        threading.Thread(target=push_loop, args=(stop,), daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)

    print("\nبرای بستن، این پنجره را ببندید (Ctrl+C).\n", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        stop.set()
        log("بسته شد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
