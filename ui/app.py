"""
Whale Copy-Trading Agent — Streamlit Dashboard (UI).

Run (from project root):
    .venv\\Scripts\\python.exe -m streamlit run ui\\app.py
    (or run_ui.bat)

Safety rules preserved by this UI:
  - Paper/Testnet control only; LIVE is never offered as an executable control.
    The "🚀 مسیر معامله واقعی" page is a READ-ONLY readiness guide/checklist.
  - Private keys are NEVER read, displayed, or accepted here — only a
    true/false indicator that a testnet key exists in the environment.
  - Data is read-only from SQLite (data/whale_agent.db), state JSON, logs,
    and config.yaml (no secrets file is ever rendered).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import altair as alt
import pandas as pd
import streamlit as st
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src" / "whale_agent"
DB_PATH = PROJECT_ROOT / "data" / "whale_agent.db"
STATE_FILE = PROJECT_ROOT / "state" / "agent_status.json"
CONFIG_FILE = PROJECT_ROOT / "config.yaml"
LOG_FILE = PROJECT_ROOT / "logs" / "whale_agent.log"
UI_LOG_FILE = PROJECT_ROOT / "logs" / "ui_agent_stdout.log"

# ----------------------------------------------------------------- page setup

st.set_page_config(
    page_title="کپی‌ترید نهنگ‌ها | Hermes",
    page_icon="🐋",
    layout="wide",
    initial_sidebar_state="expanded",
)

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Vazirmatn:wght@400;500;700;800&display=swap');

:root{
  --bg:#070b12; --panel:#0d1420; --panel2:#111a2a; --line:#1c2942;
  --accent:#2f81f7; --green:#2ecc71; --red:#ff5c6c; --amber:#f5b301;
  --text:#e8eef7; --muted:#8b9bb4;
}
html, body { direction: rtl; }
.stApp{
  background:
    radial-gradient(1100px 520px at 88% -8%, #13223c 0%, rgba(7,11,18,0) 60%),
    radial-gradient(900px 420px at 8% 105%, #151c33 0%, rgba(7,11,18,0) 55%),
    var(--bg);
  color: var(--text);
  font-family: 'Vazirmatn', Tahoma, 'Segoe UI', system-ui, sans-serif;
}
#MainMenu, footer { visibility: hidden; }
header[data-testid="stHeader"]{ background: rgba(7,11,18,.65); backdrop-filter: blur(6px); }

/* ---------------- sidebar ---------------- */
section[data-testid="stSidebar"]{
  direction: rtl; text-align: right;
  background: linear-gradient(180deg,#0a111c 0%,#070b12 100%);
  border-left: 1px solid var(--line);
}
section[data-testid="stSidebar"] > div{ padding: 1.1rem 1rem; }
.brand{ display:flex; align-items:center; gap:10px; padding-bottom:10px; margin-bottom:6px;
        border-bottom:1px solid var(--line); }
.brand .logo{ font-size:2rem; line-height:1; }
.brand h1{ margin:0; font-size:1.02rem; font-weight:800; letter-spacing:.01em; }
.brand p{ margin:2px 0 0; color:var(--muted); font-size:.72rem; }
.side-note{ color:var(--muted); font-size:.72rem; line-height:1.9; }

/* ---------------- cards ---------------- */
.card{
  background: linear-gradient(160deg,#101a2b 0%, #0c1421 100%);
  border:1px solid var(--line); border-radius:14px; padding:13px 16px; height:100%;
  box-shadow: inset 0 1px 0 rgba(255,255,255,.03), 0 10px 26px rgba(0,0,0,.28);
}
.card .label{ color:var(--muted); font-size:.76rem; letter-spacing:.02em; }
.card .value{ font-size:1.55rem; font-weight:800; margin-top:5px; line-height:1.15; }
.card .sub{ color:var(--muted); font-size:.72rem; margin-top:6px; }
.card.accent{ border-color:rgba(47,129,247,.45); }
.card.good{ border-color:rgba(46,204,113,.42); }
.card.bad{ border-color:rgba(255,92,108,.42); }
.card.warn{ border-color:rgba(245,179,1,.42); }

/* ---------------- pills / headers ---------------- */
.pill{ display:inline-flex; align-items:center; gap:6px; padding:4px 12px; border-radius:999px;
       font-size:.75rem; font-weight:700; border:1px solid; white-space:nowrap; }
.pill.ok{ color:#7ee2a8; background:rgba(46,204,113,.12); border-color:rgba(46,204,113,.4); }
.pill.off{ color:#ff9aa4; background:rgba(255,92,108,.12); border-color:rgba(255,92,108,.4); }
.pill.warn{ color:#ffd877; background:rgba(245,179,1,.12); border-color:rgba(245,179,1,.4); }
.pill.info{ color:#9dc2ff; background:rgba(47,129,247,.12); border-color:rgba(47,129,247,.4); }
.pill.mute{ color:var(--muted); background:rgba(139,155,180,.08); border-color:rgba(139,155,180,.3); }

.page-head{ display:flex; align-items:flex-end; justify-content:space-between; gap:12px;
            flex-wrap:wrap; padding-bottom:12px; margin-bottom:14px; border-bottom:1px solid var(--line); }
.page-head h2{ margin:0; font-size:1.4rem; font-weight:800; }
.page-head .sub{ color:var(--muted); font-size:.8rem; margin-top:4px; }
.page-head .badges{ display:flex; gap:8px; flex-wrap:wrap; }

.sec{ margin: 18px 0 10px; }
.sec h3{ margin:0; font-size:1.02rem; font-weight:800; }
.sec .cap{ color:var(--muted); font-size:.76rem; margin-top:3px; }

.empty{ text-align:center; padding:26px 16px; border:1px dashed #24334f; border-radius:14px;
        color:var(--muted); background:rgba(13,20,32,.55); font-size:.86rem; line-height:2; }

.notice{ border-radius:12px; padding:12px 16px; font-size:.84rem; line-height:2; border:1px solid; }
.notice.warn{ background:rgba(245,179,1,.08); border-color:rgba(245,179,1,.35); color:#ffe6a8; }
.notice.danger{ background:rgba(255,92,108,.08); border-color:rgba(255,92,108,.35); color:#ffc9ce; }
.notice.info{ background:rgba(47,129,247,.08); border-color:rgba(47,129,247,.35); color:#cfe1ff; }

/* ---------------- pipeline strip ---------------- */
.stage-strip{ display:flex; gap:8px; flex-wrap:wrap; }
.stage{ flex:1 1 150px; min-width:150px; background:var(--panel); border:1px solid var(--line);
        border-radius:12px; padding:10px 12px; }
.stage .n{ color:var(--muted); font-size:.68rem; }
.stage .t{ font-size:.88rem; font-weight:700; margin-top:2px; display:flex; align-items:center; gap:7px; }
.dot{ width:8px; height:8px; border-radius:50%; display:inline-block; flex:0 0 8px; }
.dot.on{ background:var(--green); box-shadow:0 0 8px rgba(46,204,113,.9); }
.dot.off{ background:#3d4a63; }
.stage .d{ color:var(--muted); font-size:.7rem; margin-top:4px; }

/* ---------------- checklist steps ---------------- */
.step{ display:flex; gap:12px; background:var(--panel); border:1px solid var(--line);
       border-radius:12px; padding:12px 14px; margin-bottom:8px; }
.step .idx{ flex:0 0 30px; height:30px; border-radius:50%; display:grid; place-items:center;
            font-weight:800; font-size:.85rem; background:rgba(139,155,180,.12); color:var(--muted);
            border:1px solid rgba(139,155,180,.35); }
.step.done .idx{ background:rgba(46,204,113,.15); color:#7ee2a8; border-color:rgba(46,204,113,.45); }
.step.blocked .idx{ background:rgba(255,92,108,.15); color:#ff9aa4; border-color:rgba(255,92,108,.45); }
.step.pending .idx{ background:rgba(245,179,1,.15); color:#ffd877; border-color:rgba(245,179,1,.45); }
.step h4{ margin:0 0 3px; font-size:.92rem; font-weight:800; }
.step p{ margin:0; color:var(--muted); font-size:.79rem; line-height:1.95; }
.step .tag{ font-size:.7rem; font-weight:700; }

/* ---------------- streamlit chrome ---------------- */
div[data-testid="stVerticalBlockBorderWrapper"]{ background:rgba(13,20,32,.6); }
[data-testid="stExpander"]{ background:var(--panel); border:1px solid var(--line); border-radius:12px; }
[data-testid="stExpander"] details summary{ font-weight:700; font-size:.9rem; }
[data-testid="stAlert"]{ border-radius:12px; }
[data-testid="stButton"] button{ border-radius:10px; border:1px solid var(--line);
  background:var(--panel2); color:var(--text); font-weight:600; font-size:.85rem; transition:all .15s; }
[data-testid="stButton"] button:hover{ border-color:var(--accent); color:#cfe1ff; }
[data-testid="stButton"] button[kind="primary"]{
  background:linear-gradient(180deg,#2f81f7,#1c64d8); border-color:#2f81f7; color:#fff; }
[data-testid="stButton"] button:disabled{ opacity:.45; }
[data-testid="stDataFrame"], [data-testid="st.dataframe"]{
  border:1px solid var(--line); border-radius:12px; overflow:hidden; }
[data-testid="stAltairChart"]{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:10px 6px 4px; }
[data-testid="stPlotlyChart"]{ background:var(--panel); border:1px solid var(--line); border-radius:12px; }
[data-testid="stCodeBlock"] pre, pre[data-testid="stCode"]{
  background:#0a101a !important; border:1px solid var(--line); border-radius:12px; direction:ltr; text-align:left; }
div[data-testid="stHorizontalBlock"]{ gap:12px; }
[data-testid="stSelectbox"] label, [data-testid="stRadio"] label,
[data-testid="stSlider"] label, [data-testid="stTextInput"] label{ font-size:.85rem; font-weight:600; }
[data-testid="stSlider"] div[data-testid="stTickBarMin"], [data-testid="stSlider"] div[data-testid="stTickBarMax"]{ display:none; }
.streamlit-expanderHeader{ background:transparent; }
[data-testid="stMarkdownContainer"] p{ font-size:.9rem; }
[data-testid="stMarkdownContainer"] li{ font-size:.88rem; line-height:2.1; }
[data-testid="stMarkdownContainer"] code{ background:rgba(47,129,247,.1); border:1px solid rgba(47,129,247,.2);
  border-radius:6px; padding:1px 6px; font-size:.8rem; color:#9dc2ff; direction:ltr; display:inline-block; }
[data-testid="stToolbar"]{ display:none; }
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


# ------------------------------------------------------------------- widgets


def html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


def kpi(label: str, value: Any, sub: str = "", tone: str = "") -> None:
    cls = f"card {tone}".strip()
    sub_html = f'<div class="sub">{sub}</div>' if sub else ""
    html(
        f'<div class="{cls}"><div class="label">{label}</div>'
        f'<div class="value">{value}</div>{sub_html}</div>'
    )


def pill(text: str, tone: str = "mute") -> str:
    return f'<span class="pill {tone}">{text}</span>'


def page_header(title: str, subtitle: str, badges: str = "") -> None:
    html(
        f'<div class="page-head"><div><h2>{title}</h2>'
        f'<div class="sub">{subtitle}</div></div>'
        f'<div class="badges">{badges}</div></div>'
    )


def section(title: str, caption: str = "") -> None:
    cap_html = f'<div class="cap">{caption}</div>' if caption else ""
    html(f'<div class="sec"><h3>{title}</h3>{cap_html}</div>')


def empty_state(text: str) -> None:
    html(f'<div class="empty">{text}</div>')


def notice(kind: str, text: str) -> None:
    html(f'<div class="notice {kind}">{text}</div>')


# ------------------------------------------------------------------ data layer


@st.cache_data(ttl=30, show_spinner=False)
def db_tables() -> set:
    if not DB_PATH.exists():
        return set()
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=5)
        try:
            rows = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            return {r[0] for r in rows}
        finally:
            con.close()
    except Exception:
        return set()


@st.cache_data(ttl=10, show_spinner=False)
def db_query(sql: str, params: tuple = ()) -> pd.DataFrame:
    if not DB_PATH.exists():
        return pd.DataFrame()
    try:
        con = sqlite3.connect(str(DB_PATH), timeout=5)
        try:
            return pd.read_sql_query(sql, con, params=params)
        finally:
            con.close()
    except Exception:
        return pd.DataFrame()


def db_count(table: str) -> int:
    if table not in db_tables():
        return 0
    df = db_query(f"SELECT COUNT(*) AS n FROM {table}")
    try:
        return int(df["n"].iloc[0])
    except Exception:
        return 0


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
        return "(لاگی وجود ندارد — ایجنت را یک بار اجرا کنید)"
    try:
        content = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except Exception as exc:
        return f"(خواندن لاگ ممکن نشد: {exc})"


def latest_portfolio() -> Optional[Dict[str, Any]]:
    if "portfolio_states" not in db_tables():
        return None
    df = db_query("SELECT * FROM portfolio_states ORDER BY id DESC LIMIT 1")
    if df.empty:
        return None
    return df.iloc[0].to_dict()


def portfolio_history(limit: int = 300) -> pd.DataFrame:
    """Chronological equity history from persisted paper portfolio states."""
    if "portfolio_states" not in db_tables():
        return pd.DataFrame()
    df = db_query(
        "SELECT cash_usd, unrealized_pnl, realized_pnl, trade_count, created_at "
        "FROM portfolio_states ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    if df.empty:
        return pd.DataFrame()
    df = df.iloc[::-1].reset_index(drop=True)
    try:
        df["equity"] = df["cash_usd"].astype(float) + df["unrealized_pnl"].astype(float)
    except Exception:
        return pd.DataFrame()
    df["تاریخ"] = df["created_at"].astype(str).str.slice(5, 16)
    return df


def fmt_money(v: Any) -> str:
    try:
        f = float(v)
        sign = "-" if f < 0 else ""
        return f"{sign}${abs(f):,.2f}"
    except (TypeError, ValueError):
        return "-"


def fmt_pct(v: Any) -> str:
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return "-"


# --------------------------------------------------------------------- charts

CHART_H = 250
GRID = "#1c2942"
MUTED = "#8b9bb4"


def _axis_x(title: str = "") -> alt.X:
    return alt.X(title=title, labelColor=MUTED, titleColor=MUTED,
                 labelFontSize=11, titleFontSize=11, axis=alt.Axis(labelAngle=0))


def _axis_y(title: str = "") -> alt.Y:
    return alt.Y(title=title, labelColor=MUTED, titleColor=MUTED, titleFontSize=11,
                 gridColor=GRID, gridOpacity=.55)


def equity_chart(hist: pd.DataFrame) -> None:
    base = alt.Chart(hist).encode(x=_axis_x(""), y=_axis_y("equity ($)")
                                  .scale(zero=False))
    area = base.mark_area(color="#2f81f7", opacity=0.18)
    line = base.mark_line(color="#2f81f7", strokeWidth=2.2)
    points = base.mark_point(shape="circle", size=35, color="#8fc0ff").encode(
        tooltip=[alt.Tooltip("تاریخ:N", title="زمان"),
                 alt.Tooltip("equity:Q", title="ارزش پرتفوی", format=",.2f"),
                 alt.Tooltip("realized_pnl:Q", title="سود محقق", format=",.2f")]
    )
    st.altair_chart((area + line + points).properties(height=CHART_H).configure_view(
        stroke=GRID, strokeWidth=0), use_container_width=True)


def pnl_bars(df: pd.DataFrame) -> None:
    """df must have: نماد, pnl."""
    bar = alt.Chart(df).mark_bar(cornerRadius=4).encode(
        x=_axis_x(""),
        y=_axis_y("PnL ($)").scale(zero=True),
        color=alt.condition(alt.datum.pnl >= 0,
                            alt.value("#2ecc71"), alt.value("#ff5c6c")),
        tooltip=[alt.Tooltip("نماد:N", title="نماد"),
                 alt.Tooltip("pnl:Q", title="PnL ($)", format=",.2f")],
    ).properties(height=CHART_H)
    st.altair_chart(bar.configure_view(stroke=GRID, strokeWidth=0),
                    use_container_width=True)


def activity_chart(df: pd.DataFrame) -> None:
    """df must have: روز, تعداد."""
    bar = alt.Chart(df).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4,
                                 color="#7c5cff", opacity=.85).encode(
        x=_axis_x(""),
        y=_axis_y("تعداد معامله"),
        tooltip=[alt.Tooltip("روز:N", title="روز"),
                 alt.Tooltip("تعداد:Q", title="تعداد")],
    ).properties(height=CHART_H)
    st.altair_chart(bar.configure_view(stroke=GRID, strokeWidth=0),
                    use_container_width=True)


def whale_bars(df: pd.DataFrame) -> None:
    """df must have: کیف‌پول (short), معاملات."""
    bar = alt.Chart(df).mark_bar(cornerRadiusTopLeft=4, cornerRadiusBottomLeft=4,
                                 color="#2f81f7", opacity=.85).encode(
        y=alt.Y("کیف‌پول:N", sort="-x", labelColor=MUTED, title=""),
        x=alt.X("معاملات:Q", title="تعداد معامله", labelColor=MUTED,
                titleColor=MUTED, gridColor=GRID, gridOpacity=.55),
        tooltip=[alt.Tooltip("کیف‌پول:N", title="کیف‌پول"),
                 alt.Tooltip("معاملات:Q", title="معاملات"),
                 alt.Tooltip("حجم:Q", title="حجم ($)", format=",.0f")],
    ).properties(height=CHART_H + 20)
    st.altair_chart(bar.configure_view(stroke=GRID, strokeWidth=0),
                    use_container_width=True)


# ------------------------------------------------------- live-readiness facts


def _read_src(rel: str) -> str:
    try:
        return (SRC / rel).read_text(encoding="utf-8")
    except Exception:
        return ""


@st.cache_data(ttl=15, show_spinner=False)
def detect_facts(exec_mode_cfg: str, kill_switch: bool) -> Dict[str, Any]:
    """Read-only introspection of the code gates that block live trading."""
    m = re.search(r"LIVE_TRADING_ENABLED\s*=\s*(True|False)", _read_src("exchange/models.py"))
    return {
        "live_flag": m.group(1) if m else "نامشخص",
        "runtime_blocks_live": "live trading is not supported yet"
                               in _read_src("config/runtime.py"),
        "gateway_gates_live": "CODE_LIVE_DISABLED" in _read_src("gateway/gateway.py"),
        "cli_paper_only": "never live trading" in _read_src("cli.py"),
        "testnet_client_exists": "class HyperliquidTestnetClient" in
                                 _read_src("exchange/hyperliquid_testnet.py"),
        "testnet_key": bool(os.environ.get("WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY")),
        "testnet_wallet": bool(os.environ.get("WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS")),
        "testnet_url": bool(os.environ.get("WHALE_HYPERLIQUID_TESTNET_BASE_URL")),
        "exec_mode": exec_mode_cfg,
        "kill_switch": kill_switch,
        "db_exists": DB_PATH.exists(),
    }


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
        return {"valid": False, "issues": [{"field": "ui", "message": str(exc), "severity": "error"}]}


# -------------------------------------------------------------------- side bar

NAV = [
    "📊 داشبورد",
    "📦 پوزیشن‌ها",
    "🔄 معاملات",
    "🐳 نهنگ‌ها",
    "⚙️ تنظیمات و ریسک",
    "🚀 مسیر معامله واقعی",
    "📜 لاگ‌ها",
    "🎮 کنترل ایجنت",
]

st.sidebar.markdown(
    '<div class="brand"><div class="logo">🐋</div>'
    "<div><h1>هِرمِس · کپی‌ترید نهنگ‌ها</h1>"
    "<p>Hyperliquid · داشبورد نظارتی</p></div></div>",
    unsafe_allow_html=True,
)

page = st.sidebar.radio("بخش:", NAV, label_visibility="collapsed")
mode = st.sidebar.selectbox("WHALE_MODE", ["paper", "development", "production"], index=0)
st.sidebar.markdown("---")

running = _agent_running()
st.sidebar.markdown(
    "<div class='side-note'>وضعیت ایجنت</div>"
    + (pill("در حال اجرا ●", "ok") if running else pill("خاموش ○", "off")),
    unsafe_allow_html=True,
)
st.sidebar.markdown(
    "<div class='side-note' style='margin-top:10px'>کلید تست‌نت</div>"
    + (
        pill("در محیط تنظیم شده ✓", "ok")
        if os.environ.get("WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY")
        else pill("تنظیم نشده ✕", "warn")
    ),
    unsafe_allow_html=True,
)
st.sidebar.markdown("<div class='side-note' style='margin-top:10px'>حالت اجرا</div>",
                    unsafe_allow_html=True)
st.sidebar.markdown(pill("PAPER / TESTNET فقط", "info"), unsafe_allow_html=True)
st.sidebar.markdown(
    "<div class='side-note' style='margin-top:14px;border-top:1px solid var(--line);padding-top:10px'>"
    "هیچ کلید خصوصی در این داشبورد خوانده یا نمایش داده نمی‌شود؛ فقط وضعیت وجود/نبود."
    "</div>",
    unsafe_allow_html=True,
)
if st.sidebar.button("🔄 تازه‌سازی داده‌ها", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

status = load_status()
cfg = load_config()
exec_mode_cfg = str(((cfg.get("execution") or {}).get("mode")) or "paper")
risk_cfg = cfg.get("risk", {}) or {}
kill_switch = bool(risk_cfg.get("kill_switch_enabled"))
facts = detect_facts(exec_mode_cfg, kill_switch)
pf = latest_portfolio()

agent_tone = "ok" if running else ("warn" if status.get("state") == "stopped" else "off")
agent_text = "ایجنت در حال اجرا" if running else (
    "ایجنت ایستاده" if status.get("state") == "stopped" else "ایجنت خاموش")

page_header(
    page.split(" ", 1)[1],
    "نظارت بر سیگنال‌های نهنگ‌ها، فیلترهای استراتژی/ریسک و اجرای paper — بدون هیچ سفارش واقعی",
    pill(agent_text, agent_tone)
    + pill(f"WHALE_MODE: {mode}", "info")
    + pill(f"execution.mode: {exec_mode_cfg}", "info")
    + pill("LIVE: غیرفعال", "off"),
)

# ================================================================== pages =====

if page == "📊 داشبورد":

    @st.fragment(run_every=10)
    def dashboard() -> None:
        trades_n = db_count("trades")
        wallets_n = db_count("wallets")
        signals_n = db_count("processed_tids")

        equity = None
        if pf:
            try:
                equity = float(pf.get("cash_usd") or 0) + float(pf.get("unrealized_pnl") or 0)
            except (TypeError, ValueError):
                equity = None

        wins = int(pf.get("winning_trades") or 0) if pf else 0
        total = int(pf.get("trade_count") or 0) if pf else 0
        realized = float(pf.get("realized_pnl") or 0) if pf else 0.0
        unrealized = float(pf.get("unrealized_pnl") or 0) if pf else 0.0

        c1, c2, c3, c4, c5 = st.columns(5)
        with c1:
            kpi("ارزش پرتفوی (paper)", fmt_money(equity) if equity is not None else "-",
                "شروع: " + fmt_money(pf.get("starting_equity_usd")) if pf else "اجرای ایجنت را شروع کنید",
                "accent")
        with c2:
            kpi("سود/زیان محقق‌شده", fmt_money(realized) if pf else "-",
                tone="good" if realized > 0 else ("bad" if realized < 0 else ""))
        with c3:
            kpi("سود/زیان باز", fmt_money(unrealized) if pf else "-",
                tone="good" if unrealized > 0 else ("bad" if unrealized < 0 else ""))
        with c4:
            kpi("تعداد معاملات کپی‌شده", str(total) if pf else "0")
        with c5:
            kpi("نرخ برد", fmt_pct(100 * wins / total) if total else "-",
                f"{wins} برد / {int(pf.get('losing_trades') or 0) if pf else 0} باخت" if total else "")

        section("خط لوله پردازش سیگنال",
                "از دریافت داده تا اجرای paper — وضعیت هر مرحله بر اساس داده‌های واقعی")
        stages = [
            ("۱", "دریافت داده", "WebSocket / REST نهنگ‌ها", trades_n > 0 or wallets_n > 0),
            ("۲", "شناسایی سیگنال", "تشخیص fill و حذف تکرارها", signals_n > 0),
            ("۳", "موتور استراتژی", "فیلترهای قطعی ورودی", signals_n > 0),
            ("۴", "ریسک و سایزینگ", "سقف‌های سخت، هرگز توسط LLM", signals_n > 0),
            ("۵", "اجرا (paper)", "مدار paper در gateway", pf is not None),
            ("۶", "مانیتورینگ", "پوزیشن، PnL، هشدار ریسک", pf is not None),
        ]
        strip = "".join(
            f'<div class="stage"><div class="n">مرحله {n}</div>'
            f'<div class="t"><span class="dot {"on" if on else "off"}"></span>{t}</div>'
            f'<div class="d">{d}</div></div>'
            for n, t, d, on in stages
        )
        html(f'<div class="stage-strip">{strip}</div>')

        section("منحنی ارزش پرتفوی", "برگرفته از snapshotهای ذخیره‌شده paper")
        hist = portfolio_history()
        if not hist.empty and len(hist) >= 2:
            equity_chart(hist)
        else:
            empty_state(
                "هنوز snapshot کافی ثبت نشده است.<br>"
                "از «🎮 کنترل ایجنت» ایجنت را اجرا کنید تا پرتفوی paper ساخته و ذخیره شود."
            )

        section("عملکرد معاملات بسته‌شده", "سود/زیان هر معامله paper")
        rows: List[Dict[str, Any]] = []
        if pf and pf.get("closed_positions_data"):
            try:
                closed = json.loads(pf["closed_positions_data"])
                if isinstance(closed, list):
                    for pos in closed:
                        if isinstance(pos, dict):
                            pnl = pos.get("realized_pnl", pos.get("pnl", pos.get("net_pnl")))
                            rows.append({
                                "نماد": pos.get("coin", pos.get("symbol", "?")),
                                "pnl": float(pnl) if pnl is not None else 0.0,
                            })
            except Exception:
                rows = []
        if rows:
            pnl_bars(pd.DataFrame(rows))
        else:
            empty_state("هنوز معامله بسته‌شده‌ای وجود ندارد.")

        d1, d2 = st.columns(2)
        with d1:
            section("فعال‌ترین کیف‌پول‌های نهنگ")
            if "trades" in db_tables() and "wallets" in db_tables():
                wdf = db_query(
                    """
                    SELECT w.address AS address, COUNT(*) AS n,
                           COALESCE(SUM(t.notional_value), 0) AS vol
                    FROM trades t JOIN wallets w ON w.id = t.wallet_id
                    GROUP BY w.address ORDER BY n DESC LIMIT 10
                    """
                )
                if not wdf.empty:
                    wdf = wdf.copy()
                    wdf["کیف‌پول"] = wdf["address"].astype(str).str[:10] + "…"
                    wdf["معاملات"] = wdf["n"].astype(int)
                    wdf["حجم"] = wdf["vol"].astype(float)
                    whale_bars(wdf[["کیف‌پول", "معاملات", "حجم"]])
                else:
                    empty_state("داده‌ای ثبت نشده است.")
            else:
                empty_state("دیتابیس هنوز ساخته نشده است.")
        with d2:
            section("آخرین سیگنال‌های پردازش‌شده", "ضد تکرار (processed_tids)")
            if "processed_tids" in db_tables():
                sdf = db_query(
                    """
                    SELECT pt.coin, w.address AS address, datetime(pt.processed_at) AS at
                    FROM processed_tids pt JOIN wallets w ON w.id = pt.wallet_id
                    ORDER BY pt.id DESC LIMIT 10
                    """
                )
                if not sdf.empty:
                    sdf = sdf.copy()
                    sdf["address"] = sdf["address"].astype(str).str[:12] + "…"
                    st.dataframe(
                        sdf.rename(columns={"coin": "نماد", "address": "کیف‌پول", "at": "زمان"}),
                        use_container_width=True, hide_index=True,
                    )
                else:
                    empty_state("سیگنالی پردازش نشده است.")
            else:
                empty_state("دیتابیس هنوز ساخته نشده است.")

        if status:
            with st.expander("آخرین وضعیت ثبت‌شده ایجنت (state/agent_status.json)"):
                st.json(status)

    dashboard()

elif page == "📦 پوزیشن‌ها":

    @st.fragment(run_every=10)
    def positions_page() -> None:
        section("پوزیشن‌های باز پرتفوی paper", "از آخرین snapshot ذخیره‌شده")
        open_rows: List[Dict[str, Any]] = []
        if pf and pf.get("open_positions_data"):
            try:
                open_pos = json.loads(pf["open_positions_data"])
                if isinstance(open_pos, dict):
                    for sym, pos in open_pos.items():
                        if isinstance(pos, dict):
                            try:
                                size = float(pos.get("size") or 0)
                            except (TypeError, ValueError):
                                size = 0.0
                            open_rows.append({
                                "نماد": pos.get("coin", sym),
                                "جهت": "🟢 Long" if size > 0 else "🔴 Short",
                                "اندازه": size,
                                "قیمت ورود": pos.get("entry_price", pos.get("avg_entry_price")),
                                "اهرم": pos.get("leverage"),
                                "PnL باز": pos.get("unrealized_pnl", pos.get("pnl")),
                            })
            except Exception as exc:
                st.warning(f"خواندن پوزیشن‌های باز ممکن نشد: {exc}")
        if open_rows:
            st.dataframe(pd.DataFrame(open_rows), use_container_width=True, hide_index=True)
        else:
            empty_state("پوزیشن بازی وجود ندارد — یا ایجنت هنوز اجرا نشده است.")

        section("اسنپ‌شات پوزیشن‌های ردیابی‌شده نهنگ‌ها", "آخرین ۱۰۰ رکورد")
        df = db_query(
            """
            SELECT w.address AS wallet, p.coin, p.size, p.entry_price, p.leverage,
                   p.position_value, p.unrealized_pnl, p.margin_type
            FROM positions p JOIN wallets w ON w.id = p.wallet_id
            ORDER BY p.snapshot_time DESC LIMIT 100
            """
        )
        if df.empty:
            empty_state("داده‌ای موجود نیست (ایجنت را اجرا کنید).")
        else:
            df = df.copy()
            df["wallet"] = df["wallet"].astype(str).str[:12] + "…"
            st.dataframe(
                df.rename(columns={
                    "wallet": "کیف‌پول", "coin": "نماد", "size": "اندازه",
                    "entry_price": "قیمت ورود", "leverage": "اهرم",
                    "position_value": "ارزش", "unrealized_pnl": "PnL باز",
                    "margin_type": "نوع مارجین",
                }),
                use_container_width=True, hide_index=True,
            )

    positions_page()

elif page == "🔄 معاملات":
    section("۱۰۰ معامله اخیر نهنگ‌ها", "منبع: جدول trades")
    df = db_query(
        """
        SELECT w.address AS wallet, t.coin, t.side, t.price, t.size,
               t.notional_value AS notional, t.tid,
               datetime(t.timestamp/1000, 'unixepoch') AS time
        FROM trades t JOIN wallets w ON w.id = t.wallet_id
        ORDER BY t.timestamp DESC LIMIT 100
        """
    )
    if df.empty:
        empty_state("هنوز معامله‌ای ثبت نشده است.")
    else:
        df = df.copy()
        df["wallet"] = df["wallet"].astype(str).str[:12] + "…"
        df["side"] = df["side"].map({"B": "🟢 Buy", "A": "🔴 Sell"}).fillna(df["side"])
        st.dataframe(
            df.rename(columns={
                "wallet": "کیف‌پول", "coin": "نماد", "side": "جهت", "price": "قیمت",
                "size": "اندازه", "notional": "ارزش ($)", "tid": "TID", "time": "زمان",
            }),
            use_container_width=True, hide_index=True,
        )

    section("سیگنال‌های پردازش‌شده", "محافظت از تکرار — هر TID فقط یک بار")
    tids = db_query(
        """
        SELECT pt.tid, pt.coin, w.address AS wallet, datetime(pt.processed_at) AS processed_at
        FROM processed_tids pt JOIN wallets w ON w.id = pt.wallet_id
        ORDER BY pt.id DESC LIMIT 50
        """
    )
    if tids.empty:
        empty_state("داده‌ای موجود نیست.")
    else:
        tids = tids.copy()
        tids["wallet"] = tids["wallet"].astype(str).str[:12] + "…"
        st.dataframe(
            tids.rename(columns={"tid": "TID", "coin": "نماد",
                                 "wallet": "کیف‌پول", "processed_at": "زمان پردازش"}),
            use_container_width=True, hide_index=True,
        )

elif page == "🐳 نهنگ‌ها":
    section("کیف‌پول‌های ردیابی‌شده", "منبع: discovery.configured_addresses یا database در config.yaml")
    df = db_query(
        """
        SELECT w.address, w.is_active,
               (SELECT COUNT(*) FROM trades t WHERE t.wallet_id = w.id) AS trades,
               datetime(w.created_at) AS added_at
        FROM wallets w ORDER BY w.created_at DESC
        """
    )
    if df.empty:
        empty_state("هنوز کیف‌پولی اضافه نشده است — آدرس‌ها را در <b>config.yaml → discovery.configured_addresses</b> وارد کنید.")
    else:
        df = df.copy()
        df["is_active"] = df["is_active"].map({True: "✅ فعال", False: "⛔ غیرفعال"})
        st.dataframe(
            df.rename(columns={"address": "آدرس", "is_active": "وضعیت",
                               "trades": "تعداد معامله", "added_at": "تاریخ افزودن"}),
            use_container_width=True, hide_index=True,
        )

        section("خلاصه اسنپ‌شات حساب‌ها", "آخرین ۵۰ رکورد از account_snapshots")
        snap = db_query(
            """
            SELECT w.address AS wallet, s.account_value, s.total_margin_used,
                   s.total_ntl_pos,
                   datetime(s.snapshot_time/1000, 'unixepoch') AS time
            FROM account_snapshots s JOIN wallets w ON w.id = s.wallet_id
            ORDER BY s.snapshot_time DESC LIMIT 50
            """
        )
        if snap.empty:
            empty_state("داده‌ای موجود نیست.")
        else:
            snap = snap.copy()
            snap["wallet"] = snap["wallet"].astype(str).str[:12] + "…"
            st.dataframe(
                snap.rename(columns={
                    "wallet": "کیف‌پول", "account_value": "ارزش حساب",
                    "total_margin_used": "مارجین استفاده‌شده", "total_ntl_pos": "ارزش کل پوزیشن",
                    "time": "زمان",
                }),
                use_container_width=True, hide_index=True,
            )

elif page == "⚙️ تنظیمات و ریسک":
    section("سقف‌های مدیریت ریسک", "کاملاً قطعی در کد — هیچ پاسخ LLMی نمی‌تواند آن‌ها را دور بزند (فقط‌خواندنی)")
    if risk_cfg:
        r1, r2, r3, r4 = st.columns(4)
        with r1:
            kpi("حداکثر سرمایه", fmt_money(risk_cfg.get("max_total_capital_usd")))
        with r2:
            kpi("ریسک هر معامله", fmt_pct(risk_cfg.get("max_risk_per_trade_pct")))
        with r3:
            kpi("حداکثر اهرم", f"{risk_cfg.get('max_leverage', '-')}x")
        with r4:
            kpi("حداکثر ضرر روزانه", fmt_money(risk_cfg.get("max_daily_loss_usd")))
        r5, r6, r7, r8 = st.columns(4)
        with r5:
            kpi("پوزیشن همزمان", risk_cfg.get("max_simultaneous_positions", "-"))
        with r6:
            kpi("حداکثر افت سرمایه", fmt_pct(risk_cfg.get("max_drawdown_pct")))
        with r7:
            kpi("اکسپوزر هر دارایی", fmt_pct(risk_cfg.get("max_exposure_per_asset_pct")))
        with r8:
            kpi("کیل‌سوییچ", "روشن ✓" if kill_switch else "خاموش ✕",
                tone="good" if kill_switch else "warn")

        s1, s2, s3, s4 = st.columns(4)
        sizing = risk_cfg.get("sizing_mode", "-")
        with s1:
            kpi("حالت سایزینگ", str(sizing).replace("_", " "))
        with s2:
            kpi("سایز ثابت", fmt_money(risk_cfg.get("fixed_notional_usd")))
        with s3:
            kpi("حداقل نوتیشنال", fmt_money(risk_cfg.get("min_trade_notional_usd")))
        with s4:
            kpi("تحمل اسلیپیج", f"{risk_cfg.get('slippage_tolerance_bps', '-')} bps")

        with st.expander("کل بخش risk در config.yaml"):
            st.json(risk_cfg)
    else:
        empty_state("config.yaml یافت نشد.")

    section("حالت اجرا", "execution و app در config.yaml")
    app_cfg = cfg.get("app") or {}
    st.write(
        f"**execution.mode:** `{exec_mode_cfg}` · **app.env:** `{app_cfg.get('env', '-')}` · "
        f"**WHALE_MODE:** `{mode}`"
    )
    notice(
        "warn",
        "⚠️ معامله واقعی (LIVE) در این نسخه <b>عمداً غیرفعال</b> است و کد آن را رد می‌کند. "
        "مسیر مجاز: <code>paper → testnet → live</code> — جزئیات در بخش «🚀 مسیر معامله واقعی».",
    )

    section("وضعیت کلیدهای تست‌نت", "فقط وجود/نبود — مقدار هرگز نمایش داده نمی‌شود")
    k1, k2, k3 = st.columns(3)
    with k1:
        kpi("PRIVATE_KEY", "✅ موجود" if facts["testnet_key"] else "❌ خالی",
            tone="good" if facts["testnet_key"] else "warn")
    with k2:
        kpi("WALLET_ADDRESS", "✅ موجود" if facts["testnet_wallet"] else "❌ خالی",
            tone="good" if facts["testnet_wallet"] else "warn")
    with k3:
        kpi("BASE_URL (تست‌نت)", "✅ موجود" if facts["testnet_url"] else "❌ خالی",
            tone="good" if facts["testnet_url"] else "warn")
    st.caption(
        "متغیرها: WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY / "
        "WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS / WHALE_HYPERLIQUID_TESTNET_BASE_URL "
        "(در config.local.yaml یا env سرور، خارج از گیت)."
    )

    section("اعتبارسنجی پیکربندی (config-check)", "گزارش کاملاً redact شده — هیچ رمزی نمایش داده نمی‌شود")
    if st.button("▶️ اجرای config-check", type="primary"):
        with st.spinner("در حال بررسی پیکربندی…"):
            report = run_config_check(mode)
        st.json(report)

elif page == "🚀 مسیر معامله واقعی":

    notice(
        "danger",
        "⛔ در حال حاضر این سیستم فقط در حالت <b>PAPER / TESTNET</b> کار می‌کند و مسیر LIVE در "
        "چند لایه کدی <b>عمداً بسته</b> است. این صفحه فقط <b>راهنما و وضعیت‌سنجی فقط‌خواندنی</b> است؛ "
        "هیچ دکمه‌ای سفارش واقعی ارسال نمی‌کند.",
    )

    section("چک‌لیست آمادگی معامله واقعی", "وضعیت هر گام به‌صورت خودکار از کد و محیط استخراج می‌شود")

    has_trades = db_count("trades") > 0
    testnet_ready = facts["testnet_key"] and facts["testnet_wallet"]
    all_steps = [
        (
            "done" if has_trades else "pending",
            "اجرای کاغذی (paper) و جمع‌آوری داده",
            "ایجنت باید چند هفته در حالت paper اجرا شود، داده نهنگ‌ها جمع شود و سود/زیان، نرخ برد و "
            "رفتار سقف‌های ریسک سنجیده شود. معیار خروج: عملکرد پایدار و بدون نقض سقف‌ها. "
            + ("(دیتابیس داده دارد ✓)" if has_trades else "(هنوز داده‌ای در دیتابیس نیست ✕)"),
        ),
        (
            "done" if exec_mode_cfg in ("paper", "testnet") else "blocked",
            "تنظیم execution.mode معتبر",
            f"در config.yaml مقدار execution.mode باید paper یا testnet باشد (الان: {exec_mode_cfg}). "
            "مقدار live توسط اعتبارسنجی runtime با پیام «live trading is not supported yet» رد می‌شود.",
        ),
        (
            "done" if testnet_ready else "pending",
            "تنظیم کلید تست‌نت در محیط",
            "متغیرهای WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY، WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS "
            "و WHALE_HYPERLIQUID_TESTNET_BASE_URL باید در config.local.yaml یا env سرور تنظیم شوند "
            "(هرگز در گیت یا لاگ). "
            + ("(همه تنظیم شده‌اند ✓)" if testnet_ready else "(ناقص ✕)"),
        ),
        (
            "done" if facts["testnet_client_exists"] else "pending",
            "ساخت client تست‌نت و اتصال آن به gateway",
            "کلاس HyperliquidTestnetClient در exchange/hyperliquid_testnet.py آماده است، اما "
            "pipeline الان بدون exchange_client ساخته می‌شود؛ باید ExecutionGateway با "
            "exchange_client و mode=TESTNET سیم‌کشی شود.",
        ),
        (
            "blocked" if facts["live_flag"] == "False" else "done",
            "باز کردن کدهای مسدودکننده LIVE (نیازمند درخواست صریح)",
            f"LIVE_TRADING_ENABLED در exchange/models.py الان {facts['live_flag']} است؛ gateway هر درخواست "
            "LIVE را با کد live_trading_disabled رد می‌کند و CLI فقط paper اجرا می‌کند. باز کردن این مسیر "
            "نیازمند کد جدید، کلید ایمنی و تأیید صریح شماست.",
        ),
        (
            "done" if kill_switch else "pending",
            "فعال‌سازی و تست کیل‌سوییچ",
            "risk.kill_switch_enabled باید true باشد و عملکرد آن (قطع فوری همه معاملات) یک بار تست شود. "
            + ("(روشن ✓)" if kill_switch else "(خاموش ✕)"),
        ),
        (
            "pending",
            "حساب Hyperliquid واقعی و سرمایه اولیه کوچک",
            "کیف‌پول با USDC شارژشده در بخش Perpetuals، بهتر است ۱۰۰ تا ۵۰۰ دلار برای اولین اجرا؛ "
            "سقف‌های risk را متناسب با همان مبلغ کوچک تنظیم کنید.",
        ),
    ]
    for i, (state, title, desc) in enumerate(all_steps, 1):
        tag = {"done": '<span class="tag" style="color:#7ee2a8">✓ انجام شده</span>',
               "pending": '<span class="tag" style="color:#ffd877">◷ در انتظار</span>',
               "blocked": '<span class="tag" style="color:#ff9aa4">✕ مسدود در کد</span>'}[state]
        html(
            f'<div class="step {state}"><div class="idx">{i}</div>'
            f'<div><h4>{title} — {tag}</h4><p>{desc}</p></div></div>'
        )

    section("گام به گام تا اولین معامله واقعی")

    with st.expander("مرحله ۰ — پیش‌نیازها (خارج از کد)"):
        st.markdown(
            "- **حساب Hyperliquid**: کیف‌پول (فرضی/متامسک) را به صرافی وصل کنید و USDC واریز کنید؛ "
            "بخش Perpetuals را فعال کنید.\n"
            "- **ایمن‌سازی کلید**: کلید خصوصی فقط در `config.local.yaml` (gitignored) یا secret manager "
            "سرور باشد؛ هرگز در کد، لاگ، گیت یا این داشبورد.\n"
            "- **سرور ۲۴/۷**: پایتون ۳.۱۱+، پایگاه‌داده (config.yaml از Postgres می‌گوید؛ "
            "نسخه فعلی روی SQLite هم کار می‌کند) و اجرای پایدار (`systemd`/`docker`).\n"
            "- **پشتیبان‌گیری**: وضعیت پوزیشن‌ها و state را دوره‌ای backup کنید."
        )

    with st.expander("مرحله ۱ — paper (جایی که الان هستیم)"):
        st.code(
            "# config.yaml\n"
            "app.env: paper\n"
            "execution:\n"
            "  mode: paper\n\n"
            "# اجرا\n"
            "python -m whale_agent.cli config-check\n"
            "python -m whale_agent.cli start",
            language="bash",
        )
        st.markdown(
            "- در این حالت هیچ سفارشی به صرافی نمی‌رود؛ فقط سیگنال‌ها از فیلتر استراتژی و ریسک رد و "
            "به‌صورت شبیه‌سازی‌شده اجرا می‌شوند.\n"
            "- خروجی مورد انتظار: رکورد در `data/whale_agent.db`، وضعیت در "
            "`state/agent_status.json` و لاگ در `logs/whale_agent.log`.\n"
            "- **حداقل ۲ تا ۴ هفته** اجرا کنید و نرخ برد، افت سرمایه و تعداد ردشدن‌ها را از همین داشبورد "
            "بررسی کنید؛ اگر در paper سودآور نیست، در live هم نخواهد بود."
        )

    with st.expander("مرحله ۲ — testnet (قدم بعدی، بدون پول واقعی)"):
        st.code(
            "# config.local.yaml (هرگز کامیت نشود)\n"
            "# کلید تست‌نت را از صرافی تست‌نت بگیرید (فقط برای تست‌نت!)\n\n"
            "# env سرور\n"
            "WHALE_HYPERLIQUID_TESTNET_PRIVATE_KEY=...\n"
            "WHALE_HYPERLIQUID_TESTNET_WALLET_ADDRESS=0x...\n"
            "WHALE_HYPERLIQUID_TESTNET_BASE_URL=https://api.hyperliquid-testnet.xyz\n\n"
            "# config.yaml\n"
            "execution:\n"
            "  mode: testnet",
            language="bash",
        )
        st.markdown(
            "- آداپتور testnet آماده است (`src/whale_agent/exchange/hyperliquid_testnet.py`) و فقط به "
            "host تست‌نت (`api.hyperliquid-testnet.xyz`) اجازه اتصال دارد؛ endpoint تولیدی را رد می‌کند.\n"
            "- **سیم‌کشی موردنیاز**: پایپ‌لاین باید client را به gateway بدهد؛ الان "
            "`ExecutionGateway(paper_engine=...)` بدون `exchange_client` ساخته می‌شود:\n"
        )
        st.code(
            "from whale_agent.gateway import ExecutionGateway\n"
            "from whale_agent.exchange import HyperliquidTestnetClient\n\n"
            "client = HyperliquidTestnetClient()  # کلیدها از env\n"
            "gateway = ExecutionGateway(\n"
            "    paper_engine=paper_engine,\n"
            "    exchange_client=client,\n"
            "    mode=\"TESTNET\",\n"
            ")",
            language="python",
        )
        st.markdown(
            "- تست‌های موجود پوشش‌دهنده‌اند: `tests/test_exchange_hyperliquid_stage22.py`، "
            "`tests/test_testnet_e2e_stage23.py`، `tests/test_testnet_hardening_stage24.py`، "
            "`tests/test_testnet_end_to_end_stage25.py` و `tests/test_execution_gateway_stage20.py`.\n"
            "- در testnet دقیقاً همان config ریسک را نگه دارید و حداقل یک هفته بگذارید سفارش‌ها "
            "باز/بسته و لغو شوند تا امضای سفارش، مارجین و بسته‌شدن پوزیشن اثبات شود."
        )

    with st.expander("مرحله ۳ — LIVE: کدهایی که باید باز شوند (فقط با درخواست صریح شما)"):
        st.markdown(
            "مسیر live در این مخزن عمداً بسته است؛ باز کردن آن این موارد را می‌خواهد:\n"
            f"1. **پرچم واحد** — `src/whale_agent/exchange/models.py`: "
            f"`LIVE_TRADING_ENABLED = {facts['live_flag']}` و فقط با یک کلید ایمنی/درخواست صریح تغییر کند.\n"
            f"2. **اعتبارسنجی** — `src/whale_agent/config/runtime.py`: پیام «live trading is not supported yet» "
            f"برای `execution.mode: live` باید حذف/جایگزین شود "
            f"(الان فعال است: {'بله' if facts['runtime_blocks_live'] else 'خیر'}).\n"
            f"3. **گیت گیتوی** — `src/whale_agent/gateway/gateway.py::_route_live`: LIVE فقط وقتی "
            f"`client.live_trading_enabled` صادق باشد عبور می‌کند "
            f"(الان فعال است: {'بله' if facts['gateway_gates_live'] else 'خیر'}).\n"
            f"4. **CLI** — `src/whale_agent/cli.py`: فرمان start فقط paper اجرا می‌کند "
            f"(الان فعال است: {'بله' if facts['cli_paper_only'] else 'خیر'}).\n"
            "5. **کلاینت تولیدی** — آداپتور mainnet با امضای سفارش (EIP-712 و agent-wallet در Hyperliquid)؛ "
            "الان فقط کلاینت testnet داریم و host تولیدی را رد می‌کند.\n"
            "6. **سیم‌کشی config→pipeline** — ساخت gateway با client و mode از روی `execution.mode`.\n"
            "7. **تأیید انسانی** — هر سفارش واقعی یک گیت تأیید دستی (یا حداقل هشدار فوری) داشته باشد."
        )
        st.code(
            "# الگوی پیشنهادی برای کلید ایمنی (مثال — با درخواست صریح شما پیاده می‌شود)\n"
            "# os.environ.get(\"WHALE_CONFIRM_LIVE\") == \"I_UNDERSTAND_REAL_MONEY\"\n"
            "# plus config.execution.mode == \"live\"\n"
            "# plus risk.kill_switch_enabled == true",
            language="python",
        )

    with st.expander("مرحله ۴ — کنترل‌های ایمنی قبل از اولین سفارش واقعی"):
        st.markdown(
            "- **سرمایه کوچک** و سقف‌های واقعی در config: `max_total_capital_usd`، "
            "`max_daily_loss_usd`، `max_drawdown_pct`، `max_leverage`، `max_simultaneous_positions`.\n"
            "- `allow_trading_without_account_state: false` و "
            "`assume_safe_leverage_when_unknown: false` را **هرگز** true نکنید (این‌ها fail-open هستند).\n"
            "- `slippage_tolerance_bps` و `min_account_equity_usd` را متناسب با بازار تنظیم کنید.\n"
            "- **مانیتورینگ**: `monitor.alert_on_risk_breach` را روشن بگذارید، لاگ‌ها را روزانه چک کنید و "
            "کیل‌سوییچ را هم از داشبورد و هم از config در دسترس داشته باشید.\n"
            "- **اولین اجرا**: چند روز testnet بدون مشکل، سپس live با حداقل سایز "
            "(مثلاً `fixed_notional_usd: 10`)، سپس افزایش تدریجی.\n"
            "- انتظار واقع‌بینانه: کپی‌ترید با تأخیر شبکه و فیلترهای ریسک، هر سیگنالی را کپی نمی‌کند؛ "
            "سودآوری را با داده همین داشبورد بسنجید، نه با احساس."
        )

    section("حقیقت‌های فعلی سیستم", "استخراج خودکار از کد — برای همین دلیل معامله واقعی هنوز ممکن نیست")
    facts_df = pd.DataFrame([
        {"مورد": "LIVE_TRADING_ENABLED (exchange/models.py)", "مقدار": facts["live_flag"]},
        {"مورد": "اعتبارسنجی runtime برای execution.mode=live",
         "مقدار": "رد می‌کند" if facts["runtime_blocks_live"] else "مجاز"},
        {"مورد": "گیت گیتوی برای درخواست LIVE",
         "مقدار": "همیشه rejected" if facts["gateway_gates_live"] else "باز"},
        {"مورد": "اجرای CLI (start)",
         "مقدار": "فقط paper" if facts["cli_paper_only"] else "—"},
        {"مورد": "کلاینت testnet در کد",
         "مقدار": "موجود ✓" if facts["testnet_client_exists"] else "ندارد ✕"},
        {"مورد": "کلید تست‌نت در محیط",
         "مقدار": "تنظیم شده ✓" if facts["testnet_key"] else "خالی ✕"},
        {"مورد": "execution.mode (config.yaml)", "مقدار": exec_mode_cfg},
        {"مورد": "kill_switch_enabled", "مقدار": "روشن ✓" if kill_switch else "خاموش ✕"},
        {"مورد": "دیتابیس داده paper",
         "مقدار": "موجود ✓" if facts["db_exists"] else "ساخته نشده ✕"},
    ])
    st.dataframe(facts_df, use_container_width=True, hide_index=True)

    if st.button("▶️ اجرای config-check برای اعتبارسنجی پیکربندی", type="primary"):
        with st.spinner("در حال بررسی…"):
            report = run_config_check(mode)
        st.json(report)

elif page == "📜 لاگ‌ها":
    section("رویدادهای ایجنت", "logs/whale_agent.log")
    lines = st.slider("تعداد خطوط نمایشی", 50, 500, 120, step=50)
    st.code(tail_log(lines), language="log")
    if UI_LOG_FILE.exists():
        with st.expander("خروجی stdout ایجنت (از اجرا در همین داشبورد)"):
            try:
                txt = UI_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                st.code("\n".join(txt[-lines:]), language="log")
            except Exception as exc:
                st.warning(str(exc))

elif page == "🎮 کنترل ایجنت":
    section("کنترل اجرای ایجنت", "فقط pipeline امن paper اجرا می‌شود — هیچ سفارش واقعی ارسال نمی‌شود")

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("▶️ شروع ایجنت", type="primary", disabled=running, use_container_width=True):
            start_agent(mode)
            st.success("ایجنت شروع شد.")
            st.rerun()
    with col_b:
        if st.button("⏹ توقف ایجنت", disabled=not running, use_container_width=True):
            stop_agent()
            st.success("ایجنت متوقف شد.")
            st.rerun()
    with col_c:
        if st.button("🔌 تست status", use_container_width=True):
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

    st.markdown("")
    k1, k2, k3 = st.columns(3)
    proc: Optional[subprocess.Popen] = st.session_state.get("agent_proc")
    with k1:
        if running and proc is not None:
            kpi("وضعیت ایجنت", f"اجرا (PID {proc.pid})", tone="good")
        elif status:
            kpi("وضعیت ایجنت", str(status.get("state", "-")), tone="warn")
        else:
            kpi("وضعیت ایجنت", "خاموش", tone="bad")
    with k2:
        kpi("حالت اجرا", str(status.get("execution") or exec_mode_cfg), "paper فقط")
    with k3:
        kpi("معامله واقعی", "غیرفعال ✓",
            f"LIVE_TRADING_ENABLED = {facts['live_flag']}", "good")

    if status:
        with st.expander("وضعیت کامل (state/agent_status.json)"):
            st.json(status)

st.markdown(
    "<div style='margin:26px 0 4px;padding-top:12px;border-top:1px solid var(--line);"
    "color:var(--muted);font-size:.74rem;text-align:center'>"
    "Hermes Whale Copy-Trading Agent · داشبورد فقط‌خواندنی · Paper/Testnet only · "
    "هیچ کلید خصوصی در UI نمایش داده نمی‌شود</div>",
    unsafe_allow_html=True,
)
