"""
WebSocket manager for streaming task logs via PostgreSQL session_events + LISTEN/NOTIFY.
Preserves the exact /ws/task/{task_id}?last_id=0&token=... contract for the React frontend.
"""

import asyncio
import json
import logging
import os
from typing import Dict, Optional, Set

import asyncpg
from fastapi import WebSocket, WebSocketDisconnect
from jose import JWTError, jwt
from sqlalchemy import select

from ..config import get_psycopg_conninfo
from ..database.client import AsyncSessionLocal
from ..database.orm_models import SessionEventORM

logger = logging.getLogger(__name__)


def verify_ws_token(token: str) -> Optional[str]:
    """Verify JWT token from WebSocket query param. Returns user_id or None."""
    secret = os.getenv("JWT_SECRET_KEY")
    if not secret:
        return None
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
        return payload.get("sub")
    except JWTError:
        return None


class WebSocketManager:
    """
    Manages WebSocket connections and fans out PostgreSQL LISTEN/NOTIFY events
    from a single shared asyncpg connection per backend process.
    """

    def __init__(self):
        self._listener_conn: Optional[asyncpg.Connection] = None
        self._subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._listened_channels: Set[str] = set()
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        """Open a shared asyncpg connection for LISTEN/NOTIFY."""
        if self._listener_conn is not None and not self._listener_conn.is_closed():
            return
        self._listener_conn = await asyncpg.connect(get_psycopg_conninfo())

    async def stop(self) -> None:
        """Close the shared asyncpg listener connection."""
        if self._listener_conn is not None and not self._listener_conn.is_closed():
            await self._listener_conn.close()
        self._listener_conn = None
        self._listened_channels.clear()

    def _on_notify(
        self,
        connection: asyncpg.Connection,
        pid: int,
        channel: str,
        payload: str,
    ) -> None:
        # channel format: task_<task_id_with_underscores>
        queues = self._subscribers.get(channel)
        if not queues:
            return
        for q in list(queues):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def _subscribe(self, task_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        channel = f"task_{task_id.replace('-', '_')}"
        async with self._lock:
            self._subscribers.setdefault(channel, set()).add(queue)
            if (
                self._listener_conn is not None
                and not self._listener_conn.is_closed()
                and channel not in self._listened_channels
            ):
                await self._listener_conn.add_listener(channel, self._on_notify)
                self._listened_channels.add(channel)
        return queue

    async def _unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        channel = f"task_{task_id.replace('-', '_')}"
        async with self._lock:
            subs = self._subscribers.get(channel)
            if subs:
                subs.discard(queue)
                if not subs:
                    self._subscribers.pop(channel, None)
                    if (
                        self._listener_conn is not None
                        and not self._listener_conn.is_closed()
                        and channel in self._listened_channels
                    ):
                        try:
                            await self._listener_conn.remove_listener(
                                channel, self._on_notify
                            )
                        except Exception:
                            pass
                        self._listened_channels.discard(channel)

    async def connect(self, websocket: WebSocket, task_id: str, last_id: str = "0"):
        """Accept WebSocket connection with optional token authentication."""
        token = websocket.query_params.get("token")
        if token:
            user_id = verify_ws_token(token)
            if not user_id:
                await websocket.close(code=4001, reason="Invalid token")
                return
        else:
            logger.warning(f"WebSocket connection without token for task={task_id}")

        await self.handle_task_logs(websocket, task_id, last_id=last_id)

    async def handle_task_logs(
        self, websocket: WebSocket, task_id: str, last_id: str = "0"
    ):
        await websocket.accept()
        logger.info(f"WebSocket connected: task={task_id}, last_id={last_id}")

        await self._send_welcome(websocket, task_id)
        queue = await self._subscribe(task_id)

        try:
            since_id = 0
            if last_id not in ("0", "$", ""):
                try:
                    since_id = int(last_id)
                except ValueError:
                    since_id = 0

            if last_id != "$":
                since_id = await self._send_catchup(websocket, task_id, since_id)

            while True:
                try:
                    event_id_str = await asyncio.wait_for(queue.get(), timeout=5.0)
                    try:
                        event_id = int(event_id_str)
                    except ValueError:
                        event_id = None

                    if event_id is not None:
                        async with AsyncSessionLocal() as session:
                            res = await session.execute(
                                select(SessionEventORM).where(
                                    SessionEventORM.id == event_id
                                )
                            )
                            row = res.scalar_one_or_none()
                            if row and row.id > since_id:
                                since_id = row.id
                                await websocket.send_json(
                                    {
                                        "id": str(row.id),
                                        "type": row.event_type,
                                        "data": row.payload,
                                    }
                                )
                except asyncio.TimeoutError:
                    # Send heartbeat / check if client still connected
                    await websocket.send_json({"type": "heartbeat", "data": {}})
        except WebSocketDisconnect:
            logger.info(f"WebSocket disconnected: task={task_id}")
        except Exception as e:
            logger.error(f"WebSocket error for task {task_id}: {e}", exc_info=True)
            try:
                await websocket.close(code=1011, reason=str(e))
            except Exception:
                pass
        finally:
            await self._unsubscribe(task_id, queue)

    async def _send_catchup(
        self, websocket: WebSocket, task_id: str, since_id: int
    ) -> int:
        async with AsyncSessionLocal() as session:
            if since_id == 0:
                # Initial connect: fetch the most recent 500 events, then replay chronologically
                res = await session.execute(
                    select(SessionEventORM)
                    .where(SessionEventORM.task_id == task_id)
                    .order_by(SessionEventORM.id.desc())
                    .limit(500)
                )
                rows = list(reversed(res.scalars().all()))
            else:
                res = await session.execute(
                    select(SessionEventORM)
                    .where(
                        SessionEventORM.task_id == task_id,
                        SessionEventORM.id > since_id,
                    )
                    .order_by(SessionEventORM.id.asc())
                    .limit(500)
                )
                rows = res.scalars().all()
            last_sent = since_id
            for row in rows:
                await websocket.send_json(
                    {
                        "id": str(row.id),
                        "type": row.event_type,
                        "data": row.payload,
                    }
                )
                last_sent = row.id
            return last_sent

    async def _send_welcome(self, websocket: WebSocket, task_id: str):
        """Send welcome message to confirm connection."""
        try:
            welcome = {
                "type": "connection",
                "data": {
                    "message": f"Connected to task stream: {task_id}",
                    "task_id": task_id,
                    "timestamp": asyncio.get_event_loop().time() * 1000,
                },
            }
            await websocket.send_json(welcome)
        except Exception as e:
            logger.error(f"Failed to send welcome message: {e}")


websocket_manager = WebSocketManager()
