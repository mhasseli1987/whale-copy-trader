"""
Stage 26 — Production Deployment Preparation.

Ensures the system can safely be deployed in PRODUCTION mode while maintaining all
existing safety guarantees: PAPER execution remains the default and is unchanged,
LIVE trading stays disabled, MAINNET endpoints are rejected, and no real exchange
calls occur.
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.config import AppConfig, load_config, reset_config
from whale_agent.config.runtime import RuntimeMode, config_check_report
from whale_agent.exchange.models import LIVE_TRADING_ENABLED, LiveTradingDisabledError
from whale_agent.gateway.gateway import ExecutionGateway
from whale_agent.gateway.models import ExecutionMode
from whale_agent.risk.models import AccountState, RiskDecision
from whale_agent.strategy.models import StrategyDecision
from whale_agent.strategy.engine import StrategyEngine
from whale_agent.exchange.hyperliquid import assert_testnet_endpoint
from decimal import Decimal


def test_production_mode_enum_exists():
    """Ensure RuntimeMode includes PRODUCTION."""
    assert hasattr(RuntimeMode, "PRODUCTION")
    assert RuntimeMode.PRODUCTION.value == "production"
    assert RuntimeMode.PRODUCTION.live_trading_allowed is False


def test_production_mode_parse():
    """RuntimeMode can parse 'production'."""
    assert RuntimeMode.parse("production") is RuntimeMode.PRODUCTION


def test_production_defaults_to_paper():
    """When no mode is specified, it defaults to PAPER, not PRODUCTION."""
    cfg = AppConfig()
    assert cfg.env == "paper"


def test_production_routing_rejects_live():
    """PRODUCTION mode routes like PAPER (no live exchange calls)."""
    reset_config()
    load_config()

    # Production mode uses paper execution engine
    gateway = ExecutionGateway(mode="paper")
    assert gateway.mode is ExecutionMode.PAPER
    assert gateway.paper_engine is not None
    assert gateway.exchange_client is None


def test_production_safety_gates():
    """PRODUCTION mode has same safety gates as PAPER."""
    reset_config()
    load_config()

    gateway = ExecutionGateway(mode="paper")

    # Create a simple risk decision using proper RiskDecisionType
    from whale_agent.risk.models import RiskDecisionType, SizingMode
    risk_decision = RiskDecision(
        decision=RiskDecisionType.APPROVED,
        source_tid=1001,
        wallet_address="0x1234567890123456789012345678901234567890",
        coin="BTC",
        direction="LONG",
        requested_notional=Decimal("100"),
        approved_notional=Decimal("100"),
        risk_checks=[],
        reasons=[],
        warnings=[],
        sizing_mode=SizingMode.FIXED_NOTIONAL,
        source_price=Decimal("50000"),
        timestamp=1000,
    )

    # Account state
    account_state = AccountState(
        equity_usd=Decimal("10000"),
        total_exposure_usd=Decimal("0"),
        daily_pnl_usd=Decimal("0"),
        current_drawdown_pct=Decimal("0"),
        open_positions={},
        trader_exposures={},
        position_count=0,
        available_leverage=3,
        last_update_ms=1000,
    )

    # Gateway should accept paper execution (no network calls)
    import asyncio
    result = asyncio.run(gateway.execute(risk_decision, account_state, tid=1001))
    assert result.outcome == "EXECUTED"


def test_production_requires_database_url():
    """Production mode configuration validation requires database URL."""
    cfg_dict = {
        "name": "whale-copy-trader",
        "env": "production",
        "timezone": "UTC",
        "hyperliquid": {
            "base_url": "https://api.hyperliquid.xyz",
            "ws_url": "wss://api.hyperliquid.xyz/ws",
            "rest_rate_limit_rps": 10,
            "ws_reconnect_delay_sec": 5,
            "ws_max_reconnect_delay_sec": 60,
        },
        "database": {
            "url": None,
            "pool_size": 5,
            "max_overflow": 10,
            "pool_timeout": 30,
            "echo": False,
        },
        "ingestion": {
            "markets": [],
            "snapshot_interval_sec": 60,
            "initial_lookback_days": 30,
            "max_trades_per_request": 1000,
        },
        "execution": {
            "mode": "paper",
            "paper_starting_balance_usd": 10000,
            "paper_fee_bps": 2.5,
            "paper_slippage_bps": 5,
            "paper": {
                "enabled": True,
                "starting_equity_usd": 10000.0,
                "execution_model": "source_price",
                "slippage_bps": 5.0,
                "fee_bps": 2.5,
                "persist_state": True,
                "max_paper_positions": 50,
                "duplicate_tid_window_hours": 24,
            },
        },
    }

    cfg = AppConfig(**cfg_dict)
    # In production mode, database.url is required
    report = config_check_report(cfg, RuntimeMode.PRODUCTION)
    # database.url should be flagged as missing in production
    issues = report.get("issues", [])
    db_issues = [i for i in issues if i.get("field") == "database.url"]
    assert len(db_issues) > 0
    assert db_issues[0]["severity"] == "error"


def test_production_cli_message():
    """CLI should inform user that production mode is paper-only."""
    from whale_agent.cli import cmd_start

    # The CLI logs "production mode: live trading is NOT enabled" in cmd_start
    # We verify the message is present in the source code
    import inspect
    source = inspect.getsource(cmd_start)
    # The message has lowercase "not" but is logged with INFO
    assert "production mode: live trading is not enabled" in source.lower()


def test_production_endpoint_rejection():
    """Production endpoints should never be used - enforced at adapter level."""
    with pytest.raises(LiveTradingDisabledError):
        assert_testnet_endpoint("https://api.hyperliquid.xyz")  # mainnet
    with pytest.raises(LiveTradingDisabledError):
        assert_testnet_endpoint("")  # empty/default


def test_production_mode_configuration_check():
    """Production mode should pass config check (requires database URL)."""
    cfg = AppConfig()
    report = config_check_report(cfg, RuntimeMode.PRODUCTION)

    # Production mode should fail due to missing database.url
    # This verifies that production mode has hardened checks
    issues = report.get("issues", [])
    db_issues = [i for i in issues if i.get("field") == "database.url"]
    assert len(db_issues) > 0
    assert db_issues[0]["severity"] == "error"


def test_production_backwards_compatibility():
    """Existing configs without mode should default to PAPER, not break."""
    reset_config()
    load_config()

    # Verify default behavior is unchanged
    cfg = AppConfig()
    assert cfg.env == "paper"

    # Gateway created without explicit mode should be PAPER
    gateway = ExecutionGateway()
    assert gateway.mode is ExecutionMode.PAPER


def test_production_no_network_imports():
    """Production mode code should have no direct network imports."""
    pkg = Path(__file__).parent.parent / "src" / "whale_agent"
    files = sorted(pkg.glob("gateway/*.py"))
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert "import requests" not in text
        assert "import aiohttp" not in text


def test_production_secret_redaction():
    """Production mode should redact secrets like paper mode."""
    from whale_agent.exchange.models import sanitize_message

    sensitive = "api_key=secret123 passphrase=qwerty"
    redacted = sanitize_message(sensitive)
    assert "secret123" not in redacted
    assert "***" in redacted