"""
Configuration loader for Whale Copy-Trading Agent.
Loads config.yaml and optionally config.local.yaml (gitignored).
"""
from pathlib import Path
from typing import Any, Dict, Optional
import yaml
from pydantic import BaseModel, Field


class HyperliquidConfig(BaseModel):
    base_url: str = "https://api.hyperliquid.xyz"
    ws_url: str = "wss://api.hyperliquid.xyz/ws"
    rest_rate_limit_rps: int = 10
    ws_reconnect_delay_sec: int = 5
    ws_max_reconnect_delay_sec: int = 60


class DatabaseConfig(BaseModel):
    url: Optional[str] = None
    pool_size: int = 5
    max_overflow: int = 10
    pool_timeout: int = 30
    echo: bool = False


class IngestionConfig(BaseModel):
    markets: list[str] = Field(default_factory=list)
    snapshot_interval_sec: int = 60
    initial_lookback_days: int = 30
    max_trades_per_request: int = 1000


class TraderTrackingConfig(BaseModel):
    min_trade_count: int = 50
    min_history_days: int = 30
    max_tracked_traders: int = 100
    rescore_interval_hours: int = 6


class RiskConfig(BaseModel):
    max_total_capital_usd: float = 10000.0
    max_risk_per_trade_pct: float = 1.0
    max_position_size_usd: float = 2000.0
    max_leverage: int = 3
    max_simultaneous_positions: int = 5
    max_daily_loss_usd: float = 500.0
    max_drawdown_pct: float = 10.0
    max_exposure_per_asset_pct: float = 30.0
    max_correlated_exposure_pct: float = 50.0
    kill_switch_enabled: bool = True
    slippage_tolerance_bps: int = 50


class StrategyConfig(BaseModel):
    min_trader_win_rate: float = 0.55
    min_trader_profit_factor: float = 1.3
    max_trader_max_drawdown_pct: float = 25.0
    min_trader_sharpe: float = 1.0
    min_trade_size_usd: float = 100.0
    max_trade_age_sec: int = 300
    require_new_position: bool = True


class ExecutionConfig(BaseModel):
    mode: str = "paper"
    paper_starting_balance_usd: float = 10000.0
    paper_fee_bps: float = 2.5
    paper_slippage_bps: float = 5.0


class MonitorConfig(BaseModel):
    position_check_interval_sec: int = 10
    pnl_update_interval_sec: int = 5
    alert_on_risk_breach: bool = True
    alert_on_position_close: bool = True


class LLMConfig(BaseModel):
    enabled: bool = True
    provider: str = "nemotron"
    model: str = "nemotron-3-ultra"
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    temperature: float = 0.1
    max_tokens: int = 2000


class LoggingConfig(BaseModel):
    level: str = "INFO"
    format: str = "json"
    file: str = "logs/whale_agent.log"
    max_size_mb: int = 100
    backup_count: int = 5


class AppConfig(BaseModel):
    name: str = "whale-copy-trader"
    env: str = "paper"
    timezone: str = "UTC"
    hyperliquid: HyperliquidConfig = Field(default_factory=HyperliquidConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    ingestion: IngestionConfig = Field(default_factory=IngestionConfig)
    trader_tracking: TraderTrackingConfig = Field(default_factory=TraderTrackingConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


_config: Optional[AppConfig] = None


def load_config(config_path: Optional[Path] = None, local_path: Optional[Path] = None) -> AppConfig:
    """Load configuration from YAML files."""
    global _config

    if config_path is None:
        config_path = Path(__file__).parent.parent.parent.parent / "config.yaml"
    if local_path is None:
        local_path = config_path.with_name("config.local.yaml")

    with open(config_path, "r", encoding="utf-8") as f:
        data: Dict[str, Any] = yaml.safe_load(f) or {}

    if local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            local_data: Dict[str, Any] = yaml.safe_load(f) or {}
        _deep_merge(data, local_data)

    _config = AppConfig(**data)
    return _config


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> None:
    """Recursively merge override into base."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def get_config() -> AppConfig:
    """Get the loaded config (loads on first call)."""
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reset_config() -> None:
    """Reset config (mainly for testing)."""
    global _config
    _config = None