from typing import List
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..crud.backtest import _orm_to_backtest
from ..crud.strategy import (
    create_strategy,
    delete_backtest_results_by_strategy,
    delete_strategy,
    get_default_strategies_from_db,
    get_strategies_by_user_id,
    get_strategy_by_id,
    toggle_strategy_status,
    update_strategy,
)
from ..database.orm_models import BacktestORM, DefaultStrategyORM
from ..dependencies import get_current_user_from_token, get_db
from ..models.backtest import Backtest
from ..models.strategy import Strategy, UserStrategy
from ..models.user import UserInDB
from ..utils.cache_utils import get_cached, set_cached

router = APIRouter()


@router.get("/user_strategies", response_model=List[Strategy])
async def get_user_strategies(
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Get all strategies for the current user"""
    try:
        return await get_strategies_by_user_id(db, str(current_user.id))
    except Exception as e:
        print(f"DEBUG: Error fetching strategies: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch strategies: {str(e)}",
        )


@router.get("/default", response_model=List[UserStrategy])
async def get_default_strategies_endpoint(db: AsyncSession = Depends(get_db)):
    """Get default strategies from PostgreSQL"""
    try:
        cache_key = "cache:strategies:defaults"
        cached = await get_cached(cache_key)
        if cached is not None:
            return cached

        strategy_docs = await get_default_strategies_from_db(db)
        strategy_creates = []
        for doc in strategy_docs:
            raw_config = doc.get("config", {})
            strategy_creates.append(
                UserStrategy(
                    name=doc["name"],
                    description=doc.get("description", ""),
                    config=raw_config,
                )
            )
        await set_cached(
            cache_key,
            [s.model_dump(mode="json") for s in strategy_creates],
            ttl=3600,
        )
        return strategy_creates
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load default strategies: {str(e)}",
        )


@router.get("/defaults/with-ids", response_model=List[dict])
async def get_default_strategies_with_ids(db: AsyncSession = Depends(get_db)):
    """Get default strategies with IDs for backtest selection"""
    try:
        cache_key = "cache:strategies:defaults:with-ids"
        cached = await get_cached(cache_key)
        if cached is not None:
            return cached

        result = await db.execute(select(DefaultStrategyORM))
        strategies = [
            {
                "id": str(s.id),
                "name": s.template_name,
                "description": s.template_description or "",
                "type": "default",
            }
            for s in result.scalars().all()
        ]
        await set_cached(cache_key, strategies, ttl=3600)
        return strategies
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load default strategies with IDs: {str(e)}",
        )


@router.get("/{strategy_id}", response_model=Strategy)
async def get_strategy(
    strategy_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific strategy by ID"""
    try:
        uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid strategy ID format"
        )

    strategy = await get_strategy_by_id(db, strategy_id, str(current_user.id))
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Strategy not found"
        )
    return strategy


@router.post("/", response_model=Strategy)
async def create_new_strategy(
    strategy_data: UserStrategy,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Create a new strategy"""
    try:
        return await create_strategy(db, strategy_data, str(current_user.id))
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create strategy: {str(e)}",
        )


@router.put("/{strategy_id}", response_model=Strategy)
async def update_existing_strategy(
    strategy_id: str,
    strategy_update: UserStrategy,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Update an existing strategy"""
    try:
        uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid strategy ID format"
        )

    updated_strategy = await update_strategy(
        db, strategy_id, strategy_update, str(current_user.id)
    )
    if not updated_strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Strategy not found or no changes made",
        )
    return updated_strategy


@router.delete("/{strategy_id}")
async def delete_existing_strategy(
    strategy_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Delete a strategy and its associated backtest results"""
    try:
        uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid strategy ID format"
        )

    strategy = await get_strategy_by_id(db, strategy_id, str(current_user.id))
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Strategy not found"
        )

    await delete_backtest_results_by_strategy(db, strategy_id)
    deleted = await delete_strategy(db, strategy_id, str(current_user.id))
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete strategy",
        )
    return {"message": "Strategy deleted successfully"}


@router.post("/{strategy_id}/toggle", response_model=Strategy)
async def toggle_strategy_trading(
    strategy_id: str,
    toggle_data: dict,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Toggle strategy active/inactive status"""
    try:
        uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid strategy ID format"
        )

    is_active = toggle_data.get("is_active", False)
    updated_strategy = await toggle_strategy_status(
        db, strategy_id, str(current_user.id), is_active
    )
    if not updated_strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Strategy not found"
        )
    return updated_strategy


@router.get("/{strategy_id}/backtest", response_model=List[Backtest])
async def get_strategy_backtest_results(
    strategy_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Get all backtest results for a strategy"""
    try:
        sid = uuid.UUID(strategy_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid strategy ID format"
        )

    strategy = await get_strategy_by_id(db, strategy_id, str(current_user.id))
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Strategy not found"
        )

    res = await db.execute(
        select(BacktestORM)
        .where(
            BacktestORM.strategy_id == sid,
            BacktestORM.user_id == uuid.UUID(str(current_user.id)),
        )
        .order_by(BacktestORM.created_at.desc())
    )
    return [_orm_to_backtest(row) for row in res.scalars().all()]


@router.get("/{strategy_id}/backtest/{backtest_id}", response_model=Backtest)
async def get_specific_backtest_result(
    strategy_id: str,
    backtest_id: str,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific backtest result"""
    try:
        sid = uuid.UUID(strategy_id)
        bid = uuid.UUID(backtest_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid ID format"
        )

    strategy = await get_strategy_by_id(db, strategy_id, str(current_user.id))
    if not strategy:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Strategy not found"
        )

    res = await db.execute(
        select(BacktestORM).where(
            BacktestORM.backtest_id == bid,
            BacktestORM.strategy_id == sid,
            BacktestORM.user_id == uuid.UUID(str(current_user.id)),
        )
    )
    row = res.scalar_one_or_none()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Backtest result not found"
        )
    return _orm_to_backtest(row)
