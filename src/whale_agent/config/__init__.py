"""
Configuration loader for Whale Copy-Trading Agent.
Loads config.yaml and optionally config.local.yaml (gitignored).
"""
from pathlib import Path
from typing import Any, Dict, Optional
import os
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


class DiscoveryConfig(BaseModel):
    providers: list[str] = Field(default_factory=lambda: ["database", "configured"])
    configured_addresses: list[str] = Field(default_factory=list)
    min_fills: int = 50
    min_closed_trades: int = 10
    min_observation_days: float = 30.0
    max_data_quality_issues: int = 5
    min_trading_days: int = 7


class RankingConfig(BaseModel):
    # Component weights (must sum to 1.0 for meaningful interpretation)
    performance_weight: float = 0.30
    risk_weight: float = 0.25
    consistency_weight: float = 0.15
    activity_weight: float = 0.15
    data_quality_weight: float = 0.15

    # Sample confidence parameters
    # Confidence = min_trades / (min_trades + half_life_trades)
    half_life_trades: int = 100  # trades for 50% confidence
    max_confidence: float = 0.95  # cap to prevent unlimited advantage

    # Normalization parameters
    # Win rate: linear 0-100% -> 0-1
    # Profit factor: log scale, cap at pf_cap
    profit_factor_cap: float = 5.0
    # Max drawdown: inverse, cap at dd_cap
    max_drawdown_cap: float = 50.0
    # Average return: linear, cap at return_cap
    avg_return_cap: float = 5.0  # 5% per trade
    # Consistency: based on return std dev
    return_std_cap: float = 10.0
    # Activity: log scale for trades per day
    trades_per_day_cap: float = 10.0

    # Minimum thresholds for eligibility (must match discovery filters)
    min_closed_trades: int = 10
    min_observation_days: float = 30.0
    max_data_quality_issues: int = 5
    min_trading_days: int = 7

    # Tie-breaking priority
    tiebreaker_order: list[str] = Field(default_factory=lambda: [
        "final_score",
        "sample_confidence",
        "total_closed_trades",
        "wallet_address"
    ])


class RiskConfig(BaseModel):
    # Hard risk limits (Stage 7)
    max_total_capital_usd: float = 10000.0
    max_risk_per_trade_pct: float = 1.0
    max_position_size_usd: float = 2000.0
    max_leverage: int = 3
    max_simultaneous_positions: int = 5
    max_daily_loss_usd: float = 500.0
    max_drawdown_pct: float = 10.0
    max_exposure_per_asset_pct: float = 30.0
    max_exposure_per_trader_pct: float = 20.0
    max_correlated_exposure_pct: float = 50.0
    min_account_equity_usd: float = 1000.0
    kill_switch_enabled: bool = True
    slippage_tolerance_bps: int = 50

    # Safety overrides (Stage 7 audit fixes) - MUST default to FALSE for fail-closed behavior
    # allow_trading_without_account_state: If true, permits trading when AccountState is unavailable
    # (daily-loss/drawdown checks will pass with warning instead of rejecting).
    # DANGEROUS: Only for controlled simulation/testing. DEFAULT FALSE.
    allow_trading_without_account_state: bool = False
    
    # assume_safe_leverage_when_unknown: If true, permits trading when source leverage is unknown
    # (leverage check will pass with warning instead of rejecting).
    # DANGEROUS: Only for controlled simulation/testing. DEFAULT FALSE.
    assume_safe_leverage_when_unknown: bool = False

    # Sizing configuration (Stage 7)
    sizing_mode: str = "fixed_notional"  # fixed_notional | percentage_of_equity | proportional_to_source
    fixed_notional_usd: float = 1000.0
    equity_percentage_pct: float = 1.0
    source_proportion_pct: float = 1.0
    max_proportion_notional_usd: float = 5000.0
    min_trade_notional_usd: float = 10.0
    max_trade_notional_usd: float = 2000.0


class StrategyConfig(BaseModel):
    min_trader_win_rate: float = 0.55
    min_trader_profit_factor: float = 1.3
    max_trader_max_drawdown_pct: float = 25.0
    min_trader_sharpe: float = 1.0
    min_trade_size_usd: float = 100.0
    max_trade_age_sec: int = 300
    require_new_position: bool = True


class StrategyEngineConfig(BaseModel):
    # Global enabled flag
    enabled: bool = True

    # Trader eligibility filters (Stage 5 outputs)
    min_trader_score: float = 0.5
    min_sample_confidence: float = 0.5

    # Trade size filters
    min_trade_notional: float = 10.0
    max_trade_notional: float = 100000.0

    # Asset filters (empty = all assets supported)
    supported_assets: list[str] = Field(default_factory=list)
    blocked_assets: list[str] = Field(default_factory=list)

    # Duplicate protection
    duplicate_policy: str = "reject_same_tid"  # reject_same_tid | reject_within_window
    duplicate_window_seconds: int = 300

    # Position context handling
    allow_position_adds: bool = True
    allow_position_reduces: bool = True
    allow_position_closes: bool = True
    allow_direction_reversals: bool = False

    # Rapid-fire protection
    rapid_trade_policy: str = "cooldown"  # cooldown | aggregate | reject | none
    cooldown_seconds: int = 60
    rapid_trade_window_seconds: int = 300
    max_trades_per_window: int = 3

    # Position state thresholds
    position_add_min_notional: float = 5.0
    position_add_max_size_multiplier: float = 2.0
    position_reduce_min_notional: float = 5.0

    # Logging and debugging
    log_rejections: bool = True
    log_acceptances: bool = True


class PaperConfig(BaseModel):
    """Paper trading configuration (Stage 8)."""
    enabled: bool = True
    starting_equity_usd: float = 10000.0
    execution_model: str = "source_price"  # source_price | source_price_with_slippage
    slippage_bps: float = 5.0  # basis points
    fee_bps: float = 2.5  # basis points (taker fee estimate)
    persist_state: bool = False  # if true, use database for paper state = False  # if true, use database for paper state

    # Safety: max concurrent paper positions
    max_paper_positions: int = 50

    # Idempotency: deduplication window for duplicate tid protection
    duplicate_tid_window_hours: int = 24


class ExecutionConfig(BaseModel):
    mode: str = "paper"
    paper_starting_balance_usd: float = 10000.0
    paper_fee_bps: float = 2.5
    paper_slippage_bps: float = 5.0

    # Paper trading (Stage 8)
    paper: PaperConfig = Field(default_factory=PaperConfig)


class MonitorConfig(BaseModel):
    position_check_interval_sec: int = 10
    pnl_update_interval_sec: int = 5
    alert_on_risk_breach: bool = True
    alert_on_position_close: bool = True


class PipelineConfig(BaseModel):
    """Stage 9 - Live Signal Pipeline Configuration."""
    enabled: bool = True
    tracked_wallets: list[str] = Field(default_factory=list)
    subscription_mode: str = "userFills"  # userFills | trades
    subscribed_coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    max_retries: int = 3
    retry_delay_sec: int = 2
    log_level: str = "INFO"
    persist_results: bool = False


class HealthConfig(BaseModel):
    """Stage 12 - Health Monitoring Configuration."""
    enabled: bool = True
    log_interval_sec: int = 60
    include_details: bool = True


class LLMConfig(BaseModel):
    enabled: bool = True
    provider: str = "nemotron"
    model: str = "nemotron-3-ultra"
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    temperature: float = 0.1
    max_tokens: int = 2000


class ExchangeCredentialsConfig(BaseModel):
    """Stage 19 — production exchange credentials.

    Loaded from config for forward compatibility, but NEVER used at this
    stage: live trading is deliberately disabled and no client may place
    real orders with these values.
    """

    api_key: Optional[str] = None
    api_secret: Optional[str] = None
    passphrase: Optional[str] = None
    wallet_address: Optional[str] = None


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
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    ranking: RankingConfig = Field(default_factory=RankingConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    strategy_engine: StrategyEngineConfig = Field(default_factory=StrategyEngineConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    exchange: ExchangeCredentialsConfig = Field(default_factory=ExchangeCredentialsConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)


_config: Optional[AppConfig] = None


def load_config(config_path: Optional[Path] = None, local_path: Optional[Path] = None) -> AppConfig:
    """Load configuration from YAML files, with env var overrides."""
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

    # Override database.url from environment variable if set
    db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if db_url:
        if "database" not in data or not isinstance(data["database"], dict):
            data["database"] = {}
        # Ensure async driver prefix for SQLAlchemy async engine
        if db_url.startswith("postgresql://"):
            db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql+asyncpg://", 1)
        data["database"]["url"] = db_url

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


from whale_agent.config.runtime import (  # noqa: E402
    MODE_ENV_VAR,
    RuntimeMode,
    RuntimeSettings,
    ValidationIssue,
    config_check_report,
    has_errors,
    is_secret_key,
    load_runtime_settings,
    redact_config,
    redact_url,
    redact_value,
    validate_config,
)

__all__ = [
    "AppConfig", "HyperliquidConfig", "DatabaseConfig", "IngestionConfig",
    "TraderTrackingConfig", "DiscoveryConfig", "RankingConfig", "RiskConfig",
    "StrategyConfig", "StrategyEngineConfig", "PaperConfig", "ExecutionConfig",
    "MonitorConfig", "PipelineConfig", "HealthConfig", "LLMConfig",
    "ExchangeCredentialsConfig", "LoggingConfig",
    "load_config", "get_config", "reset_config",
    "MODE_ENV_VAR", "RuntimeMode", "RuntimeSettings", "ValidationIssue",
    "config_check_report", "has_errors", "is_secret_key",
    "load_runtime_settings", "redact_config", "redact_url", "redact_value",
    "validate_config",
]