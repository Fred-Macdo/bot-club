from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import List, Literal, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.client import SyncSessionLocal
from ..database.orm_models import (
    CompletedTradeORM,
    DefaultStrategyORM,
    PositionLotORM,
    StrategyORM,
    StrategyPortfolioORM,
    TradingSessionORM,
    UserConfigORM,
)
from ..dependencies import get_current_user_from_token, get_db
from ..models.strategy import AccountTypeEnum
from ..models.trading_session import TradingSessionStatus
from ..models.user import User
from ..models.user_config import ConfigEncryption
from ..tasks.trading_tasks import run_live_strategy
from ..utils.asset_classifier import classify_asset_type, is_within_market_hours
from ..utils.cache_utils import get_cached, set_cached
from ..utils.portfolio_persistence import PortfolioPersistence

logger = logging.getLogger(__name__)

# Timeframe string → expected iteration interval in seconds
_TIMEFRAME_SECONDS = {
    "1M": 60,
    "5M": 300,
    "15M": 900,
    "30M": 1800,
    "1H": 3600,
    "4H": 14400,
    "1D": 86400,
}


def _compute_session_health(session: dict) -> str:
    """Return 'active', 'stale', or 'unknown' based on last_iteration_at vs timeframe."""
    last_iter = session.get("last_iteration_at")
    if not last_iter:
        # No iterations yet — check if session is very new (< 5 min since start)
        started = session.get("started_at")
        if started:
            started_dt = (
                datetime.fromisoformat(started) if isinstance(started, str) else started
            )
            if (datetime.now(tz=timezone.utc) - started_dt).total_seconds() < 300:
                return "starting"
        return "unknown"

    if isinstance(last_iter, str):
        last_iter = datetime.fromisoformat(last_iter)
    if last_iter.tzinfo is None:
        last_iter = last_iter.replace(tzinfo=timezone.utc)

    tf = (session.get("config") or {}).get("timeframe", "15M")
    interval = _TIMEFRAME_SECONDS.get(tf.upper(), 900)
    # Stale if no iteration in 3× the expected interval
    threshold = timedelta(seconds=interval * 3)
    if (datetime.now(tz=timezone.utc) - last_iter) > threshold:
        return "stale"
    return "active"


router = APIRouter()


class TradingRequest(BaseModel):
    strategy_id: str
    mode: Literal[AccountTypeEnum.LIVE, AccountTypeEnum.PAPER]
    data_provider: Literal["yahoo", "alpaca", "polygon"]
    initial_capital: Optional[float] = None  # None = use full account balance
    extended_hours: bool = False


@router.post("/run")
async def start_trading(
    trading_request: TradingRequest,
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """
    Starts live or paper trading for a given strategy via PostgreSQL + Procrastinate.
    Crypto strategies launch immediately.
    Stock strategies are stored with status='scheduled' and triggered during market hours
    by the Procrastinate periodic dispatcher (and immediately if market is currently open).
    """
    logger.info(f"Received trading start request: {trading_request}")
    uid = uuid.UUID(str(current_user.id))
    strategy_id = trading_request.strategy_id

    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid strategy_id")

    strat_res = await db.execute(select(StrategyORM).where(StrategyORM.id == sid))
    strat_obj = strat_res.scalar_one_or_none()
    strategy_config = strat_obj.config if strat_obj else None
    if not strat_obj:
        def_res = await db.execute(
            select(DefaultStrategyORM).where(DefaultStrategyORM.id == sid)
        )
        def_obj = def_res.scalar_one_or_none()
        if not def_obj:
            raise HTTPException(status_code=404, detail="Strategy not found")
        strategy_config = def_obj.yaml_config

    symbols = (strategy_config or {}).get("symbols", [])
    try:
        asset_type = classify_asset_type(symbols)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    request_dict = trading_request.model_dump(mode="json")
    user_dict = current_user.model_dump(mode="json")
    mode_str = trading_request.mode.value

    # Check existing active/pending/stopping session (enforced also by partial unique index)
    active_res = await db.execute(
        select(TradingSessionORM).where(
            TradingSessionORM.user_id == uid,
            TradingSessionORM.mode == mode_str,
            TradingSessionORM.status.in_(["pending", "active", "stopping"]),
        )
    )
    existing_session = active_res.scalar_one_or_none()
    if existing_session:
        now = datetime.now(tz=timezone.utc)
        updated_at = existing_session.updated_at
        if updated_at and updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        if (
            existing_session.status == TradingSessionStatus.STOPPING
            and updated_at is not None
            and (now - updated_at) > timedelta(seconds=15)
        ):
            existing_session.status = TradingSessionStatus.STOPPED
            existing_session.stopped_at = existing_session.stopped_at or now
            existing_session.updated_at = now
            await db.commit()
        elif existing_session.status == TradingSessionStatus.STOPPING:
            raise HTTPException(
                status_code=409,
                detail=f"A {mode_str} strategy is currently stopping. Please wait a few seconds and try again.",
            )
        else:
            raise HTTPException(
                status_code=409,
                detail=f"A {mode_str} strategy is already active. Stop it before starting another.",
            )

    if asset_type == "crypto":
        task_id = str(uuid.uuid4())
        session_row = TradingSessionORM(
            user_id=uid,
            strategy_id=sid,
            task_id=task_id,
            mode=mode_str,
            asset_type="crypto",
            extended_hours=trading_request.extended_hours,
            status="pending",
            config={**request_dict, "asset_type": "crypto"},
            strategy_config=strategy_config or {},
        )
        db.add(session_row)
        await db.commit()

        await run_live_strategy.configure(queue=f"{mode_str}_trading").defer_async(
            trading_request=request_dict,
            current_user=user_dict,
            task_id=task_id,
        )
        return {"task_id": task_id, "asset_type": "crypto"}

    # Stock strategy: persist as scheduled; periodic Procrastinate task triggers at market open
    schedule_name = f"stock:{uid}:{sid}:{mode_str}"
    extended = trading_request.extended_hours
    task_id = str(uuid.uuid4()) if is_within_market_hours(extended=extended) else None

    session_row = TradingSessionORM(
        user_id=uid,
        strategy_id=sid,
        task_id=task_id,
        mode=mode_str,
        asset_type="stock",
        extended_hours=extended,
        status="pending" if task_id else "scheduled",
        config={**request_dict, "asset_type": "stock", "schedule_name": schedule_name},
        strategy_config=strategy_config or {},
    )
    db.add(session_row)
    await db.commit()

    if task_id:
        await run_live_strategy.configure(queue=f"{mode_str}_trading").defer_async(
            trading_request=request_dict,
            current_user=user_dict,
            task_id=task_id,
        )
        logger.info(f"Market open — started immediate stock task {task_id}")

    return {
        "task_id": task_id,
        "asset_type": "stock",
        "schedule_name": schedule_name,
    }


class StopTradingRequest(BaseModel):
    strategy_id: Optional[str] = None
    task_id: Optional[str] = None
    mode: Optional[Literal["paper", "live"]] = None


@router.post("/stop")
async def stop_trading(
    trading_request: StopTradingRequest,
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """
    Cooperatively stops all matching running, pending, or scheduled trading sessions
    by setting stop_requested=True in PostgreSQL.
    """
    uid = uuid.UUID(str(current_user.id))
    sid = None
    if trading_request.strategy_id:
        try:
            sid = uuid.UUID(trading_request.strategy_id)
        except ValueError:
            sid = None

    active_or_stopping = ["active", "pending", "scheduled", "stopping"]
    sessions_to_stop: List[TradingSessionORM] = []

    if trading_request.task_id:
        res = await db.execute(
            select(TradingSessionORM).where(
                TradingSessionORM.task_id == trading_request.task_id,
                TradingSessionORM.user_id == uid,
                TradingSessionORM.status.in_(active_or_stopping),
            )
        )
        sessions_to_stop.extend(res.scalars().all())

    if sid is not None:
        stmt = select(TradingSessionORM).where(
            TradingSessionORM.strategy_id == sid,
            TradingSessionORM.user_id == uid,
            TradingSessionORM.status.in_(active_or_stopping),
        )
        if trading_request.mode:
            stmt = stmt.where(TradingSessionORM.mode == trading_request.mode)
        res = await db.execute(stmt)
        seen_ids = {s.session_id for s in sessions_to_stop}
        for s in res.scalars().all():
            if s.session_id not in seen_ids:
                sessions_to_stop.append(s)
                seen_ids.add(s.session_id)

    if not sessions_to_stop and trading_request.mode:
        res = await db.execute(
            select(TradingSessionORM).where(
                TradingSessionORM.user_id == uid,
                TradingSessionORM.mode == trading_request.mode,
                TradingSessionORM.status.in_(active_or_stopping),
            )
        )
        sessions_to_stop.extend(res.scalars().all())

    now = datetime.now(tz=timezone.utc)
    stopped_count = 0
    for session_obj in sessions_to_stop:
        session_obj.stop_requested = True
        # If the session isn't actively executing a live task (or its heartbeat is stale),
        # mark it STOPPED immediately so it cannot linger or block future deployments.
        last_beat = session_obj.heartbeat_at or session_obj.updated_at or session_obj.started_at
        if last_beat and last_beat.tzinfo is None:
            last_beat = last_beat.replace(tzinfo=timezone.utc)
        is_stale_worker = last_beat is not None and (now - last_beat) > timedelta(minutes=3)

        if (
            session_obj.status
            in (
                TradingSessionStatus.SCHEDULED,
                TradingSessionStatus.PENDING,
                TradingSessionStatus.STOPPING,
            )
            or not session_obj.task_id
            or is_stale_worker
        ):
            session_obj.status = TradingSessionStatus.STOPPED
            session_obj.stopped_at = session_obj.stopped_at or now
        else:
            session_obj.status = TradingSessionStatus.STOPPING
        session_obj.updated_at = now
        stopped_count += 1

    if stopped_count > 0:
        await db.commit()

    return {
        "status": "stop_requested",
        "task_id": trading_request.task_id,
        "stopped_sessions": stopped_count,
    }


@router.get("/active")
async def get_active_sessions(
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Returns all active/pending/scheduled trading sessions for the authenticated user."""
    try:
        uid = uuid.UUID(str(current_user.id))
        active_statuses = ["active", "pending", "scheduled"]
        res = await db.execute(
            select(TradingSessionORM).where(
                TradingSessionORM.user_id == uid,
                TradingSessionORM.status.in_(active_statuses),
            )
        )
        sessions = []
        for s in res.scalars().all():
            sess_dict = {
                "session_id": str(s.session_id),
                "strategy_id": str(s.strategy_id),
                "user_id": str(s.user_id),
                "task_id": s.task_id,
                "mode": s.mode,
                "asset_type": s.asset_type,
                "status": s.status,
                "config": s.config,
                "iteration_count": s.iteration_count,
                "started_at": s.started_at.isoformat() if s.started_at else None,
                "last_iteration_at": s.last_iteration_at.isoformat()
                if s.last_iteration_at
                else None,
                "created_at": s.created_at.isoformat(),
                "updated_at": s.updated_at.isoformat(),
            }
            if s.status == "scheduled":
                sess_dict["health"] = "scheduled"
            else:
                sess_dict["health"] = _compute_session_health(sess_dict)
            sessions.append(sess_dict)

        return {"active_sessions": sessions}
    except Exception as e:
        logger.error(f"Error fetching active sessions: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/session/{strategy_id}")
async def get_session_details(
    strategy_id: str,
    mode: Optional[str] = Query(None, description="Trading mode: 'paper' or 'live'"),
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Returns the trading session details and saved portfolio state."""
    try:
        uid = uuid.UUID(str(current_user.id))
        sid = uuid.UUID(strategy_id)
        stmt = select(TradingSessionORM).where(
            TradingSessionORM.strategy_id == sid,
            TradingSessionORM.user_id == uid,
        )
        if mode:
            stmt = stmt.where(TradingSessionORM.mode == mode)
        stmt = stmt.order_by(TradingSessionORM.created_at.desc())

        res = await db.execute(stmt)
        s = res.scalars().first()
        if not s:
            raise HTTPException(
                status_code=404, detail="No session found for this strategy"
            )

        session_dict = {
            "session_id": str(s.session_id),
            "strategy_id": str(s.strategy_id),
            "user_id": str(s.user_id),
            "task_id": s.task_id,
            "mode": s.mode,
            "status": s.status,
            "config": s.config,
            "iteration_count": s.iteration_count,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "stopped_at": s.stopped_at.isoformat() if s.stopped_at else None,
            "last_iteration_at": s.last_iteration_at.isoformat()
            if s.last_iteration_at
            else None,
            "created_at": s.created_at.isoformat(),
            "updated_at": s.updated_at.isoformat(),
        }

        effective_mode = mode or s.mode
        p_res = await db.execute(
            select(StrategyPortfolioORM).where(
                StrategyPortfolioORM.strategy_id == sid,
                StrategyPortfolioORM.user_id == uid,
                StrategyPortfolioORM.mode == effective_mode,
            )
        )
        p = p_res.scalar_one_or_none()
        if p:
            session_dict["portfolio"] = p.portfolio_data or {
                "portfolio_id": str(p.portfolio_id),
                "strategy_id": str(p.strategy_id),
                "user_id": str(p.user_id),
                "strategy_name": p.strategy_name,
                "initial_capital": float(p.initial_capital),
                "current_cash": float(p.current_cash),
                "performance": p.performance,
                "updated_at": p.updated_at.isoformat(),
            }
        return session_dict
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching session details: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# ==================== POSITIONS ENDPOINTS ====================


def _serialize_lot(doc: dict) -> dict:
    """Clean up a position_lots doc for JSON response."""
    doc.pop("_id", None)
    for key in ("entry_time", "created_at", "closed_at"):
        if doc.get(key) and hasattr(doc[key], "isoformat"):
            doc[key] = doc[key].isoformat()
    return doc


@router.get("/dashboard")
async def get_dashboard_data(
    mode: str = Query("paper", description="Trading mode: 'paper' or 'live'"),
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Returns bot-tracked completed trades from PostgreSQL + Alpaca account/history."""
    uid = uuid.UUID(str(current_user.id))
    user_id = str(uid)

    t_res = await db.execute(
        select(CompletedTradeORM)
        .where(CompletedTradeORM.user_id == uid, CompletedTradeORM.mode == mode)
        .order_by(CompletedTradeORM.exit_time.desc())
        .limit(500)
    )
    trades = [
        {
            "trade_id": str(t.trade_id),
            "lot_id": str(t.lot_id) if t.lot_id else None,
            "strategy_id": str(t.strategy_id),
            "user_id": str(t.user_id),
            "mode": t.mode,
            "symbol": t.symbol,
            "trade_type": t.trade_type,
            "quantity": float(t.quantity),
            "entry_price": float(t.entry_price),
            "exit_price": float(t.exit_price),
            "realized_pnl": float(t.realized_pnl),
            "realized_pnl_pct": t.realized_pnl_pct,
            "entry_reason": t.entry_reason,
            "exit_reason": t.exit_reason,
            "entry_time": t.entry_time.isoformat(),
            "exit_time": t.exit_time.isoformat(),
            "created_at": t.created_at.isoformat(),
        }
        for t in t_res.scalars().all()
    ]

    alpaca_cache_key = f"cache:dashboard:alpaca:{user_id}:{mode}"
    alpaca_data = await get_cached(alpaca_cache_key)

    if alpaca_data is None:
        try:
            import requests as _requests
            from ..services.trading.alpaca_client import AlpacaTradingClient

            cfg_res = await db.execute(
                select(UserConfigORM).where(UserConfigORM.user_id == uid)
            )
            cfg = cfg_res.scalar_one_or_none()
            if cfg:
                if mode == "paper":
                    api_key = cfg.alpaca_paper_api_key
                    secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_paper_secret_key)
                    is_paper = True
                else:
                    api_key = cfg.alpaca_live_api_key
                    secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_live_secret_key)
                    is_paper = False

                if api_key and secret_key:
                    alpaca = AlpacaTradingClient(
                        api_key=api_key, secret_key=secret_key, paper=is_paper
                    )
                    account = alpaca.get_account()
                    ph_resp = _requests.get(
                        f"{alpaca.base_url}/v2/account/portfolio/history",
                        headers=alpaca.headers,
                    )
                    portfolio_history = ph_resp.json() if ph_resp.ok else {}
                    alpaca_data = {"account": account, "portfolio_history": portfolio_history}
                    await set_cached(alpaca_cache_key, alpaca_data, ttl=60)
                else:
                    alpaca_data = {}
            else:
                alpaca_data = {}
        except Exception as alpaca_err:
            logger.warning(f"Could not fetch Alpaca data for dashboard: {alpaca_err}")
            alpaca_data = {}

    return {
        "trades": trades,
        "account": alpaca_data.get("account", {}),
        "portfolio_history": alpaca_data.get("portfolio_history", {}),
        "mode": mode,
    }


@router.get("/positions")
async def get_open_positions(
    mode: str = Query("paper", description="Trading mode: 'paper' or 'live'"),
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Returns all open position lots enriched with live Alpaca position data."""
    uid = uuid.UUID(str(current_user.id))

    lots_res = await db.execute(
        select(PositionLotORM).where(
            PositionLotORM.user_id == uid,
            PositionLotORM.mode == mode,
            PositionLotORM.status == "open",
        )
    )
    lots = list(lots_res.scalars().all())
    if not lots:
        return {"positions": []}

    strategy_ids = list({lot.strategy_id for lot in lots})
    session_map: dict = {}
    for sid in strategy_ids:
        s_res = await db.execute(
            select(TradingSessionORM)
            .where(TradingSessionORM.strategy_id == sid, TradingSessionORM.user_id == uid)
            .order_by(TradingSessionORM.created_at.desc())
        )
        sess = s_res.scalars().first()
        if sess:
            session_map[str(sid)] = sess

    alpaca_pos_map: dict = {}
    try:
        cfg_res = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = cfg_res.scalar_one_or_none()
        if cfg:
            if mode == "paper":
                api_key = cfg.alpaca_paper_api_key
                secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_paper_secret_key)
                is_paper = True
            else:
                api_key = cfg.alpaca_live_api_key
                secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_live_secret_key)
                is_paper = False

            if api_key and secret_key:
                from ..services.trading.alpaca_client import AlpacaTradingClient

                alpaca = AlpacaTradingClient(
                    api_key=api_key, secret_key=secret_key, paper=is_paper
                )
                for ap in alpaca.get_positions():
                    ap_sym = ap.get("symbol", "")
                    alpaca_pos_map[ap_sym] = ap
                    for suffix in ("USD", "USDT", "USDC"):
                        if ap_sym.upper().endswith(suffix) and len(ap_sym) > len(suffix):
                            alpaca_pos_map[ap_sym[: -len(suffix)]] = ap
                            break
    except Exception as price_err:
        logger.warning(f"Could not fetch live positions from Alpaca: {price_err}")

    enriched: List[dict] = []
    for lot_obj in lots:
        sid_str = str(lot_obj.strategy_id)
        sess = session_map.get(sid_str)
        sym = lot_obj.symbol
        ap = alpaca_pos_map.get(sym) or alpaca_pos_map.get(sym + "USD")
        if not ap:
            continue

        enriched.append(
            {
                "lot_id": str(lot_obj.lot_id),
                "strategy_id": sid_str,
                "user_id": str(lot_obj.user_id),
                "mode": lot_obj.mode,
                "symbol": sym,
                "quantity": float(ap.get("qty") or lot_obj.quantity),
                "entry_price": float(lot_obj.entry_price),
                "cost_basis": float(lot_obj.cost_basis),
                "entry_time": lot_obj.entry_time.isoformat(),
                "strategy_name": (sess.config or {}).get("strategy_name", "Unknown Strategy")
                if sess
                else "Unknown Strategy",
                "asset_type": (sess.asset_type or "stock") if sess else "stock",
                "current_price": float(ap.get("current_price") or 0) or None,
                "unrealized_pnl": float(ap.get("unrealized_pl") or 0),
                "unrealized_pnl_pct": float(ap.get("unrealized_plpc") or 0) * 100,
                "qty_source": "alpaca",
            }
        )

    return {"positions": enriched}


class LiquidateRequest(BaseModel):
    symbol: str
    strategy_id: str
    mode: Literal["paper", "live"] = "paper"


@router.post("/positions/liquidate")
async def liquidate_position(
    request: LiquidateRequest,
    current_user: User = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Manually liquidates an open position at the current market price."""
    uid = uuid.UUID(str(current_user.id))
    sid = uuid.UUID(request.strategy_id)
    symbol = request.symbol.upper().strip()

    lot_res = await db.execute(
        select(PositionLotORM).where(
            PositionLotORM.symbol == symbol,
            PositionLotORM.strategy_id == sid,
            PositionLotORM.user_id == uid,
            PositionLotORM.mode == request.mode,
            PositionLotORM.status == "open",
        )
    )
    existing_lot = lot_res.scalars().first()
    if not existing_lot:
        raise HTTPException(
            status_code=404,
            detail=f"No open position found for {symbol} in this strategy/mode.",
        )

    s_res = await db.execute(
        select(TradingSessionORM)
        .where(TradingSessionORM.strategy_id == sid, TradingSessionORM.user_id == uid)
        .order_by(TradingSessionORM.created_at.desc())
    )
    session_obj = s_res.scalars().first()
    asset_type = (session_obj.asset_type or "stock") if session_obj else "stock"

    if asset_type == "stock" and not is_within_market_hours(extended=False):
        raise HTTPException(
            status_code=400,
            detail="US stock markets are currently closed. Liquidation is only available during regular market hours (9:30 AM – 4:00 PM ET, Mon–Fri).",
        )

    cfg_res = await db.execute(select(UserConfigORM).where(UserConfigORM.user_id == uid))
    cfg = cfg_res.scalar_one_or_none()
    if not cfg:
        raise HTTPException(status_code=400, detail="Alpaca API credentials are not configured.")

    if request.mode == "paper":
        api_key = cfg.alpaca_paper_api_key
        secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_paper_secret_key)
        is_paper = True
    else:
        api_key = cfg.alpaca_live_api_key
        secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_live_secret_key)
        is_paper = False

    if not api_key or not secret_key:
        raise HTTPException(
            status_code=400,
            detail="Alpaca API credentials are not configured for this account mode.",
        )

    from ..services.trading.alpaca_client import AlpacaTradingClient
    from ..models.portfolio_models import StrategyPortfolio

    alpaca = AlpacaTradingClient(api_key=api_key, secret_key=secret_key, paper=is_paper)
    order_symbol = f"{symbol}/USD" if asset_type == "crypto" else symbol

    try:
        order = alpaca.close_position(order_symbol)
    except Exception as alpaca_err:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to submit liquidation order to Alpaca: {str(alpaca_err)}",
        )

    order_id = order.get("id")
    if order_id:
        try:
            order = alpaca.wait_for_order_fill(order_id, timeout=45)
        except Exception:
            pass

    fill_status = order.get("status", "unknown")
    if fill_status not in ("filled", "partially_filled"):
        raise HTTPException(
            status_code=502,
            detail=f"Liquidation order did not fill (status: {fill_status}). Please try again.",
        )

    fill_price = float(order.get("filled_avg_price") or order.get("limit_price") or 0)
    fill_qty = float(order.get("filled_qty") or existing_lot.quantity)

    p_res = await db.execute(
        select(StrategyPortfolioORM).where(
            StrategyPortfolioORM.strategy_id == sid,
            StrategyPortfolioORM.user_id == uid,
            StrategyPortfolioORM.mode == request.mode,
        )
    )
    portfolio_row = p_res.scalar_one_or_none()
    now = datetime.now(tz=timezone.utc)
    total_pnl = 0.0

    if portfolio_row and portfolio_row.portfolio_data:
        try:
            portfolio = StrategyPortfolio(**portfolio_row.portfolio_data)
            completed_trades = portfolio.process_sell(
                symbol=symbol,
                quantity=Decimal(str(fill_qty)),
                exit_price=Decimal(str(fill_price)),
                exit_time=now,
                reason="Manual liquidation",
            )
            total_pnl = float(sum(t.realized_pnl for t in completed_trades))
            with SyncSessionLocal() as sync_db:
                persistence = PortfolioPersistence(
                    db=sync_db,
                    stream_publisher=None,
                    strategy_id=request.strategy_id,
                    user_id=str(uid),
                    mode=request.mode,
                )
                for trade in completed_trades:
                    persistence.save_completed_trade(trade)
                persistence.sync_portfolio_to_db(portfolio)
        except Exception as persist_err:
            logger.error(f"Portfolio persistence error after liquidation of {symbol}: {persist_err}")
    else:
        entry_price = float(existing_lot.entry_price)
        quantity = float(existing_lot.quantity or fill_qty)
        total_pnl = (fill_price - entry_price) * quantity
        await db.execute(
            update(PositionLotORM)
            .where(
                PositionLotORM.symbol == symbol,
                PositionLotORM.strategy_id == sid,
                PositionLotORM.user_id == uid,
                PositionLotORM.mode == request.mode,
                PositionLotORM.status == "open",
            )
            .values(status="closed", closed_at=now, exit_price=Decimal(str(fill_price)))
        )
        await db.commit()

    return {
        "success": True,
        "symbol": symbol,
        "fill_price": fill_price,
        "fill_qty": fill_qty,
        "pnl": total_pnl,
        "status": fill_status,
    }
