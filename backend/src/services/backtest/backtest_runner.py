from datetime import date, datetime, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...database.orm_models import BacktestORM, DefaultStrategyORM, StrategyORM, UserConfigORM
from ...models.strategy import Strategy
from ...models.user_config import ConfigEncryption
from ...tasks.backtest_task import run_backtest_task

logger = logging.getLogger(__name__)


class BacktestRunner:
    """Orchestrates backtest execution via PostgreSQL + Procrastinate."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def run_backtest(
        self,
        user_id: str,
        strategy_id: str,
        initial_capital: float,
        start_date: str,
        end_date: str,
        data_provider: str = "alpaca",
        timeframe: str = "1d",
    ) -> Dict[str, Any]:
        try:
            uid = uuid.UUID(str(user_id))
            sid = uuid.UUID(str(strategy_id))

            cfg_res = await self.db.execute(
                select(UserConfigORM).where(UserConfigORM.user_id == uid)
            )
            user_config = cfg_res.scalar_one_or_none()
            if not user_config:
                raise ValueError("User configuration not found")

            strat_res = await self.db.execute(
                select(StrategyORM).where(StrategyORM.id == sid)
            )
            strategy_obj = strat_res.scalar_one_or_none()
            strategy_name = strategy_obj.name if strategy_obj else None
            strategy_config = strategy_obj.config if strategy_obj else None

            if not strategy_obj:
                def_res = await self.db.execute(
                    select(DefaultStrategyORM).where(DefaultStrategyORM.id == sid)
                )
                default_obj = def_res.scalar_one_or_none()
                if not default_obj:
                    raise ValueError("Strategy not found")
                strategy_name = default_obj.template_name
                strategy_config = default_obj.yaml_config

            backtest_id = uuid.uuid4()
            parsed_start = (
                date.fromisoformat(start_date)
                if isinstance(start_date, str)
                else start_date
            )
            parsed_end = (
                date.fromisoformat(end_date)
                if isinstance(end_date, str)
                else end_date
            )

            bt_row = BacktestORM(
                backtest_id=backtest_id,
                user_id=uid,
                strategy_id=sid,
                strategy_name=strategy_name,
                status="pending",
                progress=0,
                initial_capital=Decimal(str(initial_capital)),
                timeframe=timeframe,
                start_date=parsed_start,
                end_date=parsed_end,
                data_provider=data_provider,
                symbols=strategy_config.get("symbols", []),
                strategy_config=strategy_config,
            )
            self.db.add(bt_row)
            await self.db.commit()

            alpaca_api_key = (
                user_config.alpaca_live_api_key or user_config.alpaca_paper_api_key
                if user_config
                else None
            )
            alpaca_secret_enc = (
                user_config.alpaca_live_secret_key or user_config.alpaca_paper_secret_key
                if user_config
                else None
            )

            task_payload = {
                "backtest_id": str(backtest_id),
                "user_id": str(uid),
                "strategy_id": str(sid),
                "strategy_name": strategy_name,
                "strategy_config": strategy_config,
                "initial_capital": initial_capital,
                "start_date": parsed_start.isoformat(),
                "end_date": parsed_end.isoformat(),
                "data_provider": data_provider,
                "timeframe": timeframe,
                "encrypted_keys": {
                    "alpaca_live_api_key": alpaca_api_key,
                    "alpaca_live_secret_key": ConfigEncryption.decrypt_value(
                        alpaca_secret_enc
                    )
                    if alpaca_secret_enc
                    else "",
                    "polygon_secret_key": ConfigEncryption.decrypt_value(
                        user_config.polygon_api_key
                    )
                    if user_config and user_config.polygon_api_key
                    else "",
                },
            }

            job_id = await run_backtest_task.defer_async(payload=task_payload)

            return {
                "backtest_id": str(backtest_id),
                "task_id": str(job_id),
                "status": "pending",
                "message": "Backtest queued successfully",
            }
        except Exception as e:
            logger.error(f"Failed to start backtest: {e}")
            raise

    async def _get_strategy(self, strategy_id: str) -> Optional[Strategy]:
        try:
            sid = uuid.UUID(str(strategy_id))
            res = await self.db.execute(select(StrategyORM).where(StrategyORM.id == sid))
            obj = res.scalar_one_or_none()
            if obj:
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
        except Exception:
            pass
        return None

        # Fallback to default strategies
        strategy_doc = await self.db["default_strategies"].find_one(
            {"_id": ObjectId(strategy_id)}
        )
        if strategy_doc:
            return Strategy(**strategy_doc)
        return None

    async def _get_user_credentials(self, user_id: str) -> Optional[UserConfigInDB]:
        """Fetch user's encrypted API credentials from DB"""
        user_config_doc = await self.db["user_configs"].find_one({"user_id": user_id})
        if not user_config_doc:
            return None
        user_config = UserConfigInDB.from_mongo(user_config_doc)
        logger.debug(f"Fetched user config for user_id: {user_id}")
        return user_config

    async def _create_backtest_record(
        self,
        user_id: str,
        strategy_id: str,
        initial_capital: float,
        start_date: str,
        end_date: str,
        data_provider: str,
        timeframe: str,
    ) -> ObjectId:
        """Create initial backtest record in database"""
        backtest_doc = {
            "_id": ObjectId(),
            "user_id": ObjectId(user_id),
            "strategy_id": ObjectId(strategy_id),
            "initial_capital": initial_capital,
            "start_date": start_date,
            "end_date": end_date,
            "data_provider": data_provider,
            "timeframe": timeframe,
            "status": BacktestStatus.PENDING.value,
            "created_at": datetime.now(tz=timezone.utc),
            "updated_at": datetime.now(tz=timezone.utc),
            "task_id": None,
            "result": None,
            "error": None,
        }

        await self.db["backtests"].insert_one(backtest_doc)
        return backtest_doc["_id"]

    async def _update_backtest_task_id(self, backtest_id: ObjectId, task_id: str):
        """Update backtest record with Celery task ID"""
        await self.db["backtests"].update_one(
            {"_id": backtest_id},
            {"$set": {"task_id": task_id, "status": BacktestStatus.RUNNING.value}},
        )
