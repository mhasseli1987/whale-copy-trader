"""
Stage 18 — Production CLI & paper-only runner.

Commands:
  config-check — validate configuration; print a secret-redacted JSON report
  start        — launch the existing paper pipeline (never live trading)
  status       — print the last recorded agent status

Safety:
  - Live trading is not implemented; `start` runs the paper pipeline only.
  - Secrets are never logged: registered values and common patterns are masked.
  - Startup/shutdown are logged and recorded to state/agent_status.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from whale_agent.config import load_config, reset_config
from whale_agent.config.runtime import (
    ENV_PREFIX,
    MODE_ENV_VAR,
    RuntimeMode,
    RuntimeSettings,
    config_check_report,
    has_errors,
    load_runtime_settings,
    validate_config,
)

logger = logging.getLogger("whale_agent.cli")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATUS_FILE = PROJECT_ROOT / "state" / "agent_status.json"

_SECRET_PATTERNS = (
    re.compile(
        r"(?i)\b(api[_-]?key|secret|token|password|passwd|private[_-]?key)\b\s*[=:]\s*\S+"
    ),
)


class SecretRedactingFilter(logging.Filter):
    """Mask registered secret values and common secret patterns in log records."""

    def __init__(self) -> None:
        super().__init__()
        self._secrets: set[str] = set()

    def register(self, value: Any) -> None:
        text = "" if value is None else str(value)
        if len(text) >= 4:
            self._secrets.add(text)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        masked = message
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret in masked:
                masked = masked.replace(secret, "***")
        for pattern in _SECRET_PATTERNS:
            masked = pattern.sub(r"\1=***", masked)
        if masked != message:
            record.msg = masked
            record.args = ()
        return True


_redaction_filter = SecretRedactingFilter()


def _install_filter(target: logging.Logger | logging.Handler) -> None:
    """Attach the redaction filter once to a logger or handler."""
    if not any(isinstance(f, SecretRedactingFilter) for f in target.filters):
        target.addFilter(_redaction_filter)


def setup_logging(level: str = "INFO") -> None:
    """
    Configure root logging with the secret-redaction filter installed.

    The filter is attached to every handler (not only the root logger):
    logging filters on a logger do not run for records propagated from
    child loggers, so handler-level installation is what actually masks
    secrets emitted by application modules.
    """
    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    _install_filter(root)
    if not any(
        isinstance(h, logging.StreamHandler) and getattr(h, "_whale_cli", False)
        for h in root.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
        handler._whale_cli = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    for handler in root.handlers:
        _install_filter(handler)


def register_config_secrets(config: Any) -> None:
    """Register known secret values so the log filter can mask them."""
    llm = getattr(config, "llm", None)
    if llm is not None:
        _redaction_filter.register(getattr(llm, "api_key", None))
    database = getattr(config, "database", None)
    if database is not None:
        _redaction_filter.register(getattr(database, "url", None))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_status(payload: Dict[str, Any]) -> None:
    """Atomically record agent status to STATE file."""
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8"
    )
    os.replace(tmp, STATUS_FILE)


def read_status() -> Optional[Dict[str, Any]]:
    if not STATUS_FILE.exists():
        return None
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _load_yaml_config(settings: RuntimeSettings) -> Any:
    reset_config()
    if settings.config_path is not None:
        return load_config(settings.config_path)
    return load_config()


def cmd_config_check(settings: RuntimeSettings) -> int:
    """Print a redacted validation report; exit 0 when valid, 1 on errors."""
    config = _load_yaml_config(settings)
    report = config_check_report(config, settings.mode)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report["valid"] else 1


def cmd_status(settings: RuntimeSettings) -> int:
    status = read_status()
    if status is None:
        status = {"state": "not_running", "mode": settings.mode.value}
    print(json.dumps(status, indent=2, sort_keys=True, default=str))
    return 0


async def run_paper_agent(
    settings: RuntimeSettings,
    stop_event: Optional[asyncio.Event] = None,
) -> int:
    """
    Launch the existing paper pipeline (WebSocket listener → pipeline) and run
    until ``stop_event`` is set. Paper execution only — no live trading path.
    """
    from whale_agent.pipeline.service import LiveSignalPipeline
    from whale_agent.ingestion.ws_listener import WebSocketListener, run_websocket_listener
    from whale_agent.monitoring.health import HealthMonitor
    from whale_agent.database.connection import init_db, close_db

    stop_event = stop_event or asyncio.Event()

    # Initialize database (creates tables; supports SQLite + PostgreSQL)
    await init_db()

    pipeline = LiveSignalPipeline()
    # Use run_websocket_listener which reads subscription_mode from config
    listener = WebSocketListener(pipeline=pipeline)
    _monitor = HealthMonitor(pipeline=pipeline, ws_listener=listener)

    loaded = await pipeline.load_processed_tids_from_db()

    # Restore the paper portfolio (so simulated equity/positions survive a
    # restart when execution.paper.persist_state is enabled). Paper only.
    await pipeline.paper_engine.load_persistent_state()

    write_status(
        {
            "state": "running",
            "mode": settings.mode.value,
            "execution": "paper",
            "live_trading_enabled": False,
            "pid": os.getpid(),
            "started_at": _now_iso(),
        }
    )
    logger.info(
        "startup: whale-copy-trader mode=%s execution=paper "
        "live_trading_enabled=False tids_loaded=%d",
        settings.mode.value,
        loaded,
    )

    # Start the WebSocket listener with config-driven subscription mode
    listener_task = asyncio.create_task(run_websocket_listener(pipeline=pipeline))
    try:
        await stop_event.wait()
    finally:
        logger.info("shutdown: stopping paper pipeline")
        listener_task.cancel()
        try:
            await listener_task
        except asyncio.CancelledError:
            pass
        try:
            await close_db()
        except Exception:
            pass
        write_status(
            {
                "state": "stopped",
                "mode": settings.mode.value,
                "execution": "paper",
                "live_trading_enabled": False,
                "pid": os.getpid(),
                "stopped_at": _now_iso(),
            }
        )
        logger.info("shutdown: complete")
    return 0


def cmd_start(settings: RuntimeSettings) -> int:
    """Validate config, then launch the paper pipeline. Never live trading."""
    config = _load_yaml_config(settings)
    register_config_secrets(config)
    setup_logging(settings.log_level or getattr(config.logging, "level", "INFO"))

    issues = validate_config(config, settings.mode)
    if has_errors(issues):
        for issue in issues:
            if issue.severity == "error":
                logger.error("config error: %s: %s", issue.field, issue.message)
        print(
            json.dumps(
                {
                    "started": False,
                    "errors": [
                        i.to_dict() for i in issues if i.severity == "error"
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 1

    if settings.mode is RuntimeMode.PRODUCTION:
        logger.info(
            "production mode: live trading is NOT enabled; "
            "running the paper pipeline only"
        )

    try:
        return asyncio.run(run_paper_agent(settings))
    except KeyboardInterrupt:
        logger.info("shutdown: interrupted by user")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whale-agent",
        description="Whale Copy-Trading Agent — paper only (live trading not implemented)",
    )
    parser.add_argument(
        "--mode",
        choices=[m.value for m in RuntimeMode],
        default=None,
        help="override WHALE_MODE (default: paper)",
    )
    parser.add_argument("--config", default=None, help="path to config.yaml")
    parser.add_argument("--env-file", default=None, help="path to .env file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("config-check", help="validate config; print redacted report")
    sub.add_parser("start", help="start the paper trading pipeline")
    sub.add_parser("status", help="print last recorded agent status")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    env: Optional[Dict[str, str]] = None
    if args.mode:
        env = {**os.environ, MODE_ENV_VAR: args.mode}
    settings = load_runtime_settings(
        env=env,
        env_file=Path(args.env_file) if args.env_file else None,
    )
    if args.config:
        settings.config_path = Path(args.config)

    setup_logging(settings.log_level)

    if args.command == "config-check":
        return cmd_config_check(settings)
    if args.command == "start":
        return cmd_start(settings)
    if args.command == "status":
        return cmd_status(settings)
    return 2  # pragma: no cover - argparse enforces a valid command


if __name__ == "__main__":
    sys.exit(main())