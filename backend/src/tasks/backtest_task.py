from datetime import datetime, timezone
from decimal import Decimal
import logging
from typing import Any, Dict
import uuid

from sqlalchemy import select

from ..database.client import AsyncSessionLocal
from ..database.orm_models import BacktestORM, BacktestTradeORM
from ..services.data_retrieval.data_manager import DataManager
from ..utils.strategy_executor import StrategyExecutor
from ..worker import app as procrastinate_app

logger = logging.getLogger(__name__)


async def _save_backtest_results(
    backtest_id: str, user_id: str, payload: Dict[str, Any], portfolio
) -> None:
    """Save backtest results and trades to PostgreSQL."""
    bid = uuid.UUID(str(backtest_id))
    uid = uuid.UUID(str(user_id))

    equity_curve = [
        {
            "timestamp": snapshot.timestamp.isoformat(),
            "value": float(snapshot.total_value),
            "cash": float(snapshot.cash),
            "positions_value": float(snapshot.positions_value),
        }
        for snapshot in portfolio.equity_curve
    ]

    final_equity = (
        float(portfolio.equity_curve[-1].total_value)
        if portfolio.equity_curve
        else float(portfolio.current_cash)
    )
    winning_pnl = sum(
        float(t.realized_pnl) for t in portfolio.completed_trades if t.realized_pnl > 0
    )
    losing_pnl = abs(
        sum(
            float(t.realized_pnl)
            for t in portfolio.completed_trades
            if t.realized_pnl < 0
        )
    )
    profit_factor = round(winning_pnl / losing_pnl, 4) if losing_pnl > 0 else 0.0
    perf = portfolio.performance
    stats = {
        "initial_capital": float(portfolio.initial_capital),
        "final_equity": final_equity,
        "total_return": perf.total_pnl_pct,
        "total_trades": perf.total_trades,
        "winning_trades": perf.winning_trades,
        "losing_trades": perf.losing_trades,
        "win_rate": perf.win_rate,
        "max_drawdown": perf.max_drawdown or 0.0,
        "sharpe_ratio": perf.sharpe_ratio or 0.0,
        "profit_factor": profit_factor,
        "avg_win": float(perf.avg_win) if perf.avg_win else None,
        "avg_loss": float(perf.avg_loss) if perf.avg_loss else None,
    }

    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(BacktestORM).where(BacktestORM.backtest_id == bid)
        )
        bt = res.scalar_one_or_none()
        if bt:
            bt.stats = stats
            bt.equity_curve = equity_curve
            bt.status = "completed"
            bt.progress = 100
            bt.completed_at = datetime.now(tz=timezone.utc)
            bt.updated_at = datetime.now(tz=timezone.utc)
        else:
            bt = BacktestORM(
                backtest_id=bid,
                user_id=uid,
                strategy_id=uuid.UUID(str(payload["strategy_id"]))
                if payload.get("strategy_id")
                else None,
                strategy_name=payload.get("strategy_name"),
                initial_capital=Decimal(str(payload.get("initial_capital", 10000))),
                timeframe=payload.get("timeframe", "1d"),
                start_date=datetime.fromisoformat(str(payload["start_date"])).date(),
                end_date=datetime.fromisoformat(str(payload["end_date"])).date(),
                data_provider=payload.get("data_provider", "alpaca"),
                stats=stats,
                equity_curve=equity_curve,
                status="completed",
                progress=100,
                completed_at=datetime.now(tz=timezone.utc),
            )
            session.add(bt)

        for trade in portfolio.completed_trades:
            session.add(
                BacktestTradeORM(
                    backtest_id=bid,
                    position_id=str(trade.lot_id) if trade.lot_id else None,
                    symbol=trade.symbol,
                    side=trade.trade_type.value
                    if hasattr(trade.trade_type, "value")
                    else str(trade.trade_type),
                    entry_date=trade.entry_time,
                    entry_price=Decimal(str(trade.entry_price)),
                    exit_date=trade.exit_time or trade.entry_time,
                    exit_price=Decimal(str(trade.exit_price or trade.entry_price)),
                    quantity=Decimal(str(trade.quantity)),
                    pnl=Decimal(str(trade.realized_pnl)),
                    return_pct=float(trade.realized_pnl_pct or 0.0),
                )
            )
        await session.commit()
    logger.info(f"Saved backtest results to PostgreSQL: {backtest_id}")


async def _save_backtest_error(backtest_id: str, user_id: str, error: str) -> None:
    """Save backtest failure status to PostgreSQL."""
    bid = uuid.UUID(str(backtest_id))
    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(BacktestORM).where(BacktestORM.backtest_id == bid)
        )
        bt = res.scalar_one_or_none()
        if bt:
            bt.status = "failed"
            bt.error = error
            bt.updated_at = datetime.now(tz=timezone.utc)
            await session.commit()
    logger.info(f"Saved backtest error to PostgreSQL: {backtest_id}")


async def _run_backtest_pipeline(payload: Dict[str, Any]):
    backtest_id = str(payload["backtest_id"])
    user_id = str(payload["user_id"])

    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(BacktestORM).where(BacktestORM.backtest_id == uuid.UUID(backtest_id))
        )
        bt = res.scalar_one_or_none()
        if bt:
            bt.status = "running"
            bt.progress = 10
            await session.commit()

    data_manager = DataManager(
        keys=payload.get("encrypted_keys", {}),
        provider_name=payload.get("data_provider", "alpaca"),
    )
    config = payload["strategy_config"].get("config", payload["strategy_config"])

    start_date = payload.get("start_date")
    end_date = payload.get("end_date")
    if hasattr(start_date, "isoformat"):
        start_date = start_date.isoformat()
    if hasattr(end_date, "isoformat"):
        end_date = end_date.isoformat()

    data = await data_manager.fetch_historical_data(
        symbols=config.get("symbols", []),
        start_date=start_date,
        end_date=end_date,
        timeframe=payload.get("timeframe", config.get("timeframe", "1d")),
    )

    executor = StrategyExecutor(
        strategy=payload["strategy_config"],
        data=data,
        initial_capital=payload["initial_capital"],
        encrypted_keys=payload.get("encrypted_keys", {}),
        data_provider=payload.get("data_provider", "alpaca"),
    )
    portfolio = await executor.execute_strategy()
    await _save_backtest_results(backtest_id, user_id, payload, portfolio)
    return portfolio


@procrastinate_app.task(
    name="src.tasks.backtest_task.run_backtest_task",
    queue="backtesting",
)
async def run_backtest_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Procrastinate async task to execute a backtest."""
    backtest_id = str(payload["backtest_id"])
    try:
        logger.info(f"Starting backtest task: {backtest_id}")
        await _run_backtest_pipeline(payload)
        return {"status": "success", "backtest_id": backtest_id}
    except Exception as e:
        logger.error(f"Backtest failed: {backtest_id}, error: {e}")
        try:
            await _save_backtest_error(backtest_id, payload.get("user_id", ""), str(e))
        except Exception as save_err:
            logger.error(f"Failed to save error status: {save_err}")
        return {"status": "failed", "backtest_id": backtest_id, "error": str(e)}
