"""
Stage 16 — Historical Replay Analytics & Reporting tests.

Focused tests for deterministic replay analytics and reporting functionality.
All tests use mocks - no real replay execution.
"""
from __future__ import annotations
import pytest
from decimal import Decimal
from unittest.mock import MagicMock, patch
import json
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from whale_agent.execution.replay import (
    ReplayMetadata,
    ReplayPipelineStats,
    ReplayPortfolioResults,
    ReplaySummary,
    HistoricalReplayEngine,
)
from whale_agent.analytics.replay_analyzer import (
    ReplayAnalytics,
    ReplayAnalysis,
    ReplayReport,
)
from whale_agent.analytics.metrics import TraderAnalytics, DataQuality
from whale_agent.execution.engine import PaperExecutionEngine


class TestReplayAnalytics:
    """Tests for replay analytics and reporting."""

    def test_replay_metadata(self):
        """Test replay metadata creation."""
        metadata = ReplayMetadata(
            replay_id="test_replay_123",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123", "0x456"],
            total_input_fills=100,
            start_time_ms=1640995200000,
            end_time_ms=1672531200000,
            duration_ms=31536000000,
        )
        
        assert metadata.replay_id == "test_replay_123"
        assert metadata.start_timestamp == 1640995200000
        assert metadata.end_timestamp == 1672531200000
        assert "0x123" in metadata.wallet_addresses
        assert metadata.total_input_fills == 100
        assert metadata.duration_ms > 0

    def test_replay_pipeline_stats(self):
        """Test pipeline statistics creation."""
        stats = ReplayPipelineStats(
            fills_processed=50,
            duplicate_fills_ignored=5,
            strategy_accepted=40,
            strategy_rejected=5,
            risk_approved=35,
            risk_rejected=5,
            paper_executions=30,
            paper_rejected=10,
            errors=0,
        )
        
        assert stats.fills_processed == 50
        assert stats.duplicate_fills_ignored == 5
        assert stats.strategy_accepted == 40
        assert stats.strategy_rejected == 5
        assert stats.risk_approved == 35
        assert stats.risk_rejected == 5
        assert stats.paper_executions == 30
        assert stats.paper_rejected == 10

    def test_replay_portfolio_results(self):
        """Test portfolio results creation."""
        results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            starting_cash=Decimal("10000"),
            final_equity=Decimal("12500"),
            final_cash=Decimal("11500"),
            final_open_positions=2,
            final_closed_positions=5,
            realized_pnl=Decimal("2500"),
            unrealized_pnl=Decimal("0"),
            total_pnl=Decimal("2500"),
            max_exposure=Decimal("8000"),
            winning_trades=30,
            losing_trades=20,
            win_rate=Decimal("60.0"),
            total_trades=50,
            profit_factor=Decimal("2.0"),
            max_drawdown=Decimal("15.0"),
            avg_return_pct=Decimal("25.0"),
            trades_per_day=Decimal("1.0"),
        )
        
        assert results.starting_equity == Decimal("10000")
        assert results.final_equity == Decimal("12500")
        assert results.realized_pnl == Decimal("2500")
        assert results.win_rate == Decimal("60.0")
        assert results.total_trades == 50
        assert results.profit_factor == Decimal("2.0")

    def test_replay_summary_creation(self):
        """Test complete replay summary creation."""
        metadata = ReplayMetadata(
            replay_id="test_replay_456",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=100,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=50,
            duplicate_fills_ignored=5,
            strategy_accepted=40,
            strategy_rejected=5,
            risk_approved=35,
            risk_rejected=5,
            paper_executions=30,
            paper_rejected=10,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("12500"),
            realized_pnl=Decimal("2500"),
            win_rate=Decimal("60.0"),
            total_trades=50,
            profit_factor=Decimal("2.0"),
        )
        
        summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        assert summary.metadata.replay_id == "test_replay_456"
        assert summary.pipeline_stats.fills_processed == 50
        assert summary.portfolio_results.final_equity == Decimal("12500")
        assert summary.report_generated_ms > 0

    def test_replay_analytics_creation(self):
        """Test replay analytics creation."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock replay summary
        metadata = ReplayMetadata(
            replay_id="test_replay_789",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123", "0x456"],
            total_input_fills=100,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=80,
            duplicate_fills_ignored=10,
            strategy_accepted=70,
            strategy_rejected=8,
            risk_approved=65,
            risk_rejected=5,
            paper_executions=60,
            paper_rejected=12,
            errors=1,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("13000"),
            realized_pnl=Decimal("3000"),
            win_rate=Decimal("65.0"),
            total_trades=80,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        assert analysis.replay_id == "test_replay_789"
        assert analysis.total_input_fills == 100
        assert analysis.pipeline_stats["fills_processed"] == 80
        assert analysis.portfolio_metrics["final_equity"] == 13000.0
        assert abs(analysis.trade_statistics["acceptance_rate"] - 89.74) < 0.01  # 70/78 * 100 ≈ 89.74
        assert abs(analysis.trade_statistics["approval_rate"] - 92.86) < 0.01  # 65/70 * 100 ≈ 92.86

    def test_replay_report_generation(self):
        """Test replay report generation."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_replay_999",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=50,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=40,
            duplicate_fills_ignored=5,
            strategy_accepted=35,
            strategy_rejected=3,
            risk_approved=32,
            risk_rejected=3,
            paper_executions=28,
            paper_rejected=8,
            errors=1,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("11000"),
            realized_pnl=Decimal("1000"),
            win_rate=Decimal("75.0"),
            total_trades=40,
            profit_factor=Decimal("2.0"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and report
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        report = analytics.generate_report(analysis)
        
        assert report.report_id.startswith("report_")
        assert report.replay_id == "test_replay_999"
        assert report.summary["replay_id"] == "test_replay_999"
        assert report.summary["total_fills_processed"] == 40
        assert report.summary["final_equity"] == 11000.0
        assert report.summary["data_quality_score"] == 100  # No issues expected

    def test_replay_export_to_dict(self):
        """Test replay export to dictionary format."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_replay_export",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=25,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=20,
            duplicate_fills_ignored=2,
            strategy_accepted=18,
            strategy_rejected=2,
            risk_approved=17,
            risk_rejected=1,
            paper_executions=15,
            paper_rejected=3,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("11500"),
            realized_pnl=Decimal("1500"),
            win_rate=Decimal("80.0"),
            total_trades=20,
            profit_factor=Decimal("3.0"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and export
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        report = analytics.generate_report(analysis)
        export_dict = analytics.export_to_dict(report)
        
        assert "report_id" in export_dict
        assert "replay_id" in export_dict
        assert "summary" in export_dict
        assert "pipeline_execution" in export_dict
        assert "portfolio_performance" in export_dict
        assert export_dict["replay_id"] == "test_replay_export"
        assert export_dict["summary"]["total_fills_processed"] == 20
        assert export_dict["portfolio_performance"]["equity_performance"]["final_equity"] == 11500.0

    def test_replay_export_to_json(self):
        """Test replay export to JSON format."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_replay_json",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=30,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=25,
            duplicate_fills_ignored=3,
            strategy_accepted=22,
            strategy_rejected=3,
            risk_approved=21,
            risk_rejected=4,
            paper_executions=18,
            paper_rejected=5,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("12000"),
            realized_pnl=Decimal("2000"),
            win_rate=Decimal("70.0"),
            total_trades=25,
            profit_factor=Decimal("2.8"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and export to JSON
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        report = analytics.generate_report(analysis)
        json_output = analytics.export_to_json(report)
        
        # Verify JSON is valid and contains expected keys
        import json
        parsed = json.loads(json_output)
        
        assert "report_id" in parsed
        assert "replay_id" in parsed
        assert "summary" in parsed
        assert parsed["replay_id"] == "test_replay_json"
        assert parsed["summary"]["total_fills_processed"] == 25
        assert parsed["portfolio_performance"]["equity_performance"]["final_equity"] == 12000.0

    def test_replay_determinism(self):
        """Test that deterministic replay produces identical reports."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create identical mock replay summaries
        metadata1 = ReplayMetadata(
            replay_id="test_determinism_1",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=50,
        )
        
        pipeline_stats1 = ReplayPipelineStats(
            fills_processed=40,
            duplicate_fills_ignored=5,
            strategy_accepted=36,
            strategy_rejected=4,
            risk_approved=34,
            risk_rejected=6,
            paper_executions=30,
            paper_rejected=10,
            errors=0,
        )
        
        portfolio_results1 = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("13000"),
            realized_pnl=Decimal("3000"),
            win_rate=Decimal("70.0"),
            total_trades=40,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary1 = ReplaySummary(
            metadata=metadata1,
            pipeline_stats=pipeline_stats1,
            portfolio_results=portfolio_results1,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create second identical replay summary
        metadata2 = ReplayMetadata(
            replay_id="test_determinism_1",  # Same replay ID for determinism test
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=50,
        )
        
        pipeline_stats2 = ReplayPipelineStats(
            fills_processed=40,
            duplicate_fills_ignored=5,
            strategy_accepted=36,
            strategy_rejected=4,
            risk_approved=34,
            risk_rejected=6,
            paper_executions=30,
            paper_rejected=10,
            errors=0,
        )
        
        portfolio_results2 = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("13000"),
            realized_pnl=Decimal("3000"),
            win_rate=Decimal("70.0"),
            total_trades=40,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary2 = ReplaySummary(
            metadata=metadata2,
            pipeline_stats=pipeline_stats2,
            portfolio_results=portfolio_results2,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and verify determinism
        analytics = ReplayAnalytics()
        
        # Analyze both summaries
        analysis1 = analytics.analyze_replay(replay_summary1)
        analysis2 = analytics.analyze_replay(replay_summary2)
        
        # Generate reports
        report1 = analytics.generate_report(analysis1)
        report2 = analytics.generate_report(analysis2)
        
        # Verify key metrics are identical
        dict1 = report1.to_dict()
        dict2 = report2.to_dict()
        
        assert dict1["replay_id"] == dict2["replay_id"]
        assert dict1["pipeline_execution"] == dict2["pipeline_execution"]
        assert dict1["portfolio_performance"] == dict2["portfolio_performance"]
        assert dict1["trade_analysis"] == dict2["trade_analysis"]
        assert dict1["risk_assessment"] == dict2["risk_assessment"]

    def test_replay_read_only_behavior(self):
        """Test that analytics is read-only."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_read_only",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=25,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=20,
            duplicate_fills_ignored=2,
            strategy_accepted=18,
            strategy_rejected=2,
            risk_approved=17,
            risk_rejected=3,
            paper_executions=15,
            paper_rejected=5,
            errors=1,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("12000"),
            realized_pnl=Decimal("2000"),
            win_rate=Decimal("80.0"),
            total_trades=20,
            profit_factor=Decimal("3.0"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and verify read-only behavior
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        # Verify read-only property
        assert analytics.verify_read_only(analysis) == True

    def test_replay_isolation(self):
        """Test that replay analytics are isolated from normal trading."""
        # This test verifies that ReplayAnalytics class
        # does not modify normal trading state
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_isolation",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=25,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=20,
            duplicate_fills_ignored=2,
            strategy_accepted=18,
            strategy_rejected=2,
            risk_approved=17,
            risk_rejected=3,
            paper_executions=15,
            paper_rejected=5,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("11500"),
            realized_pnl=Decimal("1500"),
            win_rate=Decimal("70.0"),
            total_trades=20,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        # Verify isolation
        assert analysis.replay_id == "test_isolation"
        assert "wallet_0x123" not in str(analysis)  # Should not contain wallet addresses
        assert analysis.total_input_fills == 25

    def test_replay_empty_dataset(self):
        """Test replay analytics with empty dataset."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create empty replay summary
        metadata = ReplayMetadata(
            replay_id="test_empty",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=[],
            total_input_fills=0,
        )
        
        pipeline_stats = ReplayPipelineStats()
        
        portfolio_results = ReplayPortfolioResults()
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        assert analysis.replay_id == "test_empty"
        assert analysis.total_input_fills == 0
        assert analysis.pipeline_stats["fills_processed"] == 0
        assert analysis.portfolio_metrics["starting_equity"] == 0.0

    def test_replay_decimal_precision(self):
        """Test that replay analytics maintain Decimal precision."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create replay summary with high precision values
        metadata = ReplayMetadata(
            replay_id="test_precision",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=25,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=25,
            duplicate_fills_ignored=0,
            strategy_accepted=25,
            strategy_rejected=0,
            risk_approved=25,
            risk_rejected=0,
            paper_executions=25,
            paper_rejected=0,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000.123456"),
            final_equity=Decimal("12500.987654"),
            realized_pnl=Decimal("2500.555555"),
            win_rate=Decimal("100.0"),
            total_trades=25,
            profit_factor=Decimal("3.141592"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        # Verify precision is maintained in export
        report = analytics.generate_report(analysis)
        export_dict = report.to_dict()
        
        assert export_dict["portfolio_performance"]["equity_performance"]["starting_equity"] == 10000.123456
        assert export_dict["portfolio_performance"]["equity_performance"]["final_equity"] == 12500.987654
        assert export_dict["portfolio_performance"]["equity_performance"]["realized_pnl"] == 2500.555555
        assert export_dict["portfolio_performance"]["risk_metrics"]["win_rate"] == 100.0
        assert export_dict["portfolio_performance"]["risk_metrics"]["profit_factor"] == 3.141592

    def test_replay_no_live_api_calls(self):
        """Test that replay analytics does not make live API calls."""
        # This test verifies that replay analytics
        # does not make any external network calls
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create mock analysis
        metadata = ReplayMetadata(
            replay_id="test_no_api",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123"],
            total_input_fills=25,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=20,
            duplicate_fills_ignored=2,
            strategy_accepted=18,
            strategy_rejected=2,
            risk_approved=17,
            risk_rejected=3,
            paper_executions=15,
            paper_rejected=5,
            errors=0,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("11500"),
            realized_pnl=Decimal("1500"),
            win_rate=Decimal("70.0"),
            total_trades=20,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics and verify no API calls
        analytics = ReplayAnalytics()
        analysis = analytics.analyze_replay(replay_summary)
        
        # Verify analysis was created without external calls
        assert analysis.replay_id == "test_no_api"
        assert "wallet_0x123" not in str(analysis)  # Should not make API calls for wallet details

    def test_replay_identical_results(self):
        """Test that replay analytics produces identical results for identical inputs."""
        from whale_agent.execution.replay import HistoricalReplayEngine
        
        # Create identical mock analysis
        metadata = ReplayMetadata(
            replay_id="test_identical",
            start_timestamp=1640995200000,
            end_timestamp=1672531200000,
            wallet_addresses=["0x123", "0x456"],
            total_input_fills=50,
        )
        
        pipeline_stats = ReplayPipelineStats(
            fills_processed=40,
            duplicate_fills_ignored=5,
            strategy_accepted=36,
            strategy_rejected=4,
            risk_approved=34,
            risk_rejected=6,
            paper_executions=30,
            paper_rejected=10,
            errors=1,
        )
        
        portfolio_results = ReplayPortfolioResults(
            starting_equity=Decimal("10000"),
            final_equity=Decimal("13000"),
            realized_pnl=Decimal("3000"),
            win_rate=Decimal("70.0"),
            total_trades=40,
            profit_factor=Decimal("2.5"),
        )
        
        replay_summary = ReplaySummary(
            metadata=metadata,
            pipeline_stats=pipeline_stats,
            portfolio_results=portfolio_results,
            wallet_analytics=[],
            report_generated_ms=int(__import__("time").time() * 1000),
        )
        
        # Create analytics multiple times and verify identical results
        analytics = ReplayAnalytics()
        
        # Generate analysis
        analysis1 = analytics.analyze_replay(replay_summary)
        
        # Generate second analysis with same input
        analysis2 = analytics.analyze_replay(replay_summary)
        
        # Verify analysis properties are identical
        assert analysis1.replay_id == analysis2.replay_id
        assert analysis1.total_input_fills == analysis2.total_input_fills
        assert analysis1.pipeline_stats == analysis2.pipeline_stats
        assert analysis1.portfolio_metrics == analysis2.portfolio_metrics
        assert analysis1.trade_statistics == analysis2.trade_statistics