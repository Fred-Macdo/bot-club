from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Union
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.orm_models import BacktestORM, BacktestTradeORM, DefaultStrategyORM, StrategyORM
from ..models.backtest import Backtest, BacktestMetrics, BacktestSummary, EquityPoint, TradeDetail


def _orm_to_backtest(obj: BacktestORM, trades: Optional[List[BacktestTradeORM]] = None) -> Backtest:
    trade_details: List[TradeDetail] = []
    if trades:
        for t in trades:
            trade_details.append(
                TradeDetail(
                    id=t.id,
                    position_id=t.position_id,
                    symbol=t.symbol,
                    side=t.side,
                    entry_date=t.entry_date,
                    entry_price=float(t.entry_price),
                    exit_date=t.exit_date,
                    exit_price=float(t.exit_price) if t.exit_price is not None else None,
                    quantity=float(t.quantity),
                    pnl=float(t.pnl),
                    return_pct=t.return_pct,
                )
            )
    stats = obj.stats or {}
    metrics = BacktestMetrics(
        initial_capital=float(stats.get("initial_capital", obj.initial_capital)),
        final_equity=float(stats.get("final_equity", obj.initial_capital)),
        total_return=float(stats.get("total_return", 0.0)),
        total_trades=int(stats.get("total_trades", 0)),
        winning_trades=int(stats.get("winning_trades", 0)),
        losing_trades=int(stats.get("losing_trades", 0)),
        win_rate=float(stats.get("win_rate", 0.0)),
        max_drawdown=float(stats.get("max_drawdown", 0.0)),
        sharpe_ratio=float(stats.get("sharpe_ratio", 0.0)),
        profit_factor=float(stats.get("profit_factor", 0.0)),
        avg_win=stats.get("avg_win"),
        avg_loss=stats.get("avg_loss"),
    )
    eq_points = [EquityPoint(**p) for p in (obj.equity_curve or [])]
    return Backtest(
        _id=str(obj.backtest_id),
        user_id=str(obj.user_id),
        strategy_id=str(obj.strategy_id) if obj.strategy_id else "",
        initial_capital=float(obj.initial_capital),
        timeframe=obj.timeframe,
        start_date=obj.start_date.isoformat(),
        end_date=obj.end_date.isoformat(),
        data_provider=obj.data_provider,
        stats=metrics,
        trades=trade_details,
        equity_curve=eq_points,
        status=obj.status,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


async def create_backtest(
    db: AsyncSession, user_id: Union[str, uuid.UUID], backtest_data: dict
) -> Backtest:
    uid = uuid.UUID(str(user_id))
    sid = uuid.UUID(str(backtest_data["strategy_id"])) if backtest_data.get("strategy_id") else None
    orm_obj = BacktestORM(
        user_id=uid,
        strategy_id=sid,
        strategy_name=backtest_data.get("strategy_name"),
        status=backtest_data.get("status", "pending"),
        initial_capital=Decimal(str(backtest_data.get("initial_capital", 10000))),
        timeframe=backtest_data.get("timeframe", "1d"),
        start_date=datetime.fromisoformat(str(backtest_data["start_date"])).date()
        if isinstance(backtest_data.get("start_date"), str)
        else backtest_data["start_date"],
        end_date=datetime.fromisoformat(str(backtest_data["end_date"])).date()
        if isinstance(backtest_data.get("end_date"), str)
        else backtest_data["end_date"],
        data_provider=backtest_data.get("data_provider", "ALPACA"),
        symbols=backtest_data.get("symbols", []),
        strategy_config=backtest_data.get("strategy_config", {}),
        stats=backtest_data.get("stats", {}),
        equity_curve=backtest_data.get("equity_curve", []),
    )
    db.add(orm_obj)
    await db.commit()
    await db.refresh(orm_obj)
    return _orm_to_backtest(orm_obj)


async def get_backtest_by_id(
    db: AsyncSession, backtest_id: Union[str, uuid.UUID], user_id: Union[str, uuid.UUID]
) -> Optional[Backtest]:
    try:
        bid = uuid.UUID(str(backtest_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(
        select(BacktestORM).where(
            BacktestORM.backtest_id == bid, BacktestORM.user_id == uid
        )
    )
    obj = result.scalar_one_or_none()
    if not obj:
        return None

    trades_res = await db.execute(
        select(BacktestTradeORM).where(BacktestTradeORM.backtest_id == bid)
    )
    return _orm_to_backtest(obj, list(trades_res.scalars().all()))


async def get_backtests_by_user_id(
    db: AsyncSession, user_id: Union[str, uuid.UUID], limit: int = 50, skip: int = 0
) -> List[BacktestSummary]:
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return []

    stmt = (
        select(BacktestORM, StrategyORM.name)
        .outerjoin(StrategyORM, BacktestORM.strategy_id == StrategyORM.id)
        .where(BacktestORM.user_id == uid)
        .order_by(BacktestORM.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    result = await db.execute(stmt)
    summaries: List[BacktestSummary] = []
    for bt, strat_name in result.all():
        stats = bt.stats or {}
        summaries.append(
            BacktestSummary(
                id=str(bt.backtest_id),
                strategy_id=str(bt.strategy_id) if bt.strategy_id else "",
                strategy_name=bt.strategy_name or strat_name or "Strategy",
                total_return=float(stats.get("total_return", 0.0)),
                sharpe_ratio=float(stats.get("sharpe_ratio", 0.0)),
                max_drawdown=float(stats.get("max_drawdown", 0.0)),
                total_trades=int(stats.get("total_trades", 0)),
                start_date=bt.start_date.isoformat(),
                end_date=bt.end_date.isoformat(),
                created_at=bt.created_at,
            )
        )
    return summaries


async def get_backtests_by_strategy_id(
    db: AsyncSession,
    strategy_id: Union[str, uuid.UUID],
    user_id: Union[str, uuid.UUID],
    limit: int = 10,
) -> List[BacktestSummary]:
    try:
        sid = uuid.UUID(str(strategy_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return []

    stmt = (
        select(BacktestORM, StrategyORM.name)
        .outerjoin(StrategyORM, BacktestORM.strategy_id == StrategyORM.id)
        .where(BacktestORM.strategy_id == sid, BacktestORM.user_id == uid)
        .order_by(BacktestORM.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    summaries: List[BacktestSummary] = []
    for bt, strat_name in result.all():
        stats = bt.stats or {}
        summaries.append(
            BacktestSummary(
                id=str(bt.backtest_id),
                strategy_id=str(bt.strategy_id) if bt.strategy_id else "",
                strategy_name=bt.strategy_name or strat_name or "Strategy",
                total_return=float(stats.get("total_return", 0.0)),
                sharpe_ratio=float(stats.get("sharpe_ratio", 0.0)),
                max_drawdown=float(stats.get("max_drawdown", 0.0)),
                total_trades=int(stats.get("total_trades", 0)),
                start_date=bt.start_date.isoformat(),
                end_date=bt.end_date.isoformat(),
                created_at=bt.created_at,
            )
        )
    return summaries


async def update_backtest(
    db: AsyncSession,
    backtest_id: Union[str, uuid.UUID],
    user_id: Union[str, uuid.UUID],
    update_data: dict,
) -> Optional[Backtest]:
    try:
        bid = uuid.UUID(str(backtest_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(
        select(BacktestORM).where(
            BacktestORM.backtest_id == bid, BacktestORM.user_id == uid
        )
    )
    obj = result.scalar_one_or_none()
    if not obj:
        return None

    for k, v in update_data.items():
        if hasattr(obj, k):
            setattr(obj, k, v)
    obj.updated_at = datetime.now(tz=timezone.utc)
    await db.commit()
    await db.refresh(obj)
    return _orm_to_backtest(obj)


async def delete_backtest(
    db: AsyncSession, backtest_id: Union[str, uuid.UUID], user_id: Union[str, uuid.UUID]
) -> bool:
    try:
        bid = uuid.UUID(str(backtest_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return False

    result = await db.execute(
        delete(BacktestORM).where(
            BacktestORM.backtest_id == bid, BacktestORM.user_id == uid
        )
    )
    await db.commit()
    return (result.rowcount or 0) > 0


async def get_backtest_count_by_user(
    db: AsyncSession, user_id: Union[str, uuid.UUID]
) -> int:
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return 0

    result = await db.execute(
        select(func.count()).select_from(BacktestORM).where(BacktestORM.user_id == uid)
    )
    return int(result.scalar_one() or 0)


async def get_backtest_results_from_db(db: AsyncSession, backtest_id: str) -> Optional[dict]:
    try:
        bid = uuid.UUID(str(backtest_id))
    except ValueError:
        return None
    result = await db.execute(select(BacktestORM).where(BacktestORM.backtest_id == bid))
    obj = result.scalar_one_or_none()
    if not obj:
        return None
    return {
        "backtest_id": str(obj.backtest_id),
        "status": obj.status,
        "progress": obj.progress,
        "error": obj.error,
        "stats": obj.stats,
        "equity_curve": obj.equity_curve,
        "logs": obj.logs,
    }


async def get_strategy_for_backtest(
    db: AsyncSession, strategy_id_str: str, user_id: Union[str, uuid.UUID]
) -> Optional[Dict[str, Any]]:
    try:
        sid = uuid.UUID(str(strategy_id_str))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    res = await db.execute(
        select(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
    )
    strat = res.scalar_one_or_none()
    if strat:
        return {
            "_id": str(strat.id),
            "id": str(strat.id),
            "user_id": str(strat.user_id),
            "name": strat.name,
            "description": strat.description,
            "config": strat.config,
        }

    def_res = await db.execute(
        select(DefaultStrategyORM).where(DefaultStrategyORM.id == sid)
    )
    default_strat = def_res.scalar_one_or_none()
    if default_strat:
        return {
            "_id": str(default_strat.id),
            "id": str(default_strat.id),
            "name": default_strat.template_name,
            "description": default_strat.template_description,
            "config": default_strat.yaml_config,
        }

    return None
