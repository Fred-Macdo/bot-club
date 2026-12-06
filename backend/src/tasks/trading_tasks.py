from datetime import datetime, timezone
import logging
import uuid

from sqlalchemy import select, text

from ..database.client import SyncSessionLocal
from ..database.orm_models import (
    DefaultStrategyORM,
    SessionEventORM,
    StrategyORM,
    TradingSessionORM,
    UserConfigORM,
)
from ..models.trading_session import TradingSessionStatus
from ..models.user_config import ConfigEncryption
from ..services.data_retrieval.data_providers import (
    AVAILABLE_CRYPTO_ASSETS,
    AlpacaProvider,
)
from ..services.trading.alpaca_client import AlpacaTradingClient
from ..services.trading.live_strategy_runner import LiveStrategyRunner
from ..utils.asset_classifier import classify_asset_type, is_within_market_hours
from ..worker import app as procrastinate_app

logger = logging.getLogger(__name__)


def publish_to_stream(db_session, task_id: str, event_type: str, data: dict) -> None:
    """Persist event to session_events and emit PostgreSQL pg_notify for WebSockets."""
    try:
        ev = SessionEventORM(
            task_id=str(task_id),
            event_type=event_type,
            payload=data,
        )
        db_session.add(ev)
        db_session.commit()
        db_session.refresh(ev)
        channel = f"task_{str(task_id).replace('-', '_')}"
        db_session.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": channel, "payload": str(ev.id)},
        )
        db_session.commit()
    except Exception as exc:
        logger.debug(f"Failed to publish stream event for task {task_id}: {exc}")


@procrastinate_app.task(
    name="src.tasks.trading_tasks.run_live_strategy",
    queue="live_trading",
)
def run_live_strategy(
    trading_request: dict,
    current_user: dict,
    task_id: str | None = None,
) -> dict:
    """
    Runs a live or paper trading strategy as a Procrastinate worker task.
    Events are persisted in session_events and fanned out via PostgreSQL LISTEN/NOTIFY.
    """
    strategy_id = trading_request["strategy_id"]
    mode = trading_request["mode"]
    data_provider = trading_request["data_provider"].lower()
    initial_capital = trading_request.get("initial_capital")
    extended_hours = trading_request.get("extended_hours", False)
    user_id = str(current_user["id"])
    task_id = task_id or str(uuid.uuid4())
    session_id = None

    with SyncSessionLocal() as db:
        try:
            publish_to_stream(
                db,
                task_id,
                "status",
                {"status": "started", "task_id": task_id, "strategy_id": strategy_id},
            )

            sid = uuid.UUID(strategy_id)
            uid = uuid.UUID(user_id)

            strat_obj = db.execute(
                select(StrategyORM).where(StrategyORM.id == sid)
            ).scalar_one_or_none()
            if strat_obj:
                strategy_config = {
                    "_id": str(strat_obj.id),
                    "name": strat_obj.name,
                    "config": strat_obj.config,
                }
            else:
                def_obj = db.execute(
                    select(DefaultStrategyORM).where(DefaultStrategyORM.id == sid)
                ).scalar_one_or_none()
                if not def_obj:
                    raise ValueError(f"Strategy {strategy_id} not found")
                strategy_config = {
                    "_id": str(def_obj.id),
                    "name": def_obj.template_name,
                    "config": def_obj.yaml_config,
                }

            cfg = db.execute(
                select(UserConfigORM).where(UserConfigORM.user_id == uid)
            ).scalar_one_or_none()
            if not cfg:
                raise ValueError("Alpaca API credentials not configured.")

            if mode == "paper":
                api_key = cfg.alpaca_paper_api_key
                secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_paper_secret_key)
                is_paper = True
            else:
                api_key = cfg.alpaca_live_api_key
                secret_key = ConfigEncryption.decrypt_value(cfg.alpaca_live_secret_key)
                is_paper = False

            if not api_key or not secret_key:
                raise ValueError("Alpaca API credentials not configured.")

            alpaca_trading = AlpacaTradingClient(
                api_key=api_key, secret_key=secret_key, paper=is_paper
            )
            alpaca_data = AlpacaProvider(api_key=api_key, secret_key=secret_key)

            symbols = strategy_config.get("config", {}).get("symbols", [])
            try:
                asset_type = classify_asset_type(symbols)
            except ValueError:
                asset_type = (
                    "crypto"
                    if any(s in AVAILABLE_CRYPTO_ASSETS for s in symbols)
                    else "stock"
                )
            is_crypto = asset_type == "crypto"

            session_row = db.execute(
                select(TradingSessionORM)
                .where(TradingSessionORM.task_id == task_id)
                .order_by(TradingSessionORM.created_at.desc())
            ).scalars().first()

            if not session_row:
                session_row = db.execute(
                    select(TradingSessionORM)
                    .where(
                        TradingSessionORM.strategy_id == sid,
                        TradingSessionORM.user_id == uid,
                        TradingSessionORM.mode == mode,
                    )
                    .order_by(TradingSessionORM.created_at.desc())
                ).scalars().first()

            if (
                session_row
                and (
                    session_row.stop_requested
                    or session_row.status
                    in (TradingSessionStatus.STOPPED, TradingSessionStatus.STOPPING)
                )
            ):
                now = datetime.now(tz=timezone.utc)
                session_row.status = TradingSessionStatus.STOPPED
                session_row.stopped_at = session_row.stopped_at or now
                session_row.updated_at = now
                db.commit()
                return {
                    "status": TradingSessionStatus.STOPPED,
                    "strategy_id": strategy_id,
                    "session_id": str(session_row.session_id),
                }

            if not session_row:
                session_row = TradingSessionORM(
                    user_id=uid,
                    strategy_id=sid,
                    task_id=task_id,
                    mode=mode,
                    asset_type=asset_type,
                    extended_hours=extended_hours,
                    status=TradingSessionStatus.ACTIVE,
                    config={**trading_request, "asset_type": asset_type},
                    strategy_config=strategy_config.get("config", {}),
                    started_at=datetime.now(tz=timezone.utc),
                )
                db.add(session_row)
            else:
                session_row.task_id = task_id
                session_row.status = TradingSessionStatus.ACTIVE
                session_row.stop_requested = False
                session_row.started_at = datetime.now(tz=timezone.utc)
            db.commit()
            db.refresh(session_row)
            session_id = str(session_row.session_id)

            def stream_publisher(event_type, data):
                publish_to_stream(db, task_id, event_type, data)

            runner = LiveStrategyRunner(
                alpaca_client=alpaca_trading,
                data_provider=alpaca_data,
                strategy_config=strategy_config,
                strategy_id=strategy_id,
                user_id=user_id,
                db=db,
                stream_publisher=stream_publisher,
                initial_capital=initial_capital,
                session_id=session_id,
                is_crypto=is_crypto,
                extended_hours=extended_hours,
                mode=mode,
            )

            runner.run()

            if runner._should_stop or runner._is_stop_requested():
                post_status = TradingSessionStatus.STOPPED
            elif runner._exited_market_hours:
                post_status = TradingSessionStatus.SCHEDULED
            else:
                post_status = TradingSessionStatus.COMPLETED
            session_row.status = post_status
            session_row.stopped_at = datetime.now(tz=timezone.utc)
            session_row.updated_at = datetime.now(tz=timezone.utc)
            db.commit()

            return {
                "status": post_status,
                "strategy_id": strategy_id,
                "session_id": session_id,
            }
        except Exception as e:
            logger.error(f"Error in strategy task: {e}", exc_info=True)
            publish_to_stream(db, task_id, "error", {"message": str(e)})
            if session_id:
                s_row = db.execute(
                    select(TradingSessionORM).where(
                        TradingSessionORM.session_id == uuid.UUID(session_id)
                    )
                ).scalar_one_or_none()
                if s_row:
                    s_row.status = TradingSessionStatus.ERROR
                    s_row.error_message = str(e)
                    s_row.stopped_at = datetime.now(tz=timezone.utc)
                    db.commit()
            raise
        finally:
            publish_to_stream(db, task_id, "status", {"status": "stopped"})


@procrastinate_app.periodic(cron="*/5 4-16 * * 1-5")
@procrastinate_app.task(
    name="src.tasks.trading_tasks.dispatch_scheduled_stock_sessions",
    queue="live_trading",
)
def dispatch_scheduled_stock_sessions(timestamp: int) -> None:
    """
    Periodic replacement for RedBeat: scans PostgreSQL for scheduled stock
    trading sessions and defers them when within market hours.
    """
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(TradingSessionORM).where(
                TradingSessionORM.status == "scheduled",
                TradingSessionORM.asset_type == "stock",
                TradingSessionORM.stop_requested.is_(False),
            )
        ).scalars().all()
        for sess in rows:
            if not is_within_market_hours(extended=sess.extended_hours):
                continue
            new_task_id = str(uuid.uuid4())
            sess.task_id = new_task_id
            sess.status = "pending"
            db.commit()
            run_live_strategy.configure(queue=f"{sess.mode}_trading").defer(
                trading_request=sess.config,
                current_user={"id": str(sess.user_id)},
                task_id=new_task_id,
            )
