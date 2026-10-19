"""
Whale Copy-Trading Agent — Streamlit Dashboard (UI).

Run (from project root):
    .venv\\Scripts\\python.exe -m streamlit run ui\\app.py

Safety rules preserved by this UI:
  - Paper/Testnet control only; LIVE is never offered (code rejects it anyway).
  - Private keys are NEVER read, displayed, or accepted here — only a
    true/false indicator that a testnet key exists in the environment.
  - Data is read-only from SQLite (data/whale_agent.db), state JSON, logs,
    and config.yaml (no secrets file is ever rendered).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd
import streamlit as st
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
STATE_FILE = PROJECT_ROOT / "state" / "agent_status.json"
CONFIG_FILE = PROJECT_ROOT / "config.yaml"
LOG_FILE = PROJECT_ROOT / "logs" / "whale_agent.log"
UI_LOG_FILE = PROJECT_ROOT / "logs" / "ui_agent_stdout.log"

# ----------------------------------------------------------------- page setup

st.set_page_config(
    page_title="کپی‌ترید نهنگ‌ها",
    page_icon="🐋",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
      [dir="rtl"], .stApp { direction: rtl; }
      section[data-testid="stSidebar"] { direction: rtl; text-align: right; }
      html, body, [class*="css"] { font-family: Tahoma, "Segoe UI", sans-serif; }
      .kpi {
        background: linear-gradient(135deg, #16213e 0%, #0f3460 100%);
        border: 1px solid #1f6feb;
        border-radius: 12px;
        padding: 14px 18px;
        color: #e6edf3;
        text-align: center;
      }
      .kpi h3 { margin: 0; font-size: 0.85rem; color: #9fb3c8; }
      .kpi p  { margin: 4px 0 0; font-size: 1.5rem; font-weight: bold; }
      .badge { display:inline-block; padding: 3px 12px; border-radius: 999px;
               font-size: 0.8rem; font-weight: bold; }
      .badge-ok   { background:#123524; color:#3fb950; border:1px solid #3fb950; }
      .badge-off  { background:#3d1418; color:#f85149; border:1px solid #f85149; }
      .badge-warn { background:#3b2e00; color:#d29922; border:1px solid #d29922; }
    </style>
    """,
    unsafe_allow_html=True,
)


def kpi(label: str, value: Any, color: str = "#e6edf3") -> None:
    st.markdown(
        f'<div class="kpi"><h3>{label}</h3><p style="color:{color}">{value}</p></div>',
        unsafe_allow_html=True,
    )


# ------------------------------------------------------------------ data layer


@st.cache_data(ttl=10, show_spinner=False)
def db_query(sql: str, params: tuple = ()) -> pd.DataFrame:
    if not DB_PATH.exists():
        return pd.DataFrame()
    con = sqlite3.connect(str(DB_PATH), timeout=5)
    try:
        return pd.read_sql_query(sql, con, params=params)
    finally:
        con.close()


@st.cache_data(ttl=5, show_spinner=False)
def load_status() -> Dict[str, Any]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


@st.cache_data(ttl=30, show_spinner=False)
def load_config() -> Dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        return yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def tail_log(lines: int = 120) -> str:
    if not LOG_FILE.exists():
        return "(لاگی وجود ندارد)"
    try:
        content = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except Exception as exc:
        return f"(خواندن لاگ ممکن نشد: {exc})"


def latest_portfolio() -> Optional[Dict[str, Any]]:
    df = db_query(
        "SELECT * FROM portfolio_states ORDER BY updated_at DESC, id DESC LIMIT 1"
    )
    if df.empty:
        return None
    return df.iloc[0].to_dict()


def fmt_money(v: Any) -> str:
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return "-"


def fmt_pct(v: Any) -> str:
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return "-"


# ------------------------------------------------------------ agent subprocess


def _agent_running() -> bool:
    proc: Optional[subprocess.Popen] = st.session_state.get("agent_proc")
    return proc is not None and proc.poll() is None


def start_agent(mode: str) -> None:
    env = dict(os.environ)
    env["WHALE_MODE"] = mode
    out = open(UI_LOG_FILE, "ab", buffering=0)
    proc = subprocess.Popen(
        [sys.executable, "-m", "whale_agent.cli", "start"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
    )
    st.session_state["agent_proc"] = proc
    time.sleep(1.5)


def stop_agent() -> None:
    proc: Optional[subprocess.Popen] = st.session_state.get("agent_proc")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    st.session_state["agent_proc"] = None


def run_config_check(mode: str) -> Dict[str, Any]:
    env = dict(os.environ)
    env["WHALE_MODE"] = mode
    try:
        res = subprocess.run(
            [sys.executable, "-m", "whale_agent.cli", "config-check"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return json.loads(res.stdout)
    except Exception as exc:
        return {"valid": False, "issues": [{"field": "ui", "message": str(exc)}]}


# ------------------------------------------------------------------ side bar

st.sidebar.title("🐋 کپی‌ترید نهنگ‌ها")
st.sidebar.caption("Hyperliquid · حالت Paper/Testnet")

page = st.sidebar.radio(
    "بخش:",
    [
        "📊 داشبورد",
        "📦 پوزیشن‌ها",
        "🔄 معاملات",
        "🐳 نهنگ‌ها",
        "⚙️ تنظیمات",
        "📜 لاگ‌ها",
        "🎮 کنترل ایجنت",
    ],
)

mode = st.sidebar.selectbox("WHALE_MODE", ["paper", "development", "production"], index=0)
st.sidebar.markdown("---")
st.sidebar.markdown(
    "**وضعیت ایجنت:** "
    + (
        '<span class="badge badge-ok">اجرا ✓</span>'
        if _agent_running()
        else '<span class="badge badge-off">خاموش ✕</span>'
    ),
    unsafe_allow_html=True,
)
st.sidebar.caption(
    "کلید خصوصی تست‌نت: "
    + (
        "تنظیم شده ✓"
        if os.environ.get("WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY")
        else "تنظیم نشده ✕"
    )
)

status = load_status()
cfg = load_config()


def mode_badge() -> str:
    if _agent_running():
        return '<span class="badge badge-ok">ایجنت در حال اجرا</span>'
    if status.get("state") == "stopped":
        return '<span class="badge badge-warn">ایستاده</span>'
    return '<span class="badge badge-off">خاموش</span>'


st.markdown(
    f'<h2 style="margin:0">داشبورد کپی‌ترید '
    f'<span style="font-size:0.9rem">مجاز: paper/testnet</span> {mode_badge()}</h2>',
    unsafe_allow_html=True,
)

# ================================================================== pages ====

if page == "📊 داشبورد":

    @st.fragment(run_every=10)
    def dashboard() -> None:
        pf = latest_portfolio()
        c1, c2, c3, c4, c5 = st.columns(5)
        with c1:
            kpi("سرمایه (paper)", fmt_money(pf.get("cash_usd")) if pf else "-")
        with c2:
            kpi(
                "سود/زیان محقق‌شده",
                fmt_money(pf.get("realized_pnl")) if pf else "-",
                "#3fb950" if pf and float(pf.get("realized_pnl") or 0) >= 0 else "#f85149",
            )
        with c3:
            kpi("سود/زیان باز", fmt_money(pf.get("unrealized_pnl")) if pf else "-")
        with c4:
            kpi("تعداد معاملات", int(pf.get("trade_count") or 0) if pf else 0)
        with c5:
            wins = int(pf.get("winning_trades") or 0) if pf else 0
            total = int(pf.get("trade_count") or 0) if pf else 0
            kpi("نرخ برد", fmt_pct(100 * wins / total) if total else "-")

        st.markdown("### نمای کلی")
        d1, d2, d3 = st.columns(3)
        with d1:
            kpi("کیف‌پول‌های ردیابی‌شده", int(db_query("SELECT COUNT(*) n FROM wallets")["n"].iloc[0]))
        with d2:
            kpi("کل معاملات ثبت‌شده", int(db_query("SELECT COUNT(*) n FROM trades")["n"].iloc[0]))
        with d3:
            kpi("سیگنال‌های پردازش‌شده", int(db_query("SELECT COUNT(*) n FROM processed_tids")["n"].iloc[0]))

        if pf and pf.get("closed_positions_data"):
            try:
                closed = json.loads(pf["closed_positions_data"])
                if isinstance(closed, list) and closed:
                    rows = []
                    for i, pos in enumerate(closed, 1):
                        if isinstance(pos, dict):
                            pnl = pos.get("realized_pnl", pos.get("pnl", pos.get("net_pnl")))
                            rows.append(
                                {
                                    "#": i,
                                    "نماد": pos.get("coin", pos.get("symbol", "?")),
                                    "PnL ($)": float(pnl) if pnl is not None else 0.0,
                                }
                            )
                    if rows:
                        st.markdown("**سود/زیان معاملات بسته‌شده**")
                        st.bar_chart(pd.DataFrame(rows).set_index("#")["PnL ($)"])
            except Exception:
                pass

        if status:
            st.markdown("**آخرین وضعیت ثبت‌شده**")
            st.json(status)

    dashboard()

elif page == "📦 پوزیشن‌ها":

    @st.fragment(run_every=10)
    def positions_page() -> None:
        pf = latest_portfolio()
        st.markdown("### پوزیشن‌های باز (پرتفوی paper)")
        if pf and pf.get("open_positions_data"):
            try:
                open_pos = json.loads(pf["open_positions_data"])
                if isinstance(open_pos, dict) and open_pos:
                    rows = []
                    for sym, pos in open_pos.items():
                        if isinstance(pos, dict):
                            rows.append(
                                {
                                    "نماد": pos.get("coin", sym),
                                    "اندازه": pos.get("size"),
                                    "قیمت ورود": pos.get("entry_price", pos.get("avg_entry_price")),
                                    "PnL باز": pos.get("unrealized_pnl", pos.get("pnl")),
                                    "جهت": "Long" if float(pos.get("size") or 0) > 0 else "Short",
                                }
                            )
                    st.dataframe(pd.DataFrame(rows), use_container_width=True)
                else:
                    st.info("پوزیشن بازی وجود ندارد.")
            except Exception as exc:
                st.warning(f"خواندن پوزیشن‌های باز ممکن نشد: {exc}")
        else:
            st.info("وضعیت پرتفوی هنوز ذخیره نشده است (ایجنت را اجرا کنید).")

        st.markdown("### اسنپ‌شات پوزیشن‌های ردیابی‌شده نهنگ‌ها")
        df = db_query(
            """
            SELECT w.address AS wallet, p.coin, p.size, p.entry_price, p.leverage,
                   p.position_value, p.unrealized_pnl, p.margin_type
            FROM positions p JOIN wallets w ON w.id = p.wallet_id
            ORDER BY p.snapshot_time DESC LIMIT 100
            """
        )
        if not df.empty:
            st.dataframe(df, use_container_width=True)
        else:
            st.info("داده‌ای موجود نیست.")

    positions_page()

elif page == "🔄 معاملات":
    st.markdown("### ۱۰۰ معامله اخیر")
    df = db_query(
        """
        SELECT w.address AS wallet, t.coin, t.side, t.price, t.size,
               t.notional_value AS notional, t.tid,
               datetime(t.timestamp/1000, 'unixepoch') AS time
        FROM trades t JOIN wallets w ON w.id = t.wallet_id
        ORDER BY t.timestamp DESC LIMIT 100
        """
    )
    if not df.empty:
        st.dataframe(df, use_container_width=True)
    else:
        st.info("هنوز معامله‌ای ثبت نشده است.")

    st.markdown("### سیگنال‌های پردازش‌شده (محافظت از تکرار)")
    tids = db_query(
        """
        SELECT pt.tid, pt.coin, w.address AS wallet,
               datetime(pt.processed_at) AS processed_at
        FROM processed_tids pt JOIN wallets w ON w.id = pt.wallet_id
        ORDER BY pt.id DESC LIMIT 50
        """
    )
    if not tids.empty:
        st.dataframe(tids, use_container_width=True)
    else:
        st.info("داده‌ای موجود نیست.")

elif page == "🐳 نهنگ‌ها":
    st.markdown("### کیف‌پول‌های ردیابی‌شده")
    df = db_query(
        """
        SELECT w.address, w.is_active,
               (SELECT COUNT(*) FROM trades t WHERE t.wallet_id = w.id) AS trades,
               datetime(w.created_at) AS added_at
        FROM wallets w ORDER BY w.created_at DESC
        """
    )
    if not df.empty:
        st.dataframe(df, use_container_width=True)
        st.markdown("### خلاصه اسنپ‌شات حساب‌ها")
        snap = db_query(
            """
            SELECT w.address AS wallet, s.account_value, s.total_margin_used,
                   s.total_ntl_pos,
                   datetime(s.snapshot_time/1000, 'unixepoch') AS time
            FROM account_snapshots s JOIN wallets w ON w.id = s.wallet_id
            ORDER BY s.snapshot_time DESC LIMIT 50
            """
        )
        if not snap.empty:
            st.dataframe(snap, use_container_width=True)
        else:
            st.info("داده‌ای موجود نیست.")
    else:
        st.info("هنوز کیف‌پولی اضافه نشده است (discovery.configured_addresses در config.yaml).")

elif page == "⚙️ تنظیمات":
    risk = cfg.get("risk", {})
    st.markdown("### سقف‌های مدیریت ریسک (فقط‌خواندنی)")
    if risk:
        r1, r2, r3, r4 = st.columns(4)
        with r1:
            kpi("حداکثر سرمایه", fmt_money(risk.get("max_total_capital_usd")))
        with r2:
            kpi("ریسک هر معامله", fmt_pct(risk.get("max_risk_per_trade_pct")))
        with r3:
            kpi("حداکثر اهرم", f"{risk.get('max_leverage', '-')}x")
        with r4:
            kpi("حداکثر ضرر روزانه", fmt_money(risk.get("max_daily_loss_usd")))
        r5, r6, r7, r8 = st.columns(4)
        with r5:
            kpi("حداکثر پوزیشن همزمان", risk.get("max_simultaneous_positions", "-"))
        with r6:
            kpi("حداکثر افت سرمایه", fmt_pct(risk.get("max_drawdown_pct")))
        with r7:
            kpi("حداکثر اکسپوزر هر دارایی", fmt_pct(risk.get("max_exposure_per_asset_pct")))
        with r8:
            kpi("کیل‌سوییچ", "روشن ✓" if risk.get("kill_switch_enabled") else "خاموش ✕")
        with st.expander("کل بخش risk در config.yaml"):
            st.json(risk)
    else:
        st.warning("config.yaml یافت نشد.")

    st.markdown("---")
    st.markdown("### بررسی پیکربندی (config-check)")
    st.caption("گزارش کاملاً redact شده — هیچ رمزی نمایش داده نمی‌شود.")
    if st.button("▶️ اجرای config-check", type="primary"):
        with st.spinner("در حال بررسی..."):
            report = run_config_check(mode)
        st.json(report)

    st.markdown("---")
    st.markdown("### حالت اجرا")
    exec_mode = (cfg.get("execution") or {}).get("mode", "-")
    app_env = (cfg.get("app") or {}).get("env", "-")
    st.write(
        f"**execution.mode:** `{exec_mode}` · **app.env:** `{app_env}` · **WHALE_MODE:** `{mode}`"
    )
    st.info(
        "⚠️ معامله واقعی (LIVE) در این نسخه عمداً غیرفعال است. "
        "مسیر مجاز: `paper → testnet → live` (live فقط با درخواست صریح و کد جداگانه)."
    )
    st.write(
        f"**کلید تست‌نت در محیط:** "
        f"{'✅ موجود' if os.environ.get('WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY') else '❌ خالی'} · "
        f"**آدرس کیف‌پول تست‌نت:** "
        f"{'✅ موجود' if os.environ.get('WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS') else '❌ خالی'} · "
        f"**URL سفارشی تست‌نت:** "
        f"{'✅' if os.environ.get('WHALE_HYPERLIQUID_TESTNET_BASE_URL') else '❌'}"
    )
    st.caption("مقدار کلیدها هرگز نمایش داده نمی‌شود؛ فقط وضعیت وجود/نبود.")

elif page == "📜 لاگ‌ها":
    st.markdown("### آخرین رویدادها")
    lines = st.slider("تعداد خطوط", 50, 500, 120, step=50)
    st.code(tail_log(lines), language="log")
    if UI_LOG_FILE.exists():
        with st.expander("خروجی stdout ایجنت (از UI اجراشده)"):
            try:
                txt = UI_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                st.code("\n".join(txt[-lines:]), language="log")
            except Exception as exc:
                st.warning(str(exc))

elif page == "🎮 کنترل ایجنت":
    st.markdown("### کنترل اجرای ایجنت")
    st.caption("فقط pipeline امن paper اجرا می‌شود — هیچ سفارش واقعی ارسال نمی‌شود.")

    running = _agent_running()
    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("▶️ شروع ایجنت", type="primary", disabled=running):
            start_agent(mode)
            st.success("ایجنت شروع شد.")
            st.rerun()
    with col_b:
        if st.button("⏹ توقف ایجنت", disabled=not running):
            stop_agent()
            st.success("ایجنت متوقف شد.")
            st.rerun()
    with col_c:
        if st.button("🔄 تازه‌سازی وضعیت"):
            st.cache_data.clear()
            st.rerun()

    st.markdown("---")
    if running:
        proc: subprocess.Popen = st.session_state["agent_proc"]
        kpi("وضعیت", f"اجرا (PID {proc.pid})", "#3fb950")
    elif status:
        kpi("وضعیت", f"{status.get('state', '-')} · {status.get('mode', '-')}")
    else:
        kpi("وضعیت", "خاموش", "#f85149")

    if status:
        st.json(status)

    st.markdown("**تست سریع وضعیت**")
    if st.button("🔌 اجرای status"):
        try:
            res = subprocess.run(
                [sys.executable, "-m", "whale_agent.cli", "status"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            st.code(res.stdout or res.stderr, language="json")
        except Exception as exc:
            st.error(str(exc))





