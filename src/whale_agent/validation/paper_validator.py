"""
Stage 17 — Deterministic paper-trading validation & gating layer.

Reads existing Stage 15/16 replay results and validates them against
configurable thresholds. Produces PASS/FAIL with explicit deterministic
reasons and machine-readable dict/JSON export.

Safety:
- Read-only: never mutates the replay summary or any portfolio state.
- Isolated: no contact with the normal paper portfolio.
- No live market data fetching, no exchange calls, no credentials, no LLM.
- Deterministic: same input + same thresholds -> identical result.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional

from whale_agent.execution.replay import ReplaySummary

_Q6 = Decimal("0.000001")
_INF = float("inf")


def _dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _num(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(_dec(value))


class ValidationStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


@dataclass
class ValidationMetrics:
    """Computed validation metrics (Decimal throughout)."""

    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate_pct: Decimal = Decimal("0")
    total_pnl: Decimal = Decimal("0")
    profit_factor: Any = Decimal("0")  # Decimal or float('inf')
    max_drawdown_pct: Decimal = Decimal("0")
    avg_win: Optional[Decimal] = None
    avg_loss: Optional[Decimal] = None
    largest_win: Optional[Decimal] = None
    largest_loss: Optional[Decimal] = None
    max_consecutive_losses: int = 0
    max_exposure: Decimal = Decimal("0")
    max_exposure_pct: Optional[Decimal] = None
    trades_per_day: Decimal = Decimal("0")

    def to_dict(self) -> Dict[str, Any]:
        def _opt(v: Optional[Decimal]) -> Optional[float]:
            return None if v is None else float(v)

        return {
            "total_trades": self.total_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "win_rate_pct": float(self.win_rate_pct),
            "total_pnl": float(self.total_pnl),
            "profit_factor": (
                "inf" if self.profit_factor == _INF else float(self.profit_factor)
            ),
            "max_drawdown_pct": float(self.max_drawdown_pct),
            "avg_win": _opt(self.avg_win),
            "avg_loss": _opt(self.avg_loss),
            "largest_win": _opt(self.largest_win),
            "largest_loss": _opt(self.largest_loss),
            "max_consecutive_losses": self.max_consecutive_losses,
            "max_exposure": float(self.max_exposure),
            "max_exposure_pct": _opt(self.max_exposure_pct),
            "trades_per_day": float(self.trades_per_day),
        }


@dataclass
class ValidationThresholds:
    """Configurable PASS/FAIL gates. None disables a gate."""

    min_total_trades: int = 30
    min_win_rate_pct: Decimal = Decimal("45.0")
    min_total_pnl: Decimal = Decimal("0.0")
    min_profit_factor: Decimal = Decimal("1.2")
    max_drawdown_pct: Decimal = Decimal("25.0")
    max_exposure_pct: Optional[Decimal] = None
    max_consecutive_losses: Optional[int] = 8

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ValidationThresholds":
        t = cls()
        if "min_total_trades" in data:
            t.min_total_trades = int(data["min_total_trades"])
        if "min_win_rate_pct" in data:
            t.min_win_rate_pct = _dec(data["min_win_rate_pct"])
        if "min_total_pnl" in data:
            t.min_total_pnl = _dec(data["min_total_pnl"])
        if "min_profit_factor" in data:
            t.min_profit_factor = _dec(data["min_profit_factor"])
        if "max_drawdown_pct" in data:
            t.max_drawdown_pct = _dec(data["max_drawdown_pct"])
        if "max_exposure_pct" in data:
            raw = data["max_exposure_pct"]
            t.max_exposure_pct = None if raw is None else _dec(raw)
        if "max_consecutive_losses" in data:
            raw = data["max_consecutive_losses"]
            t.max_consecutive_losses = None if raw is None else int(raw)
        return t

    def to_dict(self) -> Dict[str, Any]:
        return {
            "min_total_trades": self.min_total_trades,
            "min_win_rate_pct": str(self.min_win_rate_pct),
            "min_total_pnl": str(self.min_total_pnl),
            "min_profit_factor": str(self.min_profit_factor),
            "max_drawdown_pct": str(self.max_drawdown_pct),
            "max_exposure_pct": (
                None if self.max_exposure_pct is None else str(self.max_exposure_pct)
            ),
            "max_consecutive_losses": self.max_consecutive_losses,
        }


@dataclass
class ValidationCheck:
    """One threshold evaluation with deterministic evidence."""

    name: str
    passed: bool
    actual: str
    threshold: str
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "actual": self.actual,
            "threshold": self.threshold,
            "reason": self.reason,
        }


@dataclass
class ValidationResult:
    """Complete validation outcome for one replay."""

    status: ValidationStatus
    replay_id: str
    reasons: List[str] = field(default_factory=list)
    metrics: ValidationMetrics = field(default_factory=ValidationMetrics)
    checks: List[ValidationCheck] = field(default_factory=list)
    thresholds: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "replay_id": self.replay_id,
            "reasons": list(self.reasons),
            "metrics": self.metrics.to_dict(),
            "checks": [c.to_dict() for c in self.checks],
            "thresholds": dict(self.thresholds),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)


class PaperTradingValidator:
    """
    Deterministic, read-only gate over replay results.

    Usage:
        validator = PaperTradingValidator(thresholds)
        result = validator.validate(replay_summary, trade_pnls)
    """

    def __init__(self, thresholds: Optional[ValidationThresholds] = None):
        self.thresholds = thresholds or ValidationThresholds()

    def validate(
        self,
        summary: ReplaySummary,
        trade_pnls: Optional[Iterable[Decimal]] = None,
    ) -> ValidationResult:
        pnls = [Decimal(p) for p in trade_pnls] if trade_pnls is not None else []
        metrics = self._compute_metrics(summary, pnls)
        checks = self._run_checks(metrics)
        reasons = [c.reason for c in checks if not c.passed]
        status = (
            ValidationStatus.PASS if all(c.passed for c in checks)
            else ValidationStatus.FAIL
        )
        return ValidationResult(
            status=status,
            replay_id=summary.metadata.replay_id,
            reasons=reasons,
            metrics=metrics,
            checks=checks,
            thresholds=self.thresholds.to_dict(),
        )

    def _compute_metrics(
        self, summary: ReplaySummary, pnls: List[Decimal]
    ) -> ValidationMetrics:
        portfolio = summary.portfolio_results

        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        gross_profit = sum(wins, Decimal("0"))
        gross_loss = abs(sum(losses, Decimal("0")))

        # Headline metrics come from the authoritative replay portfolio.
        # The trade sequence only supplies the distribution-only metrics.
        if portfolio.losing_trades == 0 and portfolio.winning_trades > 0:
            profit_factor: Any = _INF
        else:
            profit_factor = _dec(portfolio.profit_factor)

        max_consec = 0
        run = 0
        for p in pnls:
            if p < 0:
                run += 1
                max_consec = max(max_consec, run)
            else:
                run = 0

        max_exposure = _dec(portfolio.max_exposure)
        starting_equity = _dec(portfolio.starting_equity)
        exposure_pct = (
            (max_exposure / starting_equity * Decimal("100")).quantize(
                _Q6, rounding=ROUND_HALF_UP
            )
            if starting_equity > 0
            else None
        )

        return ValidationMetrics(
            total_trades=portfolio.total_trades,
            winning_trades=portfolio.winning_trades,
            losing_trades=portfolio.losing_trades,
            win_rate_pct=_dec(portfolio.win_rate),
            total_pnl=_dec(portfolio.total_pnl),
            profit_factor=profit_factor,
            max_drawdown_pct=_dec(portfolio.max_drawdown),
            avg_win=(
                (gross_profit / Decimal(len(wins))).quantize(
                    _Q6, rounding=ROUND_HALF_UP
                )
                if wins
                else None
            ),
            avg_loss=(
                (gross_loss / Decimal(len(losses))).quantize(
                    _Q6, rounding=ROUND_HALF_UP
                )
                if losses
                else None
            ),
            largest_win=max(wins) if wins else None,
            largest_loss=abs(min(losses)) if losses else None,
            max_consecutive_losses=max_consec,
            max_exposure=max_exposure,
            max_exposure_pct=exposure_pct,
            trades_per_day=_dec(portfolio.trades_per_day),
        )

    def _pf_str(self, value: Any) -> str:
        return "inf" if value == _INF else str(value)

    def _run_checks(self, m: ValidationMetrics) -> List[ValidationCheck]:
        t = self.thresholds
        checks: List[ValidationCheck] = []

        passed = m.total_trades >= t.min_total_trades
        checks.append(ValidationCheck(
            name="min_total_trades",
            passed=passed,
            actual=str(m.total_trades),
            threshold=str(t.min_total_trades),
            reason="" if passed else (
                f"total trades {m.total_trades} below minimum "
                f"{t.min_total_trades}"
            ),
        ))

        passed = m.win_rate_pct >= t.min_win_rate_pct
        checks.append(ValidationCheck(
            name="min_win_rate_pct",
            passed=passed,
            actual=str(m.win_rate_pct),
            threshold=str(t.min_win_rate_pct),
            reason="" if passed else (
                f"win rate {m.win_rate_pct}% below minimum "
                f"{t.min_win_rate_pct}%"
            ),
        ))

        passed = m.total_pnl >= t.min_total_pnl
        checks.append(ValidationCheck(
            name="min_total_pnl",
            passed=passed,
            actual=str(m.total_pnl),
            threshold=str(t.min_total_pnl),
            reason="" if passed else (
                f"total PnL {m.total_pnl} below minimum {t.min_total_pnl}"
            ),
        ))

        pf_actual = self._pf_str(m.profit_factor)
        passed = (
            True if m.profit_factor == _INF
            else m.profit_factor >= t.min_profit_factor
        )
        checks.append(ValidationCheck(
            name="min_profit_factor",
            passed=passed,
            actual=pf_actual,
            threshold=str(t.min_profit_factor),
            reason="" if passed else (
                f"profit factor {pf_actual} below minimum "
                f"{t.min_profit_factor}"
            ),
        ))

        passed = m.max_drawdown_pct <= t.max_drawdown_pct
        checks.append(ValidationCheck(
            name="max_drawdown_pct",
            passed=passed,
            actual=str(m.max_drawdown_pct),
            threshold=str(t.max_drawdown_pct),
            reason="" if passed else (
                f"max drawdown {m.max_drawdown_pct}% above limit "
                f"{t.max_drawdown_pct}%"
            ),
        ))

        if t.max_consecutive_losses is not None:
            passed = m.max_consecutive_losses <= t.max_consecutive_losses
            checks.append(ValidationCheck(
                name="max_consecutive_losses",
                passed=passed,
                actual=str(m.max_consecutive_losses),
                threshold=str(t.max_consecutive_losses),
                reason="" if passed else (
                    f"consecutive losses {m.max_consecutive_losses} above "
                    f"limit {t.max_consecutive_losses}"
                ),
            ))

        if t.max_exposure_pct is not None and m.max_exposure_pct is not None:
            passed = m.max_exposure_pct <= t.max_exposure_pct
            checks.append(ValidationCheck(
                name="max_exposure_pct",
                passed=passed,
                actual=str(m.max_exposure_pct),
                threshold=str(t.max_exposure_pct),
                reason="" if passed else (
                    f"exposure {m.max_exposure_pct}% above limit "
                    f"{t.max_exposure_pct}%"
                ),
            ))

        return checks