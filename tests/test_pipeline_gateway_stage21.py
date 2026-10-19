"""
Stage 21 — Pipeline → Execution Gateway tests.

Covers: end-to-end fill → strategy → risk → gateway → paper, duplicate TID,
strategy rejection, risk rejection, gateway rejection/error, paper execution,
persistent restart dedup, health/counter updates, live mode remains disabled,
no network calls, secret redaction on the pipeline error path.
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.ingestion.hyperliquid_client import Trade
from whale_agent.pipeline.service import LiveSignalPipeline, PipelineEvent
from whale_agent.gateway.models import ExecutionMode, ExecutionResult, GatewayOutcome
from whale_agent.exchange.models import LIVE_TRADING_ENABLED
from whale_agent.exchange.mock import MockExchangeClient
from whale_agent.gateway.gateway import ExecutionGateway


FORBIDDEN_NETWORK_TOKENS = (
    "import requests", "import aiohttp", "import socket",
    "import websockets", "urllib.request", "http.client",
    "import hyperliquid", "from hyperliquid",
)

TEST_DB_PATH = None


def setup_module():
    global TEST_DB_PATH
    from whale_agent.config import reset_config, load_config
    reset_config()
    load_config()

    temp_dir = Path(tempfile.mkdtemp(prefix="whale_test21_"))
    TEST_DB_PATH = temp_dir / "test.db"

    import whale_agent.config as config_module
    config_module._config.database.url = f"sqlite+aiosqlite:///{TEST_DB_PATH}"

    from whale_agent.database import init_db
    asyncio.run(init_db())


def teardown_module():
    global TEST_DB_PATH
    from whale_agent.database import close_db
    asyncio.run(close_db())
    if TEST_DB_PATH and TEST_DB_PATH.parent.exists():
        try:
            shutil.rmtree(TEST_DB_PATH.parent, ignore_errors=True)
        except PermissionError:
            pass  # Windows file-lock: environmental, not a code defect
    TEST_DB_PATH = None


@pytest.fixture
async def db_session():
    from whale_agent.database import Base, get_session
    async with get_session() as s:
        for table in reversed(Base.metadata.sorted_tables):
            await s.execute(table.delete())
        await s.commit()
        yield s


@pytest.fixture
def trade() -> Trade:
    return Trade(
        coin="BTC",
        side="B",
        px=50000.0,
        sz=0.1,
        time=1000000,
        tid=2100001,
        user="0x1234567890123456789012345678901234567890",
    )


@pytest.fixture
def pipeline(db_session) -> LiveSignalPipeline:
    from whale_agent.config import reset_config
    reset_config()
    p = LiveSignalPipeline()
    p.risk_engine.limits.kill_switch_enabled = False
    _prime_good_ranking(p, trade_user="0x1234567890123456789012345678901234567890")
    return p


def _prime_good_ranking(p: LiveSignalPipeline, trade_user: str) -> None:
    from whale_agent.ranking.ranking import TraderRanking
    wallet_id = hash(trade_user) % 100000
    p._wallet_rankings[str(wallet_id)] = TraderRanking(
        wallet_id=wallet_id,
        wallet_address=trade_user,
        rank=1,
        final_score=Decimal("0.8"),
        sample_confidence=Decimal("0.9"),
        performance_score=Decimal("0.9"),
        risk_score=Decimal("0.9"),
        consistency_score=Decimal("0.9"),
        activity_score=Decimal("0.9"),
        data_quality_score=Decimal("0.9"),
        total_closed_trades=50,
        win_rate=Decimal("70.0"),
        profit_factor=Decimal("3.0"),
        max_drawdown_pct=Decimal("5.0"),
        avg_return_pct=Decimal("2.0"),
        avg_holding_hours=Decimal("24.0"),
        trades_per_day=Decimal("1.0"),
        observation_days=30.0,
        data_quality_issues=[],
        explanation=["Excellent trader"],
    )


def gateway_result(tid: int, **over) -> ExecutionResult:
    base = dict(
        tid=tid,
        client_order_id=f"whale-{tid}",
        mode=ExecutionMode.PAPER.value,
        outcome=GatewayOutcome.EXECUTED.value,
        code="paper_filled",
        reason="paper order filled",
        paper_order_id="paper_test1",
    )
    base.update(over)
    return ExecutionResult(**base)


class SpyGateway:
    """Records calls; returns a canned result or raises."""

    def __init__(self, result: ExecutionResult | None = None, raises: Exception | None = None):
        self.mode = ExecutionMode.PAPER
        self.calls: list[tuple] = []
        self._result = result
        self._raises = raises

    async def execute(self, risk_decision, account_state=None, *, tid=None):
        self.calls.append((risk_decision, account_state, tid))
        if self._raises is not None:
            raise self._raises
        return self._result


# ------------------------------------------------- end-to-end paper path

class TestEndToEndPaper:
    @pytest.mark.asyncio
    async def test_fill_reaches_paper_through_gateway(self, pipeline, trade):
        result = await pipeline.process_fill(trade)
        assert result.event is PipelineEvent.PAPER_EXECUTED
        assert result.gateway_mode == ExecutionMode.PAPER.value
        assert result.gateway_outcome == GatewayOutcome.EXECUTED.value
        assert result.gateway_code == "paper_filled"
        assert result.paper_order_id and result.paper_order_id.startswith("paper_")
        assert result.risk_decision == "APPROVED"
        assert result.strategy_decision == "COPY_CANDIDATE"

    @pytest.mark.asyncio
    async def test_pipeline_never_calls_paper_engine_directly(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy_paper = MagicMock()
        spy = SpyGateway(result=gateway_result(trade.tid))
        p = LiveSignalPipeline(paper_engine=spy_paper, gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)

        result = await p.process_fill(trade)

        assert len(spy.calls) == 1                       # gateway entered once
        rd, acct, tid = spy.calls[0]
        assert rd.decision.value == "APPROVED"
        assert acct is not None and acct.equity_usd > 0
        # the fill TID is passed explicitly: StrategyDecision.source_tid is the
        # trader's wallet id, not a per-fill identifier.
        assert tid == trade.tid
        spy_paper.execute.assert_not_called()            # no bypass
        assert result.paper_order_id == "paper_test1"

    @pytest.mark.asyncio
    async def test_structured_status_is_json_safe(self, pipeline, trade):
        result = await pipeline.process_fill(trade)
        d = result.to_dict()
        assert d["event"] == "paper_executed"
        assert d["gateway_code"] == "paper_filled"
        assert d["gateway_duplicate"] is False
        import json
        json.dumps(d)  # must serialize without error


# ------------------------------------------------- duplicate / restart dedup

class TestDuplicateTid:
    @pytest.mark.asyncio
    async def test_duplicate_tid_ignored(self, pipeline, trade):
        r1 = await pipeline.process_fill(trade)
        r2 = await pipeline.process_fill(trade)
        assert r1.event is PipelineEvent.PAPER_EXECUTED
        assert r2.event is PipelineEvent.DUPLICATE_IGNORED
        assert pipeline.get_stats().duplicates_ignored == 1

    @pytest.mark.asyncio
    async def test_persistent_restart_dedup(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        p1 = LiveSignalPipeline()
        p1.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p1, trade.user)
        r1 = await p1.process_fill(trade)
        assert r1.event is PipelineEvent.PAPER_EXECUTED

        # simulate restart: fresh pipeline + fresh gateway, load DB tids
        p2 = LiveSignalPipeline()
        p2.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p2, trade.user)
        loaded = await p2.load_processed_tids_from_db()
        assert loaded >= 1
        r2 = await p2.process_fill(trade)
        assert r2.event is PipelineEvent.DUPLICATE_IGNORED


# ------------------------------------------------- rejections before gateway

class TestStrategyRejection:
    @pytest.mark.asyncio
    async def test_strategy_reject_never_reaches_gateway(self, db_session, trade):
        from whale_agent.config import reset_config
        from whale_agent.ranking.ranking import TraderRanking
        reset_config()
        spy = SpyGateway(result=gateway_result(trade.tid))
        p = LiveSignalPipeline(gateway=spy)
        wallet_id = hash(trade.user) % 100000
        p._wallet_rankings[str(wallet_id)] = TraderRanking(
            wallet_id=wallet_id, wallet_address=trade.user, rank=100,
            final_score=Decimal("0.1"), sample_confidence=Decimal("0.8"),
            performance_score=Decimal("0.2"), risk_score=Decimal("0.2"),
            consistency_score=Decimal("0.2"), activity_score=Decimal("0.2"),
            data_quality_score=Decimal("0.2"), total_closed_trades=10,
            win_rate=Decimal("20.0"), profit_factor=Decimal("0.5"),
            max_drawdown_pct=Decimal("50.0"), avg_return_pct=Decimal("0.5"),
            avg_holding_hours=Decimal("24.0"), trades_per_day=Decimal("0.5"),
            observation_days=30.0, data_quality_issues=[], explanation=["Low"],
        )
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.STRATEGY_REJECT
        assert spy.calls == []
        assert result.gateway_code is None


class TestRiskRejection:
    @pytest.mark.asyncio
    async def test_risk_reject_never_reaches_gateway(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy = SpyGateway(result=gateway_result(trade.tid))
        p = LiveSignalPipeline(gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = True
        _prime_good_ranking(p, trade.user)
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.RISK_REJECT
        assert spy.calls == []
        # rejected tid is still persisted -> no re-evaluation loop
        r2 = await p.process_fill(trade)
        assert r2.event is PipelineEvent.DUPLICATE_IGNORED


# ------------------------------------------------- gateway rejection / failure

class TestGatewayRejection:
    @pytest.mark.asyncio
    async def test_gateway_rejection_observable_and_persisted(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy = SpyGateway(result=gateway_result(
            trade.tid, outcome=GatewayOutcome.REJECTED.value,
            code="paper_rejected", reason="Max paper positions reached",
            paper_order_id=None,
        ))
        p = LiveSignalPipeline(gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.PAPER_REJECTED
        assert result.gateway_code == "paper_rejected"
        assert p.get_stats().paper_rejected == 1
        r2 = await p.process_fill(trade)
        assert r2.event is PipelineEvent.DUPLICATE_IGNORED

    @pytest.mark.asyncio
    async def test_gateway_generic_rejection(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy = SpyGateway(result=gateway_result(
            trade.tid, outcome=GatewayOutcome.REJECTED.value,
            code="risk_rejected", reason="late rejection", paper_order_id=None,
        ))
        p = LiveSignalPipeline(gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.GATEWAY_REJECTED
        assert p.get_stats().gateway_rejected == 1


class TestGatewayFailure:
    @pytest.mark.asyncio
    async def test_gateway_failure_fail_closed(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy = SpyGateway(result=gateway_result(
            trade.tid, outcome=GatewayOutcome.FAILED.value,
            code="exchange_error", reason="failed closed after 3 attempts",
            paper_order_id=None,
        ))
        spy._result.error_code = "timeout"
        p = LiveSignalPipeline(gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.GATEWAY_FAILED
        assert result.gateway_outcome == GatewayOutcome.FAILED.value
        assert p.get_stats().gateway_failed == 1
        assert p.get_stats().paper_executed == 0
        # fail closed: tid persisted, no retry
        r2 = await p.process_fill(trade)
        assert r2.event is PipelineEvent.DUPLICATE_IGNORED

    @pytest.mark.asyncio
    async def test_gateway_exception_sanitized_and_counted(self, db_session, trade):
        from whale_agent.config import reset_config
        reset_config()
        spy = SpyGateway(raises=RuntimeError("boom api_key=SuperSecret99"))
        p = LiveSignalPipeline(gateway=spy)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)
        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.ERROR
        assert "SuperSecret99" not in (result.error or "")
        assert "***" in (result.error or "")
        assert p.get_stats().errors == 1
        assert p._last_error and "SuperSecret99" not in p._last_error


# ------------------------------------------------- health / counters

class TestHealthCounters:
    @pytest.mark.asyncio
    async def test_execution_status_snapshot(self, pipeline, trade):
        status_before = pipeline.get_execution_status()
        assert status_before["execution_mode"] == "PAPER"
        assert status_before["live_trading_enabled"] is False
        assert status_before["gateway_last_result"] is None

        await pipeline.process_fill(trade)
        status = pipeline.get_execution_status()
        assert status["gateway_last_result"]["code"] == "paper_filled"
        assert status["gateway_last_result"]["outcome"] == "EXECUTED"
        assert status["gateway_last_ts"] > 0
        assert status["stats"]["paper_executed"] == 1
        assert pipeline.get_stats().successful_paths == 1

    @pytest.mark.asyncio
    async def test_gateway_idempotency_keys_on_explicit_tid(self):
        """Regression: the gateway cache must key on the fill TID, not source_tid.

        StrategyDecision.source_tid is the trader's wallet id, so two distinct
        fills from the same wallet share it; keying the gateway cache on it
        would falsely replay the first result instead of executing the second.
        Asserted at the gateway layer with a recording paper-engine stub, so the
        untouched Stage 8 engine's own source_tid-keyed dedup is not in play.
        """
        from whale_agent.config import reset_config
        from whale_agent.risk.models import (
            AccountState, RiskDecision, RiskDecisionType, SizingMode,
        )
        reset_config()

        class RecordingPaperEngine:
            def __init__(self):
                self.calls = 0

            def execute(self, risk_decision):
                self.calls += 1

                class _O:
                    order_id = f"paper_rec_{self.calls}"
                    status = "FILLED"
                return _O()

        rd = RiskDecision(
            decision=RiskDecisionType.APPROVED,
            source_tid=4242,                 # wallet id, shared by both fills
            wallet_address="0xabc",
            coin="BTC",
            direction="LONG",
            requested_notional=Decimal("1000"),
            approved_notional=Decimal("1000"),
            risk_checks=[],
            reasons=[],
            warnings=[],
            sizing_mode=SizingMode.FIXED_NOTIONAL,
            source_price=Decimal("50000"),
            timestamp=1000,
        )
        acct = AccountState(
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
        paper = RecordingPaperEngine()
        gw = ExecutionGateway(paper_engine=paper)

        r1 = await gw.execute(rd, acct, tid=111)
        r2 = await gw.execute(rd, acct, tid=222)
        r3 = await gw.execute(rd, acct, tid=111)

        # distinct fill ids -> two separate executions despite shared source_tid
        assert r1.outcome == "EXECUTED" and r2.outcome == "EXECUTED"
        assert r1.client_order_id == "whale-111"
        assert r2.client_order_id == "whale-222"
        assert r1.paper_order_id != r2.paper_order_id
        assert r1.duplicate is False and r2.duplicate is False
        assert paper.calls == 2

        # same fill id again -> cached replay, no second execution
        assert r3.duplicate is True
        assert r3.paper_order_id == r1.paper_order_id
        assert paper.calls == 2

    @pytest.mark.asyncio
    async def test_stats_partition_invariant(self, pipeline, trade):
        await pipeline.process_fill(trade)          # executed
        await pipeline.process_fill(trade)          # duplicate
        s = pipeline.get_stats()
        assert s.total_fills == (
            s.strategy_rejects + s.risk_rejects + s.paper_executed
            + s.paper_rejected + s.duplicates_ignored + s.errors
            + s.gateway_executed + s.gateway_rejected + s.gateway_failed
        )

    @pytest.mark.asyncio
    async def test_reset_clears_gateway_health_but_not_persistent_dedup(self, pipeline, trade):
        await pipeline.process_fill(trade)
        assert pipeline.get_execution_status()["gateway_last_result"] is not None
        pipeline.reset()
        # gateway health snapshot and stats are cleared...
        status = pipeline.get_execution_status()
        assert status["gateway_last_result"] is None
        assert status["gateway_last_ts"] is None
        assert status["stats"]["paper_executed"] == 0
        # ...but persistent DB dedup survives reset (intended safety).
        r = await pipeline.process_fill(trade)
        assert r.event is PipelineEvent.DUPLICATE_IGNORED
        assert pipeline.get_stats().duplicates_ignored == 1


# ------------------------------------------------- live stays disabled

class TestLiveModeDisabled:
    @pytest.mark.asyncio
    async def test_live_mode_rejected_without_exchange_call(self, db_session, trade):
        from whale_agent.config import reset_config
        from whale_agent.execution.engine import PaperExecutionEngine
        reset_config()
        client = MockExchangeClient()
        gw = ExecutionGateway(
            paper_engine=PaperExecutionEngine(), exchange_client=client, mode="LIVE"
        )
        p = LiveSignalPipeline(gateway=gw)
        p.risk_engine.limits.kill_switch_enabled = False
        _prime_good_ranking(p, trade.user)

        result = await p.process_fill(trade)
        assert result.event is PipelineEvent.GATEWAY_REJECTED
        assert result.gateway_code == "live_trading_disabled"
        assert result.exchange_order_id is None
        assert result.paper_order_id is None
        # nothing reached the exchange client
        assert len(client._orders) == 0
        assert await client.get_positions() == []
        assert p.live_trading_enabled is False
        assert p.execution_mode == "LIVE"  # mode is explicit, but still rejected

    def test_default_pipeline_mode_is_paper(self, db_session):
        from whale_agent.config import reset_config
        reset_config()
        p = LiveSignalPipeline()
        assert p.execution_mode == "PAPER"
        assert p.live_trading_enabled is False

    def test_live_trading_constant_false(self):
        assert LIVE_TRADING_ENABLED is False


# ------------------------------------------------- no network

class TestNoNetwork:
    def test_pipeline_and_gateway_have_no_network_imports(self):
        root = Path(__file__).parent.parent / "src" / "whale_agent"
        targets = [root / "pipeline" / "service.py"]
        targets += sorted((root / "gateway").glob("*.py"))
        targets += sorted((root / "exchange").glob("*.py"))
        for f in targets:
            text = f.read_text(encoding="utf-8")
            for token in FORBIDDEN_NETWORK_TOKENS:
                assert token not in text, f"{f.name}: {token}"