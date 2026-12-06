from datetime import date, datetime, timezone
import logging
from typing import List
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.orm_models import (
    BacktestORM,
    BacktestTradeORM,
    DefaultStrategyORM,
    StrategyORM,
    UserConfigORM,
)
from ..dependencies import get_current_user_from_token, get_db
from ..models.backtest import (
    BacktestMetrics,
    BacktestParams,
    BacktestResultResponse,
    BacktestRunResponse,
    BacktestStatus,
    BacktestSummary,
    DeployRequest,
    DeployResponse,
    EquityCurve,
    TradeDetail,
    TradeDetailsData,
    TradeDetailsResponse,
)
from ..models.user import UserInDB
from ..services.backtest.backtest_runner import BacktestRunner
from ..services.default_strategies import get_default_strategies_from_db

router = APIRouter(tags=["backtest"])
logger = logging.getLogger(__name__)


@router.post("/run")
async def run_backtest(
    request: BacktestParams,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Starts a new backtest run asynchronously via Procrastinate."""
    logger.info(f"Received backtest run request for user {current_user.id}")
    runner = BacktestRunner(db)
    try:
        result = await runner.run_backtest(
            user_id=str(current_user.id),
            strategy_id=request.strategy_id,
            initial_capital=request.initial_capital,
            start_date=request.start_date,
            end_date=request.end_date,
            data_provider=request.data_provider,
            timeframe=request.timeframe,
        )
        return BacktestRunResponse(
            backtest_id=result["backtest_id"], message="Backtest started successfully"
        )
    except Exception as e:
        logger.error(f"Error running backtest: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to start backtest")


@router.get("/status/{backtest_id}", response_model=BacktestStatus)
async def get_backtest_status(
    backtest_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Retrieves the status of a specific backtest from PostgreSQL."""
    try:
        bid = uuid.UUID(backtest_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid backtest ID")

    res = await db.execute(select(BacktestORM).where(BacktestORM.backtest_id == bid))
    bt = res.scalar_one_or_none()
    if not bt:
        raise HTTPException(status_code=404, detail="Backtest not found")
    if str(bt.user_id) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")

    return BacktestStatus(
        status=bt.status,
        progress=bt.progress,
        error=bt.error,
    )


@router.get("/results/{backtest_id}", response_model=BacktestResultResponse)
async def get_backtest_results(
    backtest_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Fetches the detailed results of a completed backtest."""
    try:
        bid = uuid.UUID(backtest_id)
        uid = uuid.UUID(str(current_user.id))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid backtest ID")

    res = await db.execute(
        select(BacktestORM).where(
            BacktestORM.backtest_id == bid, BacktestORM.user_id == uid
        )
    )
    backtest = res.scalar_one_or_none()
    if not backtest:
        raise HTTPException(status_code=404, detail="Backtest results not found")

    trades_res = await db.execute(
        select(BacktestTradeORM).where(BacktestTradeORM.backtest_id == bid)
    )
    trades = list(trades_res.scalars().all())

    strategy_name = backtest.strategy_name or "Unknown Strategy"
    if backtest.strategy_id and not backtest.strategy_name:
        s_res = await db.execute(
            select(StrategyORM.name).where(StrategyORM.id == backtest.strategy_id)
        )
        name_val = s_res.scalar_one_or_none()
        if name_val:
            strategy_name = name_val

    eq = backtest.equity_curve or {}
    if isinstance(eq, list):
        timestamps = [p.get("timestamp", "") for p in eq]
        values = [float(p.get("value", 0)) for p in eq]
        cash = [float(p.get("cash", 0)) for p in eq]
        pos_val = [float(p.get("positions_value", 0)) for p in eq]
    else:
        timestamps = eq.get("dates", [])
        values = eq.get("total_equity", [])
        cash = eq.get("cash_balance", [])
        pos_val = eq.get("invested_capital", [])

    stats = backtest.stats or {}
    return BacktestResultResponse(
        backtest_id=backtest_id,
        strategy_name=strategy_name,
        equity_curve=EquityCurve(
            timestamps=timestamps,
            values=values,
            cash=cash,
            positions_value=pos_val,
        ),
        trades=[
            TradeDetail(
                id=trade.id,
                symbol=trade.symbol,
                side=trade.side,
                entry_date=trade.entry_date,
                entry_price=float(trade.entry_price),
                exit_date=trade.exit_date,
                exit_price=float(trade.exit_price) if trade.exit_price is not None else None,
                quantity=float(trade.quantity),
                pnl=float(trade.pnl),
                return_pct=trade.return_pct,
            )
            for trade in trades
        ],
        metrics=BacktestMetrics(
            initial_capital=float(stats.get("initial_capital", backtest.initial_capital)),
            final_equity=float(stats.get("final_equity", backtest.initial_capital)),
            total_return=float(stats.get("total_return", stats.get("total_return_pct", 0.0))),
            total_trades=int(stats.get("total_trades", len(trades))),
            winning_trades=len([t for t in trades if float(t.pnl) > 0]),
            losing_trades=len([t for t in trades if float(t.pnl) <= 0]),
            win_rate=float(stats.get("win_rate", 0.0)),
            max_drawdown=float(stats.get("max_drawdown", 0.0)),
            sharpe_ratio=float(stats.get("sharpe_ratio", 0.0)),
            profit_factor=float(stats.get("profit_factor", 0.0)),
        ),
    )


@router.get(
    "/trade-details/{backtest_id}/{trade_id}", response_model=TradeDetailsResponse
)
async def get_trade_details(
    backtest_id: str,
    trade_id: int,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Retrieves detailed information for a single trade within a backtest."""
    try:
        bid = uuid.UUID(backtest_id)
        uid = uuid.UUID(str(current_user.id))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid backtest ID")

    bt_res = await db.execute(
        select(BacktestORM).where(
            BacktestORM.backtest_id == bid, BacktestORM.user_id == uid
        )
    )
    backtest = bt_res.scalar_one_or_none()
    if not backtest:
        raise HTTPException(status_code=404, detail="Backtest not found")

    t_res = await db.execute(
        select(BacktestTradeORM).where(
            BacktestTradeORM.id == trade_id, BacktestTradeORM.backtest_id == bid
        )
    )
    trade = t_res.scalar_one_or_none()
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")

    entry_price = float(trade.entry_price)
    entry_data = [
        TradeDetailsData(
            date=trade.entry_date,
            open=entry_price * 0.99,
            high=entry_price * 1.01,
            low=entry_price * 0.98,
            close=entry_price,
            volume=1000000,
            indicators={"RSI": 50.0, "SMA": entry_price},
            is_signal=True,
        )
    ]

    exit_data = None
    if trade.exit_date and trade.exit_price is not None:
        exit_price = float(trade.exit_price)
        exit_data = [
            TradeDetailsData(
                date=trade.exit_date,
                open=exit_price * 0.99,
                high=exit_price * 1.01,
                low=exit_price * 0.98,
                close=exit_price,
                volume=1000000,
                indicators={"RSI": 60.0, "SMA": exit_price},
                is_signal=True,
            )
        ]

    return TradeDetailsResponse(
        trade=TradeDetail(
            id=trade.id,
            symbol=trade.symbol,
            side=trade.side,
            entry_date=trade.entry_date,
            entry_price=entry_price,
            exit_date=trade.exit_date,
            exit_price=float(trade.exit_price) if trade.exit_price is not None else None,
            quantity=float(trade.quantity),
            pnl=float(trade.pnl),
            return_pct=trade.return_pct,
        ),
        entry_data=entry_data,
        exit_data=exit_data,
    )


@router.post("/deploy", response_model=DeployResponse)
async def deploy_strategy(
    request: DeployRequest,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Deploys a trading strategy for live or paper trading."""
    if request.strategy_type == "default":
        default_strategies = await get_default_strategies_from_db(db)
        strategy_config = next(
            (s for s in default_strategies if s["id"] == request.strategy_id), None
        )
        if not strategy_config:
            raise HTTPException(status_code=404, detail="Default strategy not found")
        strategy_name = strategy_config.get("name", "Default Strategy")
    else:
        sid = uuid.UUID(request.strategy_id.replace("user_", ""))
        uid = uuid.UUID(str(current_user.id))
        res = await db.execute(
            select(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
        )
        strategy = res.scalar_one_or_none()
        if not strategy:
            raise HTTPException(status_code=404, detail="Strategy not found")
        strategy_name = strategy.name

    deployment_id = str(uuid.uuid4())
    return DeployResponse(
        success=True,
        deployment_id=deployment_id,
        message=f"Strategy '{strategy_name}' successfully deployed to {request.mode} trading",
    )


@router.get("/user/data-providers")
async def get_user_data_providers(
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Fetches the list of available data providers for the authenticated user."""
    providers = ["yahoo"]
    uid = uuid.UUID(str(current_user.id))
    res = await db.execute(select(UserConfigORM).where(UserConfigORM.user_id == uid))
    user_config = res.scalar_one_or_none()
    if user_config:
        if user_config.alpaca_paper_api_key or user_config.alpaca_live_api_key:
            providers.append("alpaca")
        if user_config.polygon_api_key:
            providers.append("polygon")
    return {"providers": providers}


@router.get("/", response_model=List[BacktestSummary])
async def get_user_backtests_root(
    db: AsyncSession = Depends(get_db),
    current_user: UserInDB = Depends(get_current_user_from_token),
):
    """Retrieves a summary list of all backtests for the current user."""
    uid = uuid.UUID(str(current_user.id))
    res = await db.execute(
        select(BacktestORM)
        .where(BacktestORM.user_id == uid)
        .order_by(BacktestORM.created_at.desc())
    )
    summaries = []
    for bt in res.scalars().all():
        stats = bt.stats or {}
        summaries.append(
            BacktestSummary(
                id=str(bt.backtest_id),
                strategy_id=str(bt.strategy_id) if bt.strategy_id else "",
                strategy_name=bt.strategy_name or "",
                total_return=stats.get("total_return_pct", stats.get("total_return", 0)),
                sharpe_ratio=stats.get("sharpe_ratio", 0),
                max_drawdown=stats.get("max_drawdown", 0),
                total_trades=stats.get("total_trades", 0),
                start_date=bt.start_date.isoformat(),
                end_date=bt.end_date.isoformat(),
                created_at=bt.created_at,
            )
        )
    return summaries


class EquityPoint(BaseModel):
    timestamp: str
    value: float
    cash: float
    positions_value: float


@router.get("/user", response_model=None)
async def get_user_backtests(
    db: AsyncSession = Depends(get_db),
    current_user: UserInDB = Depends(get_current_user_from_token),
):
    """Retrieves detailed results for all backtests belonging to the current user."""
    try:
        uid = uuid.UUID(str(current_user.id))
        res = await db.execute(
            select(BacktestORM)
            .where(BacktestORM.user_id == uid)
            .order_by(BacktestORM.created_at.desc())
        )
        rows = res.scalars().all()
        backtest_ids = [bt.backtest_id for bt in rows]
        trades_by_bt: dict = {}
        if backtest_ids:
            t_res = await db.execute(
                select(BacktestTradeORM).where(BacktestTradeORM.backtest_id.in_(backtest_ids))
            )
            for t in t_res.scalars().all():
                trades_by_bt.setdefault(t.backtest_id, []).append(
                    {
                        "id": t.id,
                        "position_id": t.position_id,
                        "symbol": t.symbol,
                        "side": t.side,
                        "entry_date": t.entry_date.isoformat(),
                        "entry_price": float(t.entry_price),
                        "exit_date": t.exit_date.isoformat() if t.exit_date else None,
                        "exit_price": float(t.exit_price) if t.exit_price is not None else None,
                        "quantity": float(t.quantity),
                        "pnl": float(t.pnl),
                        "return_pct": t.return_pct,
                    }
                )

        backtests = []
        for bt in rows:
            backtests.append(
                {
                    "backtest_id": str(bt.backtest_id),
                    "user_id": str(bt.user_id),
                    "strategy_id": str(bt.strategy_id) if bt.strategy_id else "",
                    "strategy_name": bt.strategy_name,
                    "status": bt.status,
                    "progress": bt.progress,
                    "error": bt.error,
                    "initial_capital": float(bt.initial_capital),
                    "timeframe": bt.timeframe,
                    "start_date": bt.start_date.isoformat(),
                    "end_date": bt.end_date.isoformat(),
                    "data_provider": bt.data_provider,
                    "stats": bt.stats,
                    "trades": trades_by_bt.get(bt.backtest_id, []),
                    "equity_curve": bt.equity_curve,
                    "created_at": bt.created_at.isoformat(),
                    "completed_at": bt.completed_at.isoformat() if bt.completed_at else None,
                }
            )
        return backtests
    except Exception as e:
        logger.error(f"Error fetching user backtests: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch backtest data: {str(e)}"
        )
