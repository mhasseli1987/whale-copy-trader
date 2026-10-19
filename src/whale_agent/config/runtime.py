"""
Stage 18 — Production configuration & runtime modes.

Central, validated configuration sourced from environment / .env, layered
on top of the YAML config (config.yaml + config.local.yaml).

Modes:
  development — local iteration; relaxed checks
  paper       — paper trading only (SAFE DEFAULT)
  production  — hardened checks; STILL paper execution (live trading is
                deliberately NOT enabled in this stage)

Security:
  - No private keys, no trading credentials, no live order placement.
  - Secret-bearing values are never returned unredacted by helpers here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # optional dependency already declared in pyproject.toml
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback when python-dotenv absent
    load_dotenv = None  # type: ignore[assignment]


MODE_ENV_VAR = "WHALE_MODE"
ENV_PREFIX = "WHALE_"
DEFAULT_MODE = "paper"
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

#: Substrings that mark a config key as secret-bearing (case-insensitive).
SECRET_KEY_MARKERS = (
    "key",
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "private",
    "passphrase",
    "mnemonic",
)

#: Keys whose values must never be printed, even if they look non-sensitive.
NEVER_PRINT_KEYS = ("seed", "signature", "authorization", "auth")


class RuntimeMode(str, Enum):
    """Supported runtime modes (Stage 18)."""

    DEVELOPMENT = "development"
    PAPER = "paper"
    PRODUCTION = "production"

    @property
    def live_trading_allowed(self) -> bool:
        """Always False — live trading is not implemented at this stage."""
        return False

    @classmethod
    def parse(cls, value: Any) -> "RuntimeMode":
        """Parse a mode string; raises ValueError on unknown input."""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(
                f"unknown runtime mode {value!r}; expected one of: {valid}"
            ) from exc


@dataclass
class ValidationIssue:
    """A single configuration problem."""

    field: str
    message: str
    severity: str = "error"  # error | warning

    def to_dict(self) -> Dict[str, str]:
        return {"field": self.field, "message": self.message, "severity": self.severity}


@dataclass
class RuntimeSettings:
    """Environment-derived runtime settings (independent of the YAML config)."""

    mode: RuntimeMode = RuntimeMode.PAPER
    config_path: Optional[Path] = None
    env_file: Optional[Path] = None
    log_level: str = "INFO"
    state_file: Optional[Path] = None


def _project_root() -> Path:
    """whale_agent/config/runtime.py -> src -> project root."""
    return Path(__file__).resolve().parents[3]


def load_runtime_settings(
    env: Optional[Dict[str, str]] = None,
    env_file: Optional[Path] = None,
) -> RuntimeSettings:
    """
    Build RuntimeSettings from the process environment (or a supplied mapping).

    A missing ``.env`` file is not an error. An unset or invalid
    ``WHALE_MODE`` falls back to the safe default (``paper``) and is reported
    through ``warnings`` by the caller's validation step.
    """
    source: Dict[str, str]
    if env is not None:
        source = dict(env)
    else:
        if load_dotenv is not None:
            resolved_env_file = env_file or (_project_root() / ".env")
            if resolved_env_file.exists():
                load_dotenv(resolved_env_file, override=False)
        source = dict(os.environ)

    raw_mode = (source.get(MODE_ENV_VAR) or "").strip()
    mode = RuntimeMode.PAPER
    if raw_mode:
        try:
            mode = RuntimeMode.parse(raw_mode)
        except ValueError:
            mode = RuntimeMode.PAPER

    raw_config = (source.get(f"{ENV_PREFIX}CONFIG_PATH") or "").strip()
    config_path = Path(raw_config) if raw_config else None

    raw_state = (source.get(f"{ENV_PREFIX}STATE_FILE") or "").strip()
    state_file = Path(raw_state) if raw_state else (_project_root() / "state" / "agent_state.json")

    log_level = (source.get(f"{ENV_PREFIX}LOG_LEVEL") or "INFO").strip().upper()
    if log_level not in VALID_LOG_LEVELS:
        log_level = "INFO"

    return RuntimeSettings(
        mode=mode,
        config_path=config_path,
        env_file=env_file,
        log_level=log_level,
        state_file=state_file,
    )


def is_secret_key(key: str) -> bool:
    """True when a config key name indicates a secret-bearing value."""
    lowered = str(key).lower()
    return any(marker in lowered for marker in SECRET_KEY_MARKERS) or any(
        marker in lowered for marker in NEVER_PRINT_KEYS
    )


def redact_value(value: Any) -> str:
    """Redact a secret, preserving at most the final 4 characters."""
    text = "" if value is None else str(value)
    if not text:
        return "<empty>"
    if len(text) <= 4:
        return "***"
    return f"***{text[-4:]}"


def redact_url(url: Any) -> str:
    """Strip embedded credentials from a URL for safe display."""
    text = "" if url is None else str(url)
    if "://" not in text:
        return text
    scheme, rest = text.split("://", 1)
    if "@" not in rest:
        return text
    _userinfo, host = rest.rsplit("@", 1)
    return f"{scheme}://***@{host}"


def redact_config(obj: Any) -> Any:
    """Deep-copy a config structure with every secret-bearing value redacted."""
    if isinstance(obj, dict):
        cleaned: Dict[Any, Any] = {}
        for k, v in obj.items():
            if is_secret_key(k):
                cleaned[k] = redact_value(v)
            elif isinstance(v, str) and str(k).lower().endswith("url") and "://" in v and "@" in v:
                cleaned[k] = redact_url(v)
            else:
                cleaned[k] = redact_config(v)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [redact_config(item) for item in obj]
    return obj


def validate_config(config: Any, mode: RuntimeMode) -> List[ValidationIssue]:
    """
    Deterministic validation of the loaded config for a given runtime mode.

    Ordering is fixed so the resulting issue list is reproducible.
    """
    issues: List[ValidationIssue] = []

    # 1. Mode must be a known value.
    try:
        mode = RuntimeMode.parse(mode)
    except ValueError as exc:
        issues.append(ValidationIssue("mode", str(exc), "error"))
        return issues

    # 2. Live trading is never permitted at this stage.
    execution = getattr(config, "execution", None)
    exec_mode = str(getattr(execution, "mode", "paper") or "paper").lower()
    if exec_mode in ("live", "real"):
        issues.append(
            ValidationIssue(
                "execution.mode",
                "live trading is not supported yet; use 'paper'",
                "error",
            )
        )
    elif exec_mode not in ("paper", "testnet"):
        issues.append(
            ValidationIssue(
                "execution.mode",
                f"unsupported execution mode {exec_mode!r}; use 'paper'",
                "error",
            )
        )

    # 3. Paper execution must be enabled for paper and production modes.
    if mode in (RuntimeMode.PAPER, RuntimeMode.PRODUCTION):
        paper = getattr(execution, "paper", None)
        if paper is not None and not getattr(paper, "enabled", True):
            issues.append(
                ValidationIssue(
                    "execution.paper.enabled",
                    f"paper execution must be enabled in {mode.value} mode",
                    "error",
                )
            )

    # 4. Kill switch posture.
    risk = getattr(config, "risk", None)
    if risk is not None and not getattr(risk, "kill_switch_enabled", True):
        severity = "error" if mode is RuntimeMode.PRODUCTION else "warning"
        issues.append(
            ValidationIssue(
                "risk.kill_switch_enabled",
                "global kill switch is disabled",
                severity,
            )
        )

    # 5. Database URL.
    database = getattr(config, "database", None)
    db_url = getattr(database, "url", None)
    if mode is RuntimeMode.PRODUCTION:
        if not db_url:
            issues.append(
                ValidationIssue(
                    "database.url",
                    "database.url is required in production mode",
                    "error",
                )
            )
        elif is_secret_key("password") and "@" in str(db_url):
            # URL may embed credentials — flagged only as a handling reminder.
            issues.append(
                ValidationIssue(
                    "database.url",
                    "database URL may embed credentials; keep it out of logs",
                    "warning",
                )
            )
    elif not db_url:
        issues.append(
            ValidationIssue(
                "database.url",
                "database.url is not set; persistence-dependent features will be unavailable",
                "warning",
            )
        )

    # 6. LLM API key presence (never its value).
    llm = getattr(config, "llm", None)
    if llm is not None and getattr(llm, "enabled", False) and not getattr(llm, "api_key", None):
        issues.append(
            ValidationIssue(
                "llm.api_key",
                "LLM is enabled but no api_key is configured",
                "warning",
            )
        )

    # 7. Logging level.
    logging_cfg = getattr(config, "logging", None)
    level = str(getattr(logging_cfg, "level", "INFO") or "INFO").upper()
    if level not in VALID_LOG_LEVELS:
        issues.append(
            ValidationIssue(
                "logging.level",
                f"invalid log level {level!r}; expected one of: {', '.join(VALID_LOG_LEVELS)}",
                "error",
            )
        )

    # 8. Paper starting equity must be positive.
    paper = getattr(execution, "paper", None)
    if paper is not None:
        equity = getattr(paper, "starting_equity_usd", None)
        try:
            if equity is not None and float(equity) <= 0:
                issues.append(
                    ValidationIssue(
                        "execution.paper.starting_equity_usd",
                        "must be greater than 0",
                        "error",
                    )
                )
        except (TypeError, ValueError):
            issues.append(
                ValidationIssue(
                    "execution.paper.starting_equity_usd",
                    "must be numeric",
                    "error",
                )
            )

    # 9. Exchange credentials may be configured for the future, but live
    #    trading is OFF at Stage 19 — flag presence, never values.
    exchange = getattr(config, "exchange", None)
    if exchange is not None and any(
        getattr(exchange, f, None) for f in ("api_key", "api_secret", "passphrase")
    ):
        issues.append(
            ValidationIssue(
                "exchange",
                "exchange credentials configured but live trading is disabled "
                "at this stage; they are not used",
                "warning",
            )
        )

    return issues


def has_errors(issues: List[ValidationIssue]) -> bool:
    """True when any issue has severity 'error'."""
    return any(issue.severity == "error" for issue in issues)


def config_check_report(config: Any, mode: RuntimeMode) -> Dict[str, Any]:
    """Machine-readable validation report with a redacted config dump."""
    issues = validate_config(config, mode)
    dump = config.model_dump() if hasattr(config, "model_dump") else {}
    return {
        "mode": RuntimeMode.parse(mode).value,
        "valid": not has_errors(issues),
        "live_trading_enabled": False,
        "issues": [issue.to_dict() for issue in issues],
        "config": redact_config(dump),
    }
