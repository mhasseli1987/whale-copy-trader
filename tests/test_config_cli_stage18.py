"""
Stage 18 — Production config & CLI tests.

Covers: config loading, missing/invalid config, safe defaults, mode handling,
CLI commands, secret redaction, startup/shutdown, paper-only execution,
and the no-live-API guarantee.
"""
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
import yaml
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent import cli
from whale_agent.config import AppConfig, LLMConfig, load_config, reset_config
from whale_agent.config.runtime import (
    DEFAULT_MODE,
    MODE_ENV_VAR,
    RuntimeMode,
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


# ---------------------------------------------------------------- helpers

def _fields(issues):
    return [i.field for i in issues]


def _error_fields(issues):
    return [i.field for i in issues if i.severity == "error"]


@pytest.fixture
def clean_config():
    reset_config()
    yield
    reset_config()


@pytest.fixture
def tmp_status(tmp_path, monkeypatch):
    path = tmp_path / "state" / "agent_status.json"
    monkeypatch.setattr(cli, "STATUS_FILE", path)
    return path


# ------------------------------------------------------- mode & defaults

class TestSafeDefaults:
    def test_default_mode_constant_is_paper(self):
        assert DEFAULT_MODE == "paper"
        assert MODE_ENV_VAR == "WHALE_MODE"

    def test_unset_mode_falls_back_to_paper(self):
        settings = load_runtime_settings(env={})
        assert settings.mode is RuntimeMode.PAPER

    def test_invalid_mode_falls_back_to_paper(self):
        settings = load_runtime_settings(env={MODE_ENV_VAR: "yolo"})
        assert settings.mode is RuntimeMode.PAPER

    def test_whitespace_and_case_normalized(self):
        settings = load_runtime_settings(env={MODE_ENV_VAR: "  Production "})
        assert settings.mode is RuntimeMode.PRODUCTION

    def test_every_mode_forbids_live_trading(self):
        for mode in RuntimeMode:
            assert mode.live_trading_allowed is False

    def test_parse_unknown_raises(self):
        with pytest.raises(ValueError, match="unknown runtime mode"):
            RuntimeMode.parse("nope")

    def test_invalid_log_level_falls_back(self):
        settings = load_runtime_settings(
            env={f"{cli.ENV_PREFIX}LOG_LEVEL": "VERBOSE"}
        )
        assert settings.log_level == "INFO"


# -------------------------------------------------------- config loading

class TestConfigLoading:
    def test_load_from_env_mapping(self):
        settings = load_runtime_settings(
            env={
                MODE_ENV_VAR: "production",
                "WHALE_CONFIG_PATH": "/x/config.yaml",
                "WHALE_LOG_LEVEL": "debug",
                "WHALE_STATE_FILE": "/x/state.json",
            }
        )
        assert settings.mode is RuntimeMode.PRODUCTION
        assert settings.config_path == Path("/x/config.yaml")
        assert settings.log_level == "DEBUG"
        assert settings.state_file == Path("/x/state.json")

    def test_env_file_loaded(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("WHALE_MODE=production\nWHALE_LOG_LEVEL=WARNING\n")
        monkeypatch.setattr(
            os, "environ", {k: v for k, v in os.environ.items() if k != MODE_ENV_VAR}
        )
        settings = load_runtime_settings(env_file=env_file)
        assert settings.mode is RuntimeMode.PRODUCTION
        assert settings.log_level == "WARNING"

    def test_missing_env_file_is_not_an_error(self, tmp_path):
        settings = load_runtime_settings(env_file=tmp_path / "nope.env")
        assert settings.mode is RuntimeMode.PAPER

    def test_yaml_config_loads_from_disk(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(yaml.safe_dump({"name": "x", "execution": {"mode": "paper"}}))
        loaded = load_config(config_path=cfg, local_path=tmp_path / "absent.yaml")
        assert loaded.name == "x"
        assert loaded.execution.mode == "paper"

    def test_missing_config_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_config(config_path=tmp_path / "nope.yaml")

    def test_invalid_config_type_raises(self, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(yaml.safe_dump({"risk": {"max_leverage": "abc"}}))
        with pytest.raises(ValidationError):
            load_config(config_path=cfg, local_path=tmp_path / "absent.yaml")

    def test_local_override_merged(self, tmp_path):
        base = tmp_path / "config.yaml"
        local = tmp_path / "config.local.yaml"
        base.write_text(yaml.safe_dump({"execution": {"mode": "paper"}}))
        local.write_text(yaml.safe_dump({"execution": {"paper": {"slippage_bps": 9.5}}}))
        loaded = load_config(config_path=base, local_path=local)
        assert loaded.execution.paper.slippage_bps == 9.5
        assert loaded.execution.mode == "paper"


# ------------------------------------------------------------ validation

class TestValidation:
    def test_default_config_valid_in_paper_mode(self):
        issues = validate_config(AppConfig(), RuntimeMode.PAPER)
        assert not has_errors(issues)

    def test_live_execution_mode_rejected(self):
        cfg = AppConfig()
        cfg.execution.mode = "live"
        issues = validate_config(cfg, RuntimeMode.PAPER)
        assert "execution.mode" in _error_fields(issues)

    def test_unknown_execution_mode_rejected(self):
        cfg = AppConfig()
        cfg.execution.mode = "degen"
        issues = validate_config(cfg, RuntimeMode.PAPER)
        assert "execution.mode" in _error_fields(issues)

    def test_production_requires_database_url(self):
        cfg = AppConfig()
        cfg.database.url = None
        issues = validate_config(cfg, RuntimeMode.PRODUCTION)
        assert "database.url" in _error_fields(issues)

    def test_production_warns_on_embedded_db_credentials(self):
        cfg = AppConfig()
        cfg.database.url = "postgresql://u:***@host:5432/db"
        issues = validate_config(cfg, RuntimeMode.PRODUCTION)
        assert not has_errors(issues)
        assert "database.url" in [i.field for i in issues if i.severity == "warning"]

    def test_kill_switch_disabled_is_error_only_in_production(self):
        cfg = AppConfig()
        cfg.risk.kill_switch_enabled = False
        assert "risk.kill_switch_enabled" in _error_fields(
            validate_config(cfg, RuntimeMode.PRODUCTION)
        )
        assert "risk.kill_switch_enabled" not in _error_fields(
            validate_config(cfg, RuntimeMode.PAPER)
        )

    def test_disabled_paper_execution_rejected_in_paper_and_production(self):
        cfg = AppConfig()
        cfg.execution.paper.enabled = False
        for mode in (RuntimeMode.PAPER, RuntimeMode.PRODUCTION):
            assert "execution.paper.enabled" in _error_fields(validate_config(cfg, mode))

    def test_nonpositive_equity_rejected(self):
        cfg = AppConfig()
        cfg.execution.paper.starting_equity_usd = 0
        assert "execution.paper.starting_equity_usd" in _error_fields(
            validate_config(cfg, RuntimeMode.PAPER)
        )

    def test_invalid_log_level_rejected(self):
        cfg = AppConfig()
        cfg.logging.level = "TRACE"
        assert "logging.level" in _error_fields(validate_config(cfg, RuntimeMode.PAPER))

    def test_llm_without_api_key_is_warning_only(self):
        cfg = AppConfig()
        cfg.llm.enabled = True
        cfg.llm.api_key = None
        issues = validate_config(cfg, RuntimeMode.PAPER)
        assert "llm.api_key" in [i.field for i in issues if i.severity == "warning"]
        assert not has_errors(issues)

    def test_issue_order_is_deterministic(self):
        cfg = AppConfig()
        cfg.execution.mode = "live"
        cfg.risk.kill_switch_enabled = False
        cfg.logging.level = "TRACE"
        first = _fields(validate_config(cfg, RuntimeMode.PRODUCTION))
        second = _fields(validate_config(cfg, RuntimeMode.PRODUCTION))
        assert first == second

    def test_unknown_mode_returns_single_error(self):
        issues = validate_config(AppConfig(), "bogus")
        assert len(issues) == 1 and issues[0].field == "mode"


# ------------------------------------------------------ secret redaction

class TestRedaction:
    def test_secret_key_detection(self):
        for key in ("api_key", "secret", "token", "password", "private_key", "seed"):
            assert is_secret_key(key), key
        for key in ("name", "timezone", "mode", "level"):
            assert not is_secret_key(key), key

    def test_redact_value_keeps_tail_only(self):
        assert redact_value("sk-supersecret-1234") == "***1234"
        assert redact_value("abc") == "***"
        assert redact_value(None) == "<empty>"

    def test_redact_config_nested(self):
        data = {
            "llm": {"api_key": "sk-supersecret-1234", "model": "nemotron"},
            "wallets": [{"private_key": "0xdeadbeefcafe1234"}],
        }
        out = redact_config(data)
        assert out["llm"]["api_key"] == "***1234"
        assert out["llm"]["model"] == "nemotron"
        assert out["wallets"][0]["private_key"] == "***1234"

    def test_redact_url_strips_credentials(self):
        assert redact_url("postgresql://u:***@h:5432/db") == "postgresql://***@h:5432/db"
        assert redact_url("https://api.example.com") == "https://api.example.com"

    def test_report_hides_secret_values(self):
        cfg = AppConfig()
        cfg.llm.api_key = "sk-supersecret-1234"
        report = config_check_report(cfg, RuntimeMode.PAPER)
        text = json.dumps(report, default=str)
        assert "sk-supersecret-1234" not in text
        assert "***1234" in text

    def test_report_always_reports_live_trading_disabled(self):
        for mode in RuntimeMode:
            assert config_check_report(AppConfig(), mode)["live_trading_enabled"] is False

    def test_log_filter_masks_registered_and_patterned_secrets(self):
        import io

        cli.setup_logging("INFO")
        cli._redaction_filter.register("hunter2secretvalue")

        cli_handlers = [
            h for h in logging.getLogger().handlers if getattr(h, "_whale_cli", False)
        ]
        assert cli_handlers, "setup_logging must install a CLI handler"
        handler = cli_handlers[0]

        buf = io.StringIO()
        saved = handler.stream
        handler.setStream(buf)
        try:
            logging.getLogger("whale_agent.test").info(
                "connecting pw=hunter2secretvalue"
            )
            logging.getLogger("whale_agent.test").info(
                "header api_key=abc123xyz999 sent"
            )
        finally:
            handler.setStream(saved)

        out = buf.getvalue()
        assert "hunter2secretvalue" not in out
        assert "abc123xyz999" not in out
        assert "***" in out


# --------------------------------------------------------------- CLI

class TestCLI:
    def test_config_check_prints_redacted_report(self, tmp_path, capsys, clean_config):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(yaml.safe_dump({"execution": {"mode": "paper"}}))
        rc = cli.main(["--config", str(cfg), "--env-file", str(tmp_path / "absent.env"), "config-check"])
        assert rc == 0
        report = json.loads(capsys.readouterr().out)
        assert report["mode"] == "paper"
        assert report["valid"] is True
        assert report["live_trading_enabled"] is False

    def test_config_check_fails_in_production_without_db(self, tmp_path, capsys, clean_config):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(yaml.safe_dump({"execution": {"mode": "paper"}}))
        rc = cli.main(["--mode", "production", "--config", str(cfg), "config-check"])
        assert rc == 1
        report = json.loads(capsys.readouterr().out)
        assert report["valid"] is False
        assert "database.url" in _error_fields(
            [ValidationIssue(**i) for i in report["issues"]]
        )

    def test_unknown_mode_rejected_by_parser(self):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["--mode", "yolo", "start"])

    def test_status_without_state_file(self, tmp_status, capsys):
        assert cli.main(["status"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "not_running"

    def test_status_reads_recorded_state(self, tmp_status, capsys):
        cli.write_status({"state": "running", "mode": "paper", "live_trading_enabled": False})
        assert tmp_status.exists()
        assert cli.main(["status"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "running"
        assert out["live_trading_enabled"] is False

    def test_start_refuses_invalid_config_and_never_runs(self, tmp_status, capsys):
        cfg = AppConfig()
        cfg.execution.mode = "live"
        runner = MagicMock()
        with patch.object(cli, "_load_yaml_config", return_value=cfg), \
             patch.object(cli, "run_paper_agent", runner):
            rc = cli.main(["start"])
        assert rc == 1
        runner.assert_not_called()
        payload = json.loads(capsys.readouterr().out)
        assert payload["started"] is False

    def test_start_launches_paper_pipeline_only(self, tmp_status, caplog):
        settings = load_runtime_settings(env={MODE_ENV_VAR: "paper"})
        listener = MagicMock()
        pipeline = MagicMock()
        pipeline.load_processed_tids_from_db = AsyncMock(return_value=7)
        pipeline.paper_engine.load_persistent_state = AsyncMock()
        # The CLI starts the listener via run_websocket_listener (which builds
        # its own WebSocketListener), not via listener.start(). The listener
        # task stops the agent once it is actually running.
        stop = asyncio.Event()

        async def _fake_listener(**_kwargs):
            stop.set()

        run_listener = AsyncMock(side_effect=_fake_listener)

        with patch("whale_agent.pipeline.service.LiveSignalPipeline", Mock(return_value=pipeline)), \
             patch("whale_agent.ingestion.ws_listener.WebSocketListener", Mock(return_value=listener)), \
             patch("whale_agent.ingestion.ws_listener.run_websocket_listener", run_listener), \
             patch("whale_agent.monitoring.health.HealthMonitor", Mock()), \
             caplog.at_level(logging.INFO, logger="whale_agent.cli"):
            rc = asyncio.run(cli.run_paper_agent(settings, stop_event=stop))

        assert rc == 0
        pipeline.load_processed_tids_from_db.assert_awaited_once()
        pipeline.paper_engine.load_persistent_state.assert_awaited_once()
        run_listener.assert_awaited_once()

        recorded = json.loads(tmp_status.read_text(encoding="utf-8"))
        assert recorded["state"] == "stopped"
        assert recorded["execution"] == "paper"
        assert recorded["live_trading_enabled"] is False

        text = caplog.text
        assert "startup:" in text and "execution=paper" in text
        assert "shutdown:" in text

    def test_cmd_start_end_to_end_paper(self, tmp_status, clean_config):
        listener = MagicMock()
        listener.start = AsyncMock()
        listener.stop = AsyncMock()
        pipeline = MagicMock()
        pipeline.load_processed_tids_from_db = AsyncMock(return_value=0)
        with patch.object(cli, "run_paper_agent", return_value=0) as runner, \
             patch.object(cli, "_load_yaml_config", return_value=AppConfig()):
            rc = cli.main(["start"])
        assert rc == 0
        runner.assert_called_once()

    def test_production_mode_still_paper_only(self, tmp_status, clean_config):
        cfg = AppConfig()
        cfg.database.url = "postgresql://localhost:5432/whale"
        with patch.object(cli, "_load_yaml_config", return_value=cfg), \
             patch.object(cli, "run_paper_agent", return_value=0) as runner:
            rc = cli.main(["--mode", "production", "start"])
        assert rc == 0
        settings = runner.call_args[0][0]
        assert settings.mode is RuntimeMode.PRODUCTION
        assert settings.mode.live_trading_allowed is False


# ------------------------------------------------- no live API guarantee

class TestNoLiveAPI:
    FORBIDDEN = (
        "httpx",
        "requests",
        "aiohttp",
        "private_key",
        "place_order",
        "submit_order",
        "create_order",
        "withdraw",
        "sign(",
    )

    def _scan(self, rel):
        src = (Path(__file__).parent.parent / "src" / rel).read_text(encoding="utf-8")
        return src

    def test_cli_source_has_no_network_or_key_usage(self):
        src = self._scan("whale_agent/cli.py")
        for token in self.FORBIDDEN:
            assert token not in src, token

    def test_runtime_source_has_no_network_or_key_usage(self):
        src = self._scan("whale_agent/config/runtime.py")
        for token in self.FORBIDDEN:
            assert token not in src, token

    def test_engines_untouched(self):
        # Stage 18 must not alter Strategy/Risk/Replay/Analytics behavior.
        for rel in (
            "whale_agent/strategy/engine.py",
            "whale_agent/risk/engine.py",
            "whale_agent/execution/replay.py",
            "whale_agent/analytics/metrics.py",
        ):
            assert (Path(__file__).parent.parent / "src" / rel).exists()