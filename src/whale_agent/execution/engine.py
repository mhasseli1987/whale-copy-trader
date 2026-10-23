"""
Paper Execution Engine for Stage 8.
Deterministic simulation of order execution and portfolio management.
"""
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, List, Dict, Any
import uuid

from whale_agent.risk.models import RiskDecision, RiskDecisionType
from whale_agent.execution.models import (
    PaperOrder,
    PaperPosition,
    PaperPortfolio,
    PaperOrderStatus,
    PaperOrderSide,
    PaperExecutionConfig,
    ExecutionModel,
)
from whale_agent.config import get_config


class PaperExecutionEngine:
    """
    Deterministic paper trading execution engine.

    Features:
    - Consumes APPROVED RiskDecisions only
    - Simulates order execution with configurable slippage model
    - Maintains virtual positions with correct accounting
    - Tracks realized/unrealized PnL
    - Duplicate tid protection
    - Idempotent execution
    - Mark price updates for unrealized PnL
    - No live exchange calls
    - No private keys
    - No LLM involvement

    All calculations use Decimal for precision safety.
    """

    def __init__(self) -> None:
        """Initialize the paper execution engine with config and initial portfolio state."""
        self.config = PaperExecutionConfig.from_config()
        self.portfolio = self._create_initial_portfolio()
        self._tid_seen: Dict[int, str] = {}
        self._session_id = uuid.uuid4().hex[:16]

    def _create_initial_portfolio(self) -> PaperPortfolio:
        """Create initial portfolio with starting equity."""
        return PaperPortfolio(
            equity_usd=self.config.starting_equity_usd,
            starting_equity_usd=self.config.starting_equity_usd,
            cash_usd=self.config.starting_equity_usd,
        )

    async def load_persistent_state(self) -> None:
        """Load persistent portfolio state from database if configured."""
        if not self.config.persist_state:
            return
        
        try:
            from whale_agent.database import get_session, PortfolioStateRepository
            async with get_session() as session:
                repo = PortfolioStateRepository(session)
                
                # Get latest portfolio state for this wallet
                # Note: wallet_id should be passed from the risk decision context
                # For now, using wallet_id = 1 as a placeholder
                wallet_id = 1  # TODO: Make this configurable from risk_decision
                
                latest_state = await repo.get_latest_by_wallet(wallet_id)
                if latest_state:
                    self._load_state_from_dict(latest_state.to_dict())
        except Exception as e:
            # If persistence fails, continue with initial state (non-blocking)
            print(f"Warning: Failed to load persistent state: {e}")
            pass

    def _load_state_from_dict(self, state: dict) -> None:
        """Load portfolio state from dictionary."""
        from decimal import Decimal, InvalidOperation

        def _dec(value: Any, default: str = "0") -> Decimal:
            """JSON round-trips Decimals as floats; normalize back to Decimal."""
            if isinstance(value, Decimal):
                return value
            try:
                return Decimal(str(value if value is not None else default))
            except (InvalidOperation, ValueError, TypeError):
                return Decimal(default)

        # Reconstruct the portfolio from saved state
        # Restore portfolio state
        self.portfolio.starting_equity_usd = _dec(
            state.get("starting_equity_usd"), str(self.config.starting_equity_usd)
        )
        self.portfolio.cash_usd = _dec(
            state.get("cash_usd"), str(self.config.starting_equity_usd)
        )
        self.portfolio.realized_pnl = _dec(state.get("realized_pnl"))
        self.portfolio.unrealized_pnl = _dec(state.get("unrealized_pnl"))
        self.portfolio.total_exposure_usd = _dec(state.get("total_exposure_usd"))
        self.portfolio.trade_count = int(state.get("trade_count") or 0)
        self.portfolio.winning_trades = int(state.get("winning_trades") or 0)
        self.portfolio.losing_trades = int(state.get("losing_trades") or 0)
        self.portfolio.last_update_ms = int(state.get("last_update_ms") or 0)
        
        # Restore open positions from saved data
        open_positions_data = state.get("open_positions_data", {})
        self.portfolio.open_positions.clear()
        for coin, pos_data in open_positions_data.items():
            from whale_agent.execution.models import PaperPosition
            mark = pos_data.get("mark_price")
            position = PaperPosition(
                position_id=pos_data.get("position_id", f"pos_{coin}"),
                coin=pos_data.get("coin", coin),
                wallet_address=pos_data.get("wallet_address", "0x123"),
                source_tids=pos_data.get("source_tids", []),
                quantity=_dec(pos_data.get("quantity")),
                avg_entry_price=_dec(pos_data.get("avg_entry_price")),
                total_notional=_dec(pos_data.get("total_notional")),
                realized_pnl=_dec(pos_data.get("realized_pnl")),
                unrealized_pnl=_dec(pos_data.get("unrealized_pnl")),
                mark_price=None if mark is None else _dec(mark),
                mark_price_ts=pos_data.get("mark_price_ts"),
                opened_at=pos_data.get("opened_at", 0),
                updated_at=pos_data.get("updated_at", 0),
                is_open=pos_data.get("is_open", True),
            )
            self.portfolio.open_positions[coin] = position
        
        # Restore closed positions
        closed_positions_data = state.get("closed_positions_data", [])
        self.portfolio.closed_positions.clear()
        for pos_data in closed_positions_data:
            from whale_agent.execution.models import PaperPosition
            mark = pos_data.get("mark_price")
            position = PaperPosition(
                position_id=pos_data.get("position_id", ""),
                coin=pos_data.get("coin", ""),
                wallet_address=pos_data.get("wallet_address", ""),
                source_tids=pos_data.get("source_tids", []),
                quantity=_dec(pos_data.get("quantity")),
                avg_entry_price=_dec(pos_data.get("avg_entry_price")),
                total_notional=_dec(pos_data.get("total_notional")),
                realized_pnl=_dec(pos_data.get("realized_pnl")),
                unrealized_pnl=_dec(pos_data.get("unrealized_pnl")),
                mark_price=None if mark is None else _dec(mark),
                mark_price_ts=pos_data.get("mark_price_ts"),
                opened_at=pos_data.get("opened_at", 0),
                updated_at=pos_data.get("updated_at", 0),
                is_open=pos_data.get("is_open", False),
            )
            self.portfolio.closed_positions.append(position)
        
        # Restore orders
        orders_data = state.get("orders_data", {})
        self.portfolio.orders.clear()
        # Note: Orders restoration is simplified - in reality would need to reconstruct PaperOrder objects

        # Restore seen tids (idempotency): rebuild tid -> order_id mapping from
        # the saved orders so a restart never re-copies an old signal.
        seen_tids_data = state.get("seen_tids_data", set())
        self._tid_seen.clear()
        if isinstance(orders_data, dict):
            for order_id, o in orders_data.items():
                if isinstance(o, dict) and o.get("source_tid") is not None:
                    self._tid_seen[int(o["source_tid"])] = o.get("order_id", order_id)
        if isinstance(seen_tids_data, (set, list)):
            for tid in seen_tids_data:
                try:
                    self._tid_seen.setdefault(int(tid), f"restored_{int(tid)}")
                except (TypeError, ValueError):
                    continue
        
        print(f"Loaded persistent state: {state.get('starting_equity_usd')} equity with {len(self.portfolio.open_positions)} open positions")

    async def save_persistent_state(self, wallet_id: int = 1) -> None:
        """Save current portfolio state to database if configured."""
        if not self.config.persist_state:
            return
        
        try:
            from whale_agent.database import get_session, PortfolioStateRepository
            async with get_session() as session:
                repo = PortfolioStateRepository(session)
                new_state = self._create_portfolio_state(wallet_id)
                existing = await repo.get_by_session(wallet_id, self._session_id)
                if existing is None:
                    await repo.save(new_state)
                    return
                # ONE row per (wallet, session): update it in place. Inserting
                # again would create duplicates and later reads would fail.
                for attr in (
                    "starting_equity_usd", "cash_usd", "realized_pnl",
                    "unrealized_pnl", "total_exposure_usd", "trade_count",
                    "winning_trades", "losing_trades", "last_update_ms",
                    "open_positions_data", "closed_positions_data",
                    "orders_data", "seen_tids_data", "updated_at",
                ):
                    if hasattr(new_state, attr):
                        setattr(existing, attr, getattr(new_state, attr))
                await session.flush()
        except Exception as e:
            # If persistence fails, continue without saving
            print(f"Warning: Failed to save persistent state: {e}")
            pass

    def _create_portfolio_state(self, wallet_id: int) -> PortfolioState:
        """Create PortfolioState object from current engine state."""
        import json
        from decimal import Decimal
        
        def default_serializer(obj):
            if isinstance(obj, Decimal):
                return float(obj)
            elif isinstance(obj, set):
                return list(obj)
            raise TypeError(f"Type {type(obj)} not serializable")
        
        # Serialize portfolio components
        open_positions_data = {}
        for coin, position in self.portfolio.open_positions.items():
            open_positions_data[coin] = {
                "position_id": position.position_id,
                "coin": position.coin,
                "wallet_address": position.wallet_address,
                "source_tids": position.source_tids,
                "quantity": position.quantity,
                "avg_entry_price": position.avg_entry_price,
                "total_notional": position.total_notional,
                "realized_pnl": position.realized_pnl,
                "unrealized_pnl": position.unrealized_pnl,
                "mark_price": position.mark_price,
                "mark_price_ts": position.mark_price_ts,
                "opened_at": position.opened_at,
                "updated_at": position.updated_at,
                "is_open": position.is_open,
            }
        
        closed_positions_data = []
        for position in self.portfolio.closed_positions:
            closed_positions_data.append({
                "position_id": position.position_id,
                "coin": position.coin,
                "wallet_address": position.wallet_address,
                "source_tids": position.source_tids,
                "quantity": position.quantity,
                "avg_entry_price": position.avg_entry_price,
                "total_notional": position.total_notional,
                "realized_pnl": position.realized_pnl,
                "unrealized_pnl": position.unrealized_pnl,
                "mark_price": position.mark_price,
                "mark_price_ts": position.mark_price_ts,
                "opened_at": position.opened_at,
                "updated_at": position.updated_at,
                "is_open": position.is_open,
            })
        
        orders_data = {}
        for order_id, order in self.portfolio.orders.items():
            orders_data[order_id] = {
                "order_id": order.order_id,
                "source_tid": order.source_tid,
                "wallet_address": order.wallet_address,
                "coin": order.coin,
                "side": order.side.value,
                "direction": order.direction,
                "approved_notional": order.approved_notional,
                "reference_price": order.reference_price,
                "execution_price": order.execution_price,
                "quantity": order.quantity,
                "slippage_bps": order.slippage_bps,
                "fee_bps": order.fee_bps,
                "fee_usd": order.fee_usd,
                "status": order.status.value,
                "created_at": order.created_at,
                "filled_at": order.filled_at,
                "risk_decision_id": order.risk_decision_id,
                "notes": order.notes,
            }
        
        seen_tids_data = set(self._tid_seen.keys())

        # Imported here (same pattern as save/load) to keep DB imports lazy.
        from whale_agent.database.models import PortfolioState

        return PortfolioState.from_dict(
            wallet_id=wallet_id,
            session_id=self._session_id,
            data={
                "starting_equity_usd": self.portfolio.starting_equity_usd,
                "cash_usd": self.portfolio.cash_usd,
                "realized_pnl": self.portfolio.realized_pnl,
                "unrealized_pnl": self.portfolio.unrealized_pnl,
                "total_exposure_usd": self.portfolio.total_exposure_usd,
                "trade_count": self.portfolio.trade_count,
                "winning_trades": self.portfolio.winning_trades,
                "losing_trades": self.portfolio.losing_trades,
                "last_update_ms": self.portfolio.last_update_ms,
                "open_positions_data": open_positions_data,
                "closed_positions_data": closed_positions_data,
                "orders_data": orders_data,
                "seen_tids_data": seen_tids_data,
            }
        )

    def execute(self, risk_decision: RiskDecision) -> Optional[PaperOrder]:
        """
        Execute a risk decision in paper trading.

        Args:
            risk_decision: APPROVED or REJECTED RiskDecision

        Returns:
            PaperOrder if executed, None if rejected or invalid
        """
        if not self.config.enabled:
            return None

        if risk_decision.decision != RiskDecisionType.APPROVED:
            # REJECTED decisions do not create orders
            return None

        if risk_decision.approved_notional <= 0:
            return None

        # Check duplicate tid
        if risk_decision.source_tid in self._tid_seen:
            existing_order_id = self._tid_seen[risk_decision.source_tid]
            return self.portfolio.orders.get(existing_order_id)

        # Check max positions
        if len(self.portfolio.open_positions) >= self.config.max_paper_positions:
            return self._create_rejected_order(risk_decision, "Max paper positions reached")

        # Check available equity
        if self.portfolio.available_equity < risk_decision.approved_notional:
            return self._create_rejected_order(risk_decision, "Insufficient available equity")

        # Determine order side
        side = PaperOrderSide.BUY if risk_decision.direction == "LONG" else PaperOrderSide.SELL

        # Calculate execution price
        execution_price = self._calculate_execution_price(
            risk_decision, side
        )

        # Calculate quantity
        quantity = self._calculate_quantity(
            risk_decision.approved_notional, execution_price
        )

        if quantity <= 0:
            return self._create_rejected_order(risk_decision, "Invalid quantity")

        # Calculate fees
        fee_usd = self._calculate_fee(risk_decision.approved_notional)

        # Create order
        order = PaperOrder(
            order_id=self._generate_order_id(),
            source_tid=risk_decision.source_tid,
            wallet_address=risk_decision.wallet_address,
            coin=risk_decision.coin,
            side=side,
            direction=risk_decision.direction,
            approved_notional=risk_decision.approved_notional,
            reference_price=risk_decision.source_price,
            execution_price=execution_price,
            quantity=quantity,
            slippage_bps=self.config.slippage_bps,
            fee_bps=self.config.fee_bps,
            fee_usd=fee_usd,
            status=PaperOrderStatus.FILLED,
            created_at=risk_decision.timestamp,
            filled_at=risk_decision.timestamp,
            notes=f"Executed via {self.config.execution_model.value} model",
        )

        # Update position
        self._update_position(order, risk_decision)

        # Update portfolio
        self._update_portfolio(order)

        # Track tid for idempotency
        self._tid_seen[risk_decision.source_tid] = order.order_id

        # Store order
        self.portfolio.orders[order.order_id] = order

        return order

    def _calculate_execution_price(
        self,
        risk_decision: RiskDecision,
        side: PaperOrderSide,
    ) -> Decimal:
        """
        Calculate execution price based on execution model.

        buy execution: execution_price = source_price * (1 + slippage)
        sell execution: execution_price = source_price * (1 - slippage)

        Slippage is in basis points (bps).
        """
        source_price = risk_decision.source_price
        slippage_factor = self.config.slippage_bps / Decimal("10000")

        if self.config.execution_model == ExecutionModel.SOURCE_PRICE:
            return source_price.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

        # SOURCE_PRICE_WITH_SLIPPAGE
        if side == PaperOrderSide.BUY:
            # Buying at worse price (higher)
            execution_price = source_price * (Decimal("1") + slippage_factor)
        else:
            # Selling at worse price (lower)
            execution_price = source_price * (Decimal("1") - slippage_factor)

        return execution_price.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def _calculate_quantity(self, notional: Decimal, price: Decimal) -> Decimal:
        """Calculate quantity from notional and price."""
        if price <= 0:
            return Decimal("0")
        quantity = notional / price
        return quantity.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    def _calculate_fee(self, notional: Decimal) -> Decimal:
        """Calculate fee in USD."""
        fee_factor = self.config.fee_bps / Decimal("10000")
        fee = notional * fee_factor
        return fee.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def _generate_order_id(self) -> str:
        """Generate unique order ID."""
        return f"paper_{uuid.uuid4().hex[:16]}"

    def _create_rejected_order(self, risk_decision: RiskDecision, reason: str) -> PaperOrder:
        """Create a rejected order record."""
        order = PaperOrder(
            order_id=self._generate_order_id(),
            source_tid=risk_decision.source_tid,
            wallet_address=risk_decision.wallet_address,
            coin=risk_decision.coin,
            side=PaperOrderSide.BUY if risk_decision.direction == "LONG" else PaperOrderSide.SELL,
            direction=risk_decision.direction,
            approved_notional=risk_decision.approved_notional,
            reference_price=risk_decision.source_price,
            execution_price=Decimal("0"),
            quantity=Decimal("0"),
            slippage_bps=self.config.slippage_bps,
            fee_bps=self.config.fee_bps,
            fee_usd=Decimal("0"),
            status=PaperOrderStatus.REJECTED,
            created_at=risk_decision.timestamp,
            notes=reason,
        )
        self.portfolio.orders[order.order_id] = order
        return order

    def _update_position(self, order: PaperOrder, risk_decision: RiskDecision) -> None:
        """Update or create virtual position from filled order."""
        coin = order.coin
        position = self.portfolio.open_positions.get(coin)

        if position is None:
            # New position
            position = PaperPosition(
                position_id=f"pos_{uuid.uuid4().hex[:12]}",
                coin=coin,
                wallet_address=order.wallet_address,
                source_tids=[order.source_tid],
                quantity=order.quantity if order.side == PaperOrderSide.BUY else -order.quantity,
                avg_entry_price=order.execution_price,
                total_notional=order.approved_notional,
                opened_at=order.filled_at or order.created_at,
                updated_at=order.filled_at or order.created_at,
                is_open=True,
            )
            self.portfolio.open_positions[coin] = position
        else:
            # Update existing position
            self._apply_to_position(position, order)

        # Update mark price to execution price initially
        position.mark_price = order.execution_price
        position.mark_price_ts = order.filled_at or order.created_at

    def _apply_to_position(self, position: PaperPosition, order: PaperOrder) -> None:
            """Apply order to existing position."""
            is_long_position = position.quantity > 0
            is_short_position = position.quantity < 0
            order_is_buy = order.side == PaperOrderSide.BUY
            order_is_sell = order.side == PaperOrderSide.SELL

            # Track source tid
            if order.source_tid not in position.source_tids:
                position.source_tids.append(order.source_tid)

            if order_is_buy:
                if is_long_position:
                    # Adding to long
                    total_qty = position.quantity + order.quantity
                    total_notional = position.avg_entry_price * position.quantity + order.execution_price * order.quantity
                    position.avg_entry_price = (total_notional / total_qty) if total_qty != 0 else Decimal("0")
                    position.quantity = total_qty
                elif is_short_position:
                    # Reducing short (covering)
                    self._handle_reduce_short(position, order)
                else:
                    # Flat to long
                    position.quantity = order.quantity
                    position.avg_entry_price = order.execution_price
            else:  # SELL
                if is_short_position:
                    # Adding to short
                    total_qty = position.quantity - order.quantity  # negative
                    total_notional = position.avg_entry_price * abs(position.quantity) + order.execution_price * order.quantity
                    position.avg_entry_price = (total_notional / abs(total_qty)) if total_qty != 0 else Decimal("0")
                    position.quantity = total_qty
                elif is_long_position:
                    # Reducing long (covering)
                    self._handle_reduce_long(position, order)
                else:
                    # Flat to short
                    position.quantity = -order.quantity
                    position.avg_entry_price = order.execution_price

            position.total_notional = abs(position.quantity) * position.avg_entry_price
            position.updated_at = order.filled_at or order.created_at

            # Check if position closed
            if position.quantity == 0:
                position.is_open = False
                self._close_position(position)

    def _handle_reduce_long(self, position: PaperPosition, order: PaperOrder) -> None:
        """Handle reducing a long position with a sell order."""
        reduce_qty = min(abs(position.quantity), order.quantity)

        # Calculate realized PnL for the reduced portion
        pnl = (order.execution_price - position.avg_entry_price) * reduce_qty
        position.realized_pnl += pnl

        position.quantity -= reduce_qty
        position.total_notional = abs(position.quantity) * position.avg_entry_price

    def _handle_reduce_short(self, position: PaperPosition, order: PaperOrder) -> None:
        """Handle reducing a short position with a buy order."""
        reduce_qty = min(abs(position.quantity), order.quantity)

        # For short: PnL = (entry_price - exit_price) * qty
        pnl = (position.avg_entry_price - order.execution_price) * reduce_qty
        position.realized_pnl += pnl

        position.quantity += reduce_qty  # position.quantity is negative
        position.total_notional = abs(position.quantity) * position.avg_entry_price

    def _close_position(self, position: PaperPosition) -> None:
        """Move position to closed list and update portfolio stats."""
        self.portfolio.closed_positions.append(position)
        del self.portfolio.open_positions[position.coin]

        self.portfolio.trade_count += 1
        if position.realized_pnl > 0:
            self.portfolio.winning_trades += 1
        elif position.realized_pnl < 0:
            self.portfolio.losing_trades += 1

    def _update_portfolio(self, order: PaperOrder) -> None:
        """Update portfolio cash, equity, exposure after order fill."""
        if order.status != PaperOrderStatus.FILLED:
            return

        # Update cash (deduct fee)
        self.portfolio.cash_usd -= order.fee_usd

        # Recalculate exposure
        self.portfolio.total_exposure_usd = sum(
            pos.notional for pos in self.portfolio.open_positions.values()
        )

        # Equity = cash + unrealized PnL (will be updated on mark price)
        self.portfolio.equity_usd = self.portfolio.cash_usd + self.portfolio.unrealized_pnl

        self.portfolio.last_update_ms = order.filled_at or order.created_at

    def update_mark_price(self, coin: str, mark_price: Decimal, timestamp: int) -> None:
        """
        Update mark price for a coin and recalculate unrealized PnL.

        Args:
            coin: Asset symbol
            mark_price: Current mark price
            timestamp: Timestamp of mark price (ms since epoch)
        """
        position = self.portfolio.open_positions.get(coin)
        if position is None:
            return

        position.mark_price = mark_price
        position.mark_price_ts = timestamp

        # Calculate unrealized PnL
        if position.quantity > 0:
            # Long: (mark - entry) * qty
            position.unrealized_pnl = (mark_price - position.avg_entry_price) * position.quantity
        elif position.quantity < 0:
            # Short: (entry - mark) * qty (qty is negative)
            position.unrealized_pnl = (position.avg_entry_price - mark_price) * abs(position.quantity)
        else:
            position.unrealized_pnl = Decimal("0")

        # Update portfolio unrealized PnL
        self.portfolio.unrealized_pnl = sum(
            pos.unrealized_pnl for pos in self.portfolio.open_positions.values()
        )

        # Update equity
        self.portfolio.equity_usd = self.portfolio.cash_usd + self.portfolio.unrealized_pnl
        self.portfolio.last_update_ms = timestamp

    def get_portfolio_summary(self) -> PaperPortfolio:
        """Get current portfolio state."""
        return self.portfolio

    def get_position(self, coin: str) -> Optional[PaperPosition]:
        """Get position for a coin."""
        return self.portfolio.open_positions.get(coin)

    def get_orders(self, coin: Optional[str] = None) -> List[PaperOrder]:
        """Get all orders, optionally filtered by coin."""
        if coin:
            return [o for o in self.portfolio.orders.values() if o.coin == coin]
        return list(self.portfolio.orders.values())

    def reset(self) -> None:
        """Reset portfolio to initial state."""
        self.portfolio = self._create_initial_portfolio()
        self._tid_seen.clear()

    def is_tid_processed(self, tid: int) -> bool:
        """Check if a source tid has already been processed."""
        return tid in self._tid_seen