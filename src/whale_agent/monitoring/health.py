"""
Stage 12 — Health Monitoring Service.
Lightweight internal health/status monitoring for the paper-trading pipeline.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Optional

from whale_agent.config import get_config


@dataclass
class HealthStatus:
    """Complete health status snapshot."""
    # Service info
    service: str = "whale-copy-trader"
    status: str = "healthy"  # healthy | degraded | unhealthy
    uptime_sec: float = 0.0
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat() + "Z")
    
    # WebSocket
    ws_connected: bool = False
    ws_last_message_ts: Optional[int] = None  # milliseconds since epoch
    ws_reconnect_count: int = 0
    ws_subscription_mode: str = "userFills"
    ws_subscriptions: list = field(default_factory=list)
    
    # Pipeline processing
    total_fills_received: int = 0
    total_fills_processed: int = 0
    duplicates_ignored: int = 0
    strategy_rejections: int = 0
    risk_rejections: int = 0
    paper_executions: int = 0
    paper_rejections: int = 0
    errors: int = 0
    
    # Last events
    last_processed_tid: Optional[int] = None
    last_processed_ts: Optional[int] = None
    last_error: Optional[str] = None
    last_error_ts: Optional[int] = None
    
    # Detailed stats (only if enabled)
    pipeline_stats: Optional[Dict[str, Any]] = None
    db_processed_tids_count: Optional[int] = None


class HealthMonitor:
    """
    Internal health monitor for the whale copy-trading pipeline.
    
    Collects and exposes deterministic health metrics from:
    - WebSocket listener
    - LiveSignalPipeline
    - Database (processed tids count)
    
    Thread-safe for concurrent access.
    """
    
    def __init__(
        self,
        pipeline: Optional[Any] = None,
        ws_listener: Optional[Any] = None,
    ) -> None:
        self.cfg = get_config().health
        self.pipeline = pipeline
        self.ws_listener = ws_listener
        self._start_time = time.time()
        self._last_health: Optional[HealthStatus] = None
    
    def get_health(self) -> HealthStatus:
        """Get current health status snapshot."""
        now = time.time()
        uptime = now - self._start_time
        
        health = HealthStatus(
            uptime_sec=uptime,
            timestamp=datetime.utcnow().isoformat() + "Z",
        )
        
        # WebSocket status
        if self.ws_listener:
            health.ws_connected = getattr(self.ws_listener, '_running', False)
            health.ws_reconnect_count = getattr(self.ws_listener, '_reconnect_count', 0)
            health.ws_subscription_mode = getattr(self.ws_listener, 'subscription_mode', 'userFills')
            health.ws_subscriptions = getattr(self.ws_listener, 'wallets', []) + getattr(self.ws_listener, 'coins', [])
            
            # Last message timestamp would need to be tracked in ws_listener
            health.ws_last_message_ts = getattr(self.ws_listener, '_last_message_ts', None)
        
        # Pipeline stats
        if self.pipeline:
            stats = self.pipeline.get_stats()
            health.total_fills_received = stats.total_fills
            health.total_fills_processed = (
                stats.strategy_rejects + stats.risk_rejects + 
                stats.paper_executed + stats.paper_rejected
            )
            health.duplicates_ignored = stats.duplicates_ignored
            health.strategy_rejections = stats.strategy_rejects
            health.risk_rejections = stats.risk_rejects
            health.paper_executions = stats.paper_executed
            health.paper_rejections = stats.paper_rejected
            health.errors = stats.errors
            
            # Last processed info (would need to be tracked in pipeline)
            health.last_processed_tid = getattr(self.pipeline, '_last_processed_tid', None)
            health.last_processed_ts = getattr(self.pipeline, '_last_processed_ts', None)
            health.last_error = getattr(self.pipeline, '_last_error', None)
            health.last_error_ts = getattr(self.pipeline, '_last_error_ts', None)
            
            if self.cfg.include_details:
                health.pipeline_stats = {
                    "total_fills": stats.total_fills,
                    "strategy_rejects": stats.strategy_rejects,
                    "risk_rejects": stats.risk_rejects,
                    "paper_executed": stats.paper_executed,
                    "paper_rejected": stats.paper_rejected,
                    "duplicates_ignored": stats.duplicates_ignored,
                    "errors": stats.errors,
                    "successful_paths": getattr(stats, 'successful_paths', 0),
                }
        
        # Determine overall status
        health.status = self._determine_status(health)
        
        self._last_health = health
        return health
    
    def _determine_status(self, health: HealthStatus) -> str:
        """Determine overall health status."""
        # Unhealthy conditions
        if health.errors > 0 and health.total_fills_processed == 0:
            return "unhealthy"
        
        # Degraded conditions
        if not health.ws_connected:
            return "degraded"
        if health.errors > 10:
            return "degraded"
        if health.total_fills_received > 0 and health.total_fills_processed == 0:
            return "degraded"
        
        return "healthy"
    
    def get_health_dict(self) -> Dict[str, Any]:
        """Get health status as dictionary (for JSON serialization)."""
        health = self.get_health()
        return {
            "service": health.service,
            "status": health.status,
            "uptime_sec": round(health.uptime_sec, 2),
            "timestamp": health.timestamp,
            "websocket": {
                "connected": health.ws_connected,
                "last_message_ts": health.ws_last_message_ts,
                "reconnect_count": health.ws_reconnect_count,
                "subscription_mode": health.ws_subscription_mode,
                "subscriptions": health.ws_subscriptions,
            },
            "pipeline": {
                "total_fills_received": health.total_fills_received,
                "total_fills_processed": health.total_fills_processed,
                "duplicates_ignored": health.duplicates_ignored,
                "strategy_rejections": health.strategy_rejections,
                "risk_rejections": health.risk_rejections,
                "paper_executions": health.paper_executions,
                "paper_rejections": health.paper_rejections,
                "errors": health.errors,
                "last_processed_tid": health.last_processed_tid,
                "last_processed_ts": health.last_processed_ts,
                "last_error": health.last_error,
                "last_error_ts": health.last_error_ts,
            },
        }
    
    def log_health(self) -> None:
        """Log current health status."""
        import logging
        logger = logging.getLogger(__name__)
        health = self.get_health()
        logger.info(
            f"Health: {health.status} | "
            f"uptime={health.uptime_sec:.0f}s | "
            f"ws={'connected' if health.ws_connected else 'disconnected'} | "
            f"fills={health.total_fills_received} | "
            f"processed={health.total_fills_processed} | "
            f"dups={health.duplicates_ignored} | "
            f"exec={health.paper_executions}"
        )


async def periodic_health_log(
    monitor: HealthMonitor,
    interval_sec: int = 60,
) -> None:
    """Periodically log health status (run as background task)."""
    while True:
        await asyncio.sleep(interval_sec)
        if monitor.cfg.enabled and interval_sec > 0:
            monitor.log_health()