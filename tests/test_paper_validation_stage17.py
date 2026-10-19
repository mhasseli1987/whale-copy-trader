"""
Stage 17 — Paper trading validation & gating tests.

Deterministic, read-only validation of replay results against thresholds.
All tests use constructed ReplaySummary objects — no live services.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.execution.replay import (
    ReplayMetadata,
    ReplayPipelineStats,
    ReplayPortfolioResults,
    ReplaySummary,
)
from whale_agent.validation.paper_validator import (
    PaperTradingValidator,
    ValidationStatus,
    ValidationThresholds,
)

VALIDATOR_SRC = (
    Path(__file__).parent.parent / "src" / "whale_agent" / "validation" / "paper_validator.py"
)


def make_summary(
    total_trades=50,
    winning=30,
    losing=20,
    win_rate=Decimal("60.0"),
    total_pnl=Decimal("2500"),
    profit_factor=Decimal("1.8"),
    max_drawdown=Decimal("10.0"),
    max_exposure=Decimal("5000"),
    starting_equity=Decimal("10000"),
    trades_per_day=Decimal("1.0"),
    replay_id="replay_stage17",
):
    metadata = ReplayMetadata(
        replay_id=replay_id,
        start_timestamp=1640995200000,
        end_timestamp=1672531200000,
        wallet_addresses=["0xabc"],
        total_input_fills=total_trades,
    )
    pipeline = ReplayPipelineStats(
        fills_processed=total_trades,
        duplicate_fills_ignored=0,
        strategy_accepted=total_trades,
        strategy_rejected=0,
        risk_approved=total_trades,
        risk_rejected=0,
        paper_executions=total_trades,
        paper_rejected=0,
        errors=0,
    )
    portfolio = ReplayPortfolioResults(
        starting_equity=starting_equity,
        starting_cash=starting_equity,
        final_equity=starting_equity + total_pnl,
        final_cash=starting_equity,
        realized_pnl=total_pnl,
        unrealized_pnl=Decimal("0"),
        total_pnl=total_pnl,
        max_exposure=max_exposure,
        winning_trades=winning,
        losing_trades=losing,
        win_rate=win_rate,
        total_trades=total_trades,
        profit_factor=profit_factor,
        max_drawdown=max_drawdown,
        avg_return_pct=Decimal("25.0"),
        trades_per_day=trades_per_day,
    )
    return ReplaySummary(
        metadata=metadata,
        pipeline_stats=pipeline,
        portfolio_results=portfolio,
        wallet_analytics=[],
        report_generated_ms=0,
    )


def balanced_pnls():
    """30 wins of +100, 20 losses of -50, max consecutive loss run = 2."""
    pnls = []
    for _ in range(10):
        pnls.extend([
            Decimal("100"), Decimal("100"), Decimal("100"),
            Decimal("-50"), Decimal("-50"),
        ])
    return pnls


class TestValidationMetrics:
    def test_empty_replay_fails_gracefully(self):
        summary = make_summary(
            total_trades=0, winning=0, losing=0,
            win_rate=Decimal("0"), total_pnl=Decimal("0"),
            profit_factor=Decimal("0"), max_drawdown=Decimal("0"),
            max_exposure=Decimal("0"), trades_per_day=Decimal("0"),
        )
        result = PaperTradingValidator().validate(summary, [])
        assert result.status == ValidationStatus.FAIL
        names = [c.name for c in result.checks if not c.passed]
        assert "min_total_trades" in names
        assert result.metrics.total_trades == 0
        assert result.metrics.avg_win is None
        assert result.reasons

    def test_metric_calculation_from_sequence(self):
        result = PaperTradingValidator().validate(make_summary(), balanced_pnls())
        m = result.metrics
        assert m.total_trades == 50
        assert m.win_rate_pct == Decimal("60.0")
        assert m.total_pnl == Decimal("2500")
        assert m.profit_factor == Decimal("1.8")
        assert m.max_drawdown_pct == Decimal("10.0")
        assert m.avg_win == Decimal("100.000000")
        assert m.avg_loss == Decimal("50.000000")
        assert m.largest_win == Decimal("100")
        assert m.largest_loss == Decimal("50")
        assert m.max_consecutive_losses == 2
        assert m.max_exposure == Decimal("5000")
        assert m.max_exposure_pct == Decimal("50.000000")
        assert m.trades_per_day == Decimal("1.0")


class TestThresholds:
    def test_pass_with_default_thresholds(self):
        result = PaperTradingValidator().validate(make_summary(), balanced_pnls())
        assert result.status == ValidationStatus.PASS
        assert result.reasons == []

    def test_fail_with_multiple_reasons(self):
        summary = make_summary(
            win_rate=Decimal("10.0"), total_pnl=Decimal("-500"),
            profit_factor=Decimal("0.5"), max_drawdown=Decimal("40.0"),
        )
        result = PaperTradingValidator().validate(summary, balanced_pnls())
        assert result.status == ValidationStatus.FAIL
        failed = [c.name for c in result.checks if not c.passed]
        assert failed == [
            "min_win_rate_pct", "min_total_pnl",
            "min_profit_factor", "max_drawdown_pct",
        ]
        assert len(result.reasons) == 4

    def test_thresholds_from_dict(self):
        t = ValidationThresholds.from_dict({
            "min_total_trades": 100,
            "min_win_rate_pct": "70",
            "max_drawdown_pct": 5,
            "max_exposure_pct": "30",
        })
        assert t.min_total_trades == 100
        assert t.min_win_rate_pct == Decimal("70")
        assert t.max_drawdown_pct == Decimal("5")
        assert t.max_exposure_pct == Decimal("30")
        result = PaperTradingValidator(thresholds=t).validate(make_summary(), balanced_pnls())
        failed = [c.name for c in result.checks if not c.passed]
        assert "min_total_trades" in failed
        assert "min_win_rate_pct" in failed
        assert "max_exposure_pct" in failed

    def test_consecutive_losses_threshold(self):
        pnls = [Decimal("100"), Decimal("-50"), Decimal("-50"), Decimal("-50"), Decimal("100")]
        strict = ValidationThresholds(max_consecutive_losses=2)
        result = PaperTradingValidator(thresholds=strict).validate(make_summary(), pnls)
        assert result.status == ValidationStatus.FAIL
        assert any(
            c.name == "max_consecutive_losses" and not c.passed
            for c in result.checks
        )

    def test_profit_factor_infinite_when_no_losses(self):
        summary = make_summary(
            winning=10, losing=0, win_rate=Decimal("100.0"),
            profit_factor=Decimal("0"),
        )
        result = PaperTradingValidator().validate(summary, [Decimal("100")] * 10)
        pf_check = next(c for c in result.checks if c.name == "min_profit_factor")
        assert pf_check.passed is True
        assert "inf" in pf_check.actual

    def test_exposure_check_absent_when_threshold_none(self):
        result = PaperTradingValidator().validate(make_summary(), balanced_pnls())
        assert all(c.name != "max_exposure_pct" for c in result.checks)


class TestDeterminismAndExport:
    def test_deterministic_output(self):
        v = PaperTradingValidator()
        s = make_summary()
        p = balanced_pnls()
        r1 = v.validate(s, p)
        r2 = v.validate(s, p)
        assert r1.to_dict() == r2.to_dict()

    def test_json_export(self):
        result = PaperTradingValidator().validate(make_summary(), balanced_pnls())
        payload = json.loads(result.to_json())
        assert {"status", "replay_id", "reasons", "metrics", "checks", "thresholds"}.issubset(payload)
        assert payload["status"] == "PASS"
        assert payload["metrics"]["total_trades"] == 50
        assert isinstance(payload["metrics"]["win_rate_pct"], float)

    def test_decimal_precision(self):
        pnls = [Decimal("0.1"), Decimal("0.2"), Decimal("-0.3")]
        result = PaperTradingValidator().validate(make_summary(), pnls)
        m = result.metrics
        assert m.avg_win == Decimal("0.150000")
        assert m.avg_loss == Decimal("0.300000")
        assert m.largest_loss == Decimal("0.3")
        assert m.max_consecutive_losses == 1


class TestSafety:
    def test_read_only(self):
        summary = make_summary()
        before = summary.to_dict()
        PaperTradingValidator().validate(summary, balanced_pnls())
        assert summary.to_dict() == before

    def test_isolation_between_runs(self):
        v = PaperTradingValidator()
        s1 = make_summary(replay_id="r1", total_pnl=Decimal("100"))
        s2 = make_summary(replay_id="r2", total_pnl=Decimal("900"))
        r1 = v.validate(s1, balanced_pnls())
        r2 = v.validate(s2, balanced_pnls())
        assert r1.replay_id == "r1" and r2.replay_id == "r2"
        assert r1.metrics.total_pnl == Decimal("100")
        assert r2.metrics.total_pnl == Decimal("900")
        assert v.thresholds.min_total_pnl == Decimal("0.0")

    def test_no_live_api_or_forbidden_imports(self):
        text = VALIDATOR_SRC.read_text(encoding="utf-8").lower()
        for token in ("requests", "httpx", "aiohttp", "websockets", "socket",
                      "hyperliquid", "api_key", "private_key", "nemotron",
                      "openai", "language model", "exchange_connect"):
            assert token not in text, f"forbidden token in validator source: {token}"