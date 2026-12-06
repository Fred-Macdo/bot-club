from datetime import datetime, timezone
from typing import List, Optional, Union
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.orm_models import BacktestORM, DefaultStrategyORM, StrategyORM
from ..models.backtest import Backtest
from ..models.strategy import Strategy, UserStrategy


def _orm_to_strategy(obj: StrategyORM) -> Strategy:
    return Strategy(
        _id=str(obj.id),
        user_id=str(obj.user_id),
        name=obj.name,
        description=obj.description or "",
        config=obj.config,
        is_active=obj.is_active,
        is_paper=obj.is_paper,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


async def get_strategies_by_user_id(
    db: AsyncSession, user_id: Union[str, uuid.UUID]
) -> List[Strategy]:
    """Get all strategies for a specific user."""
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return []

    result = await db.execute(
        select(StrategyORM)
        .where(StrategyORM.user_id == uid)
        .order_by(StrategyORM.created_at.desc())
    )
    rows = result.scalars().all()
    return [_orm_to_strategy(row) for row in rows]


async def get_strategy_by_id(
    db: AsyncSession, strategy_id: Union[str, uuid.UUID], user_id: Union[str, uuid.UUID]
) -> Optional[Strategy]:
    """Get a strategy by ID (ensuring it belongs to the user)."""
    try:
        sid = uuid.UUID(str(strategy_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(
        select(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
    )
    row = result.scalar_one_or_none()
    return _orm_to_strategy(row) if row else None


async def create_strategy(
    db: AsyncSession, strategy_data: UserStrategy, user_id: Union[str, uuid.UUID]
) -> Strategy:
    """Create a new strategy."""
    uid = uuid.UUID(str(user_id))
    orm_obj = StrategyORM(
        user_id=uid,
        name=strategy_data.name,
        description=strategy_data.description,
        config=strategy_data.config.model_dump(),
        is_active=True,
        is_paper=True,
    )
    db.add(orm_obj)
    await db.commit()
    await db.refresh(orm_obj)
    return _orm_to_strategy(orm_obj)


async def update_strategy(
    db: AsyncSession,
    strategy_id: Union[str, uuid.UUID],
    update_data: UserStrategy,
    user_id: Union[str, uuid.UUID],
) -> Optional[Strategy]:
    """Update an existing strategy."""
    try:
        sid = uuid.UUID(str(strategy_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(
        select(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
    )
    orm_obj = result.scalar_one_or_none()
    if not orm_obj:
        return None

    update_dict = update_data.model_dump(
        exclude_unset=True, exclude={"id", "user_id", "created_at", "updated_at"}
    )
    for k, v in update_dict.items():
        if hasattr(orm_obj, k):
            setattr(orm_obj, k, v)
    orm_obj.updated_at = datetime.now(tz=timezone.utc)

    await db.commit()
    await db.refresh(orm_obj)
    return _orm_to_strategy(orm_obj)


async def delete_strategy(
    db: AsyncSession, strategy_id: Union[str, uuid.UUID], user_id: Union[str, uuid.UUID]
) -> bool:
    """Delete a strategy."""
    try:
        sid = uuid.UUID(str(strategy_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return False

    result = await db.execute(
        delete(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
    )
    await db.commit()
    return (result.rowcount or 0) > 0


async def toggle_strategy_status(
    db: AsyncSession,
    strategy_id: Union[str, uuid.UUID],
    user_id: Union[str, uuid.UUID],
    is_active: bool,
) -> Optional[Strategy]:
    """Toggle strategy active status."""
    try:
        sid = uuid.UUID(str(strategy_id))
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(
        select(StrategyORM).where(StrategyORM.id == sid, StrategyORM.user_id == uid)
    )
    orm_obj = result.scalar_one_or_none()
    if not orm_obj:
        return None

    orm_obj.is_active = is_active
    orm_obj.updated_at = datetime.now(tz=timezone.utc)
    await db.commit()
    await db.refresh(orm_obj)
    return _orm_to_strategy(orm_obj)


async def delete_backtest_results_by_strategy(
    db: AsyncSession, strategy_id: Union[str, uuid.UUID]
) -> bool:
    """Delete all backtest results for a strategy."""
    try:
        sid = uuid.UUID(str(strategy_id))
    except ValueError:
        return False

    result = await db.execute(delete(BacktestORM).where(BacktestORM.strategy_id == sid))
    await db.commit()
    return (result.rowcount or 0) > 0


async def get_default_strategies_from_db(db: AsyncSession) -> List[dict]:
    """Get all default strategies from PostgreSQL."""
    result = await db.execute(select(DefaultStrategyORM))
    rows = result.scalars().all()
    return [
        {
            "_id": str(r.id),
            "id": str(r.id),
            "name": r.template_name,
            "description": r.template_description or "",
            "config": r.yaml_config,
            "created_at": r.created_at,
        }
        for r in rows
    ]


async def get_strategy_by_id_cached(
    db: AsyncSession, strategy_id: str, user_id: str
) -> Optional[Strategy]:
    """Fetch strategy directly from indexed PostgreSQL."""
    return await get_strategy_by_id(db, strategy_id, user_id)
