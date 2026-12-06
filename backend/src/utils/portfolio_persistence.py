from datetime import datetime, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..database.orm_models import (
    CompletedTradeORM,
    EquityCurveORM,
    PortfolioSnapshotORM,
    PositionLotORM,
    StrategyPortfolioORM,
)

logger = logging.getLogger(__name__)


class PortfolioPersistence:
    """
    Handles PostgreSQL persistence and event stream publishing for portfolio updates.
    """

    def __init__(
        self,
        db: Optional[Session],
        stream_publisher,
        strategy_id: str,
        user_id: str,
        mode: str = "paper",
    ):
        self.db = db
        self.stream_publisher = stream_publisher
        self.strategy_id = str(strategy_id)
        self.user_id = str(user_id)
        self.mode = mode

    def _serialize_for_json(self, data: Dict[str, Any]) -> Dict[str, Any]:
        result = {}
        for key, value in data.items():
            if isinstance(value, Decimal):
                result[key] = float(value)
            elif isinstance(value, uuid.UUID):
                result[key] = str(value)
            elif isinstance(value, datetime):
                result[key] = value.isoformat()
            elif isinstance(value, dict):
                result[key] = self._serialize_for_json(value)
            elif isinstance(value, list):
                result[key] = [
                    self._serialize_for_json(v)
                    if isinstance(v, dict)
                    else float(v)
                    if isinstance(v, Decimal)
                    else str(v)
                    if isinstance(v, uuid.UUID)
                    else v.isoformat()
                    if isinstance(v, datetime)
                    else v
                    for v in value
                ]
            else:
                result[key] = value
        return result

    def save_buy(self, lot: Any) -> Optional[str]:
        """Save a new position lot to PostgreSQL and publish event."""
        try:
            lot_data = (
                lot.model_dump() if hasattr(lot, "model_dump") else lot.__dict__.copy()
            )
            lot_uuid = uuid.UUID(str(lot_data.get("lot_id") or uuid.uuid4()))

            if self.db is not None:
                orm_lot = PositionLotORM(
                    lot_id=lot_uuid,
                    strategy_id=uuid.UUID(self.strategy_id),
                    user_id=uuid.UUID(self.user_id),
                    mode=self.mode,
                    symbol=lot_data["symbol"],
                    quantity=Decimal(str(lot_data["quantity"])),
                    entry_price=Decimal(str(lot_data["entry_price"])),
                    cost_basis=Decimal(str(lot_data.get("cost_basis", 0))),
                    stop_loss_price=Decimal(str(lot_data["stop_loss_price"]))
                    if lot_data.get("stop_loss_price") is not None
                    else None,
                    take_profit_price=Decimal(str(lot_data["take_profit_price"]))
                    if lot_data.get("take_profit_price") is not None
                    else None,
                    alpaca_order_id=lot_data.get("alpaca_order_id"),
                    entry_reason=lot_data.get("entry_reason"),
                    tags=lot_data.get("tags") or {},
                    status="open",
                    entry_time=lot_data.get("entry_time") or datetime.now(tz=timezone.utc),
                )
                self.db.add(orm_lot)
                self.db.commit()

            if self.stream_publisher:
                self.stream_publisher(
                    "position_opened",
                    {
                        "event_type": "position_opened",
                        "timestamp": datetime.now(tz=timezone.utc).timestamp() * 1000,
                        "strategy_id": self.strategy_id,
                        "user_id": self.user_id,
                        "lot": {
                            "lot_id": str(lot_uuid),
                            "symbol": lot_data.get("symbol"),
                            "quantity": float(lot_data.get("quantity", 0)),
                            "entry_price": float(lot_data.get("entry_price", 0)),
                            "entry_time": lot_data.get("entry_time").isoformat()
                            if isinstance(lot_data.get("entry_time"), datetime)
                            else str(lot_data.get("entry_time")),
                            "cost_basis": float(lot_data.get("cost_basis", 0)),
                            "entry_reason": lot_data.get("entry_reason", ""),
                        },
                    },
                )
            return str(lot_uuid)
        except Exception as e:
            if self.db is not None:
                self.db.rollback()
            logger.error(f"Error saving buy to PostgreSQL: {e}")
            return None

    def save_completed_trade(self, trade: Any) -> Optional[str]:
        """Save a completed trade to PostgreSQL and mark lot closed."""
        try:
            trade_data = (
                trade.model_dump()
                if hasattr(trade, "model_dump")
                else trade.__dict__.copy()
            )
            trade_uuid = uuid.UUID(str(trade_data.get("trade_id") or uuid.uuid4()))
            lot_uuid = (
                uuid.UUID(str(trade_data["lot_id"])) if trade_data.get("lot_id") else None
            )

            if self.db is not None:
                orm_trade = CompletedTradeORM(
                    trade_id=trade_uuid,
                    lot_id=lot_uuid,
                    strategy_id=uuid.UUID(self.strategy_id),
                    user_id=uuid.UUID(self.user_id),
                    mode=self.mode,
                    symbol=trade_data["symbol"],
                    trade_type=str(trade_data.get("trade_type", "LONG")),
                    quantity=Decimal(str(trade_data["quantity"])),
                    entry_price=Decimal(str(trade_data["entry_price"])),
                    exit_price=Decimal(str(trade_data["exit_price"])),
                    realized_pnl=Decimal(str(trade_data.get("realized_pnl", 0))),
                    realized_pnl_pct=float(trade_data.get("realized_pnl_pct") or 0.0),
                    entry_reason=trade_data.get("entry_reason"),
                    exit_reason=trade_data.get("exit_reason"),
                    entry_order_id=trade_data.get("entry_order_id"),
                    exit_order_id=trade_data.get("exit_order_id"),
                    lot_selection_method=str(
                        trade_data.get("lot_selection_method", "FIFO")
                    ),
                    holding_period_days=float(trade_data.get("holding_period_days") or 0.0),
                    commission=Decimal(str(trade_data.get("commission") or 0)),
                    entry_time=trade_data.get("entry_time") or datetime.now(tz=timezone.utc),
                    exit_time=trade_data.get("exit_time") or datetime.now(tz=timezone.utc),
                )
                self.db.add(orm_trade)

                if lot_uuid:
                    self.db.execute(
                        update(PositionLotORM)
                        .where(PositionLotORM.lot_id == lot_uuid)
                        .values(
                            status="closed",
                            closed_at=datetime.now(tz=timezone.utc),
                            exit_price=Decimal(str(trade_data.get("exit_price", 0))),
                            realized_pnl=Decimal(str(trade_data.get("realized_pnl", 0))),
                        )
                    )
                self.db.commit()

            if self.stream_publisher:
                self.stream_publisher(
                    "trade_completed",
                    {
                        "event_type": "trade_completed",
                        "timestamp": datetime.now(tz=timezone.utc).timestamp() * 1000,
                        "strategy_id": self.strategy_id,
                        "user_id": self.user_id,
                        "trade": {
                            "trade_id": str(trade_uuid),
                            "lot_id": str(lot_uuid) if lot_uuid else "",
                            "symbol": trade_data.get("symbol"),
                            "quantity": float(trade_data.get("quantity", 0)),
                            "entry_price": float(trade_data.get("entry_price", 0)),
                            "exit_price": float(trade_data.get("exit_price", 0)),
                            "entry_time": trade_data.get("entry_time").isoformat()
                            if isinstance(trade_data.get("entry_time"), datetime)
                            else str(trade_data.get("entry_time")),
                            "exit_time": trade_data.get("exit_time").isoformat()
                            if isinstance(trade_data.get("exit_time"), datetime)
                            else str(trade_data.get("exit_time")),
                            "realized_pnl": float(trade_data.get("realized_pnl", 0)),
                            "return_pct": float(trade_data.get("realized_pnl_pct", 0)),
                            "exit_reason": trade_data.get("exit_reason", ""),
                        },
                    },
                )
            return str(trade_uuid)
        except Exception as e:
            if self.db is not None:
                self.db.rollback()
            logger.error(f"Error saving completed trade to PostgreSQL: {e}")
            return None

    def save_portfolio_snapshot(
        self, portfolio: Any, latest_prices: Dict[str, float]
    ) -> Optional[str]:
        """Save portfolio snapshot to PostgreSQL and publish portfolio_update."""
        try:
            portfolio_data = (
                portfolio.model_dump()
                if hasattr(portfolio, "model_dump")
                else portfolio.__dict__.copy()
            )
            positions_value = Decimal(0)
            unrealized_pnl = Decimal(0)
            lots_list = []

            for symbol, lots in portfolio_data.get("lots", {}).items():
                price = latest_prices.get(symbol)
                if price is not None:
                    for lot in lots:
                        qty = Decimal(str(lot.get("quantity", 0)))
                        entry_price = Decimal(str(lot.get("entry_price", 0)))
                        current_price = Decimal(str(price))
                        positions_value += qty * current_price
                        unrealized_pnl += (current_price - entry_price) * qty
                        lots_list.append(
                            {
                                "lot_id": str(lot.get("lot_id", "")),
                                "symbol": symbol,
                                "quantity": float(qty),
                                "entry_price": float(entry_price),
                                "entry_time": lot.get("entry_time").isoformat()
                                if isinstance(lot.get("entry_time"), datetime)
                                else str(lot.get("entry_time")),
                                "cost_basis": float(lot.get("cost_basis", 0)),
                                "current_price": float(current_price),
                                "unrealized_pnl": float(
                                    (current_price - entry_price) * qty
                                ),
                            }
                        )

            current_cash = Decimal(str(portfolio_data.get("current_cash", 0)))
            total_value = current_cash + positions_value
            initial_capital = Decimal(str(portfolio_data.get("initial_capital", 0)))
            realized_pnl = Decimal(
                str(portfolio_data.get("performance", {}).get("total_pnl", 0))
            )
            total_return_pct = (
                float((total_value - initial_capital) / initial_capital * 100)
                if initial_capital > 0
                else 0.0
            )

            snap_id = None
            if self.db is not None:
                orm_snap = PortfolioSnapshotORM(
                    strategy_id=uuid.UUID(self.strategy_id),
                    user_id=uuid.UUID(self.user_id),
                    mode=self.mode,
                    cash=current_cash,
                    positions_value=positions_value,
                    total_value=total_value,
                    unrealized_pnl=unrealized_pnl,
                    realized_pnl=realized_pnl,
                    total_return_pct=total_return_pct,
                    portfolio_data=self._serialize_for_json(portfolio_data),
                )
                self.db.add(orm_snap)
                self.db.commit()
                self.db.refresh(orm_snap)
                snap_id = str(orm_snap.id)

            if self.stream_publisher:
                performance = portfolio_data.get("performance", {})
                completed_trades = portfolio_data.get("completed_trades", [])
                completed_trades_list = []
                for trade in completed_trades:
                    if hasattr(trade, "model_dump"):
                        trade = trade.model_dump()
                    completed_trades_list.append(
                        {
                            "trade_id": str(trade.get("trade_id", "")),
                            "symbol": trade.get("symbol"),
                            "quantity": float(trade.get("quantity", 0)),
                            "entry_price": float(trade.get("entry_price", 0)),
                            "exit_price": float(trade.get("exit_price", 0)),
                            "realized_pnl": float(trade.get("realized_pnl", 0)),
                            "status": "closed",
                        }
                    )

                self.stream_publisher(
                    "portfolio_update",
                    {
                        "event_type": "portfolio_update",
                        "timestamp": datetime.now(tz=timezone.utc).timestamp() * 1000,
                        "strategy_id": self.strategy_id,
                        "user_id": self.user_id,
                        "strategy_name": portfolio_data.get("strategy_name", ""),
                        "initial_capital": float(initial_capital),
                        "current_cash": float(current_cash),
                        "positions_value": float(positions_value),
                        "total_value": float(total_value),
                        "lots": lots_list,
                        "completed_trades": completed_trades_list,
                        "pending_orders": [],
                        "performance": {
                            "total_pnl": float(performance.get("total_pnl", 0)),
                            "unrealized_pnl": float(unrealized_pnl),
                            "total_trades": int(performance.get("total_trades", 0)),
                            "winning_trades": int(performance.get("winning_trades", 0)),
                            "losing_trades": int(performance.get("losing_trades", 0)),
                            "win_rate": float(performance.get("win_rate", 0)),
                            "avg_win": float(performance.get("avg_win", 0)),
                            "avg_loss": float(performance.get("avg_loss", 0)),
                            "total_return_pct": total_return_pct,
                        },
                    },
                )
            if self.db is not None:
                self.db.rollback()
            return snap_id
        except Exception as e:
            logger.error(f"Error saving portfolio snapshot to PostgreSQL: {e}")
            return None

    def save_equity_point(
        self, total_value: Decimal, cash: Decimal, positions_value: Decimal
    ) -> Optional[str]:
        """Save an equity curve data point to PostgreSQL and publish event."""
        try:
            eq_id = None
            if self.db is not None:
                orm_eq = EquityCurveORM(
                    strategy_id=uuid.UUID(self.strategy_id),
                    user_id=uuid.UUID(self.user_id),
                    mode=self.mode,
                    total_value=total_value,
                    cash=cash,
                    positions_value=positions_value,
                )
                self.db.add(orm_eq)
                self.db.commit()
                self.db.refresh(orm_eq)
                eq_id = str(orm_eq.id)

            if self.stream_publisher:
                self.stream_publisher(
                    "equity_update",
                    {
                        "event_type": "equity_update",
                        "timestamp": datetime.now(tz=timezone.utc).timestamp() * 1000,
                        "strategy_id": self.strategy_id,
                        "total_value": float(total_value),
                        "cash": float(cash),
                        "positions_value": float(positions_value),
                    },
                )
            if self.db is not None:
                self.db.rollback()
            return eq_id
        except Exception as e:
            logger.error(f"Error saving equity point: {e}")
            return None

    def sync_portfolio_to_db(self, portfolio: Any) -> bool:
        """Full sync of portfolio state to PostgreSQL (upsert)."""
        try:
            portfolio_data = (
                portfolio.model_dump()
                if hasattr(portfolio, "model_dump")
                else portfolio.__dict__.copy()
            )
            serialized = self._serialize_for_json(portfolio_data)
            if self.db is not None:
                sid = uuid.UUID(self.strategy_id)
                uid = uuid.UUID(self.user_id)
                res = self.db.execute(
                    select(StrategyPortfolioORM).where(
                        StrategyPortfolioORM.strategy_id == sid,
                        StrategyPortfolioORM.user_id == uid,
                        StrategyPortfolioORM.mode == self.mode,
                    )
                )
                existing = res.scalar_one_or_none()
                if existing:
                    existing.current_cash = Decimal(
                        str(portfolio_data.get("current_cash", 0))
                    )
                    existing.portfolio_data = serialized
                    existing.performance = serialized.get("performance", {})
                    existing.updated_at = datetime.now(tz=timezone.utc)
                else:
                    self.db.add(
                        StrategyPortfolioORM(
                            strategy_id=sid,
                            user_id=uid,
                            strategy_name=portfolio_data.get("strategy_name", ""),
                            mode=self.mode,
                            initial_capital=Decimal(
                                str(portfolio_data.get("initial_capital", 0))
                            ),
                            current_cash=Decimal(
                                str(portfolio_data.get("current_cash", 0))
                            ),
                            lot_selection_method=str(
                                getattr(
                                    portfolio_data.get("lot_selection_method", "FIFO"),
                                    "value",
                                    portfolio_data.get("lot_selection_method", "FIFO"),
                                )
                            )[:16],
                            portfolio_data=serialized,
                            performance=serialized.get("performance", {}),
                        )
                    )
                self.db.commit()
                return True
        except Exception as e:
            if self.db is not None:
                self.db.rollback()
            logger.error(f"Error syncing portfolio to PostgreSQL: {e}")
        return False
