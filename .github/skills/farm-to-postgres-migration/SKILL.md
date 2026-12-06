---
name: farm-to-postgres-migration
description: 'Migrate a Python FastAPI + React + MongoDB + Redis/Celery (FARM) stack to FastAPI + React + PostgreSQL without MongoDB or Redis. Use when eliminating MongoDB (motor/pymongo), replacing Celery/RedBeat/Flower with Procrastinate, replacing Redis Streams with PostgreSQL LISTEN/NOTIFY, or consolidating distributed locks and caching into PostgreSQL.'
argument-hint: 'Optional target scope or specific subsystem (e.g., database, tasks, websockets)'
---

# FARM Stack to PostgreSQL Migration

Eliminate MongoDB and Redis from a FastAPI + React application by consolidating persistence, background jobs, cron scheduling, real-time streaming, and distributed locks into PostgreSQL.

## When to Use
- Migrating a FastAPI backend from `pymongo` / `motor` (FARM stack) to PostgreSQL (`SQLAlchemy 2.0` + `asyncpg` + `psycopg`).
- Removing Redis, Celery, RedBeat, and Flower in favor of PostgreSQL-native queuing (`Procrastinate`) and `LISTEN/NOTIFY`.
- Consolidating document collections, streams, and locks into a single relational database without breaking React frontend contracts.

## Architecture Mapping

| Legacy Component | PostgreSQL Replacement | Notes |
|---|---|---|
| `pymongo` / `motor` + `ObjectId` | `SQLAlchemy 2.0` (`asyncpg` API + `psycopg` v3 workers) + `UUID` | Use `NUMERIC(18, 8)` for financial amounts; `JSONB` for dynamic configs. |
| Celery + Redis broker | `Procrastinate` (`procrastinate[psycopg]`) | Uses `SELECT ... FOR UPDATE SKIP LOCKED` and `LISTEN/NOTIFY`. |
| RedBeat dynamic cron | Static `@app.periodic` dispatcher + DB status | Query `status = 'scheduled'` rows instead of mutating broker schedules. |
| `SIGKILL` task revocation | Cooperative `stop_requested` DB flag | Worker polls flag on loop sleep tick and exits cleanly. |
| Redis Streams (`XADD`/`XREAD`) | `session_events` table + `pg_notify` | Preserves `last_id` catch-up + real-time WebSocket push via shared `asyncpg` listener. |
| Redis `SET NX` locks | Partial `UNIQUE` index on active rows | E.g. `UNIQUE (user_id, mode) WHERE status IN ('pending', 'active', 'stopping')`. |
| Redis TTL cache | `cachetools.TTLCache` (read-only/ephemeral) | Query mutable user state directly from indexed Postgres tables. |

## Step-by-Step Procedure

### 1. Audit All MongoDB & Redis Touchpoints
Run parallel read-only searches before editing:
1. **MongoDB audit**: Locate all `pymongo`/`motor` imports, `ObjectId` usages, collection names, aggregation pipelines, and startup index definitions.
2. **Redis/Celery audit**: Locate all `redis` keys, `XADD`/`XREAD` streams, `SET NX` locks, Celery tasks, RedBeat schedule entries, and WebSocket bridges.
3. **Infra/Config audit**: Check `docker-compose*.yml`, `Dockerfile`, `requirements.txt`, `config.py`, `dependencies.py`, and `main.py` lifespan hooks.

### 2. Design & Create the PostgreSQL Layer
1. Update `requirements.txt`: remove `pymongo`, `motor`, `redis`, `celery`, `celery-redbeat`, `flower`; add `sqlalchemy[asyncio]>=2.0`, `asyncpg`, `psycopg[binary]`, `alembic`, `procrastinate[psycopg]`, `cachetools`.
2. Create `database/session.py` (or `client.py`) with:
   - Async engine (`postgresql+asyncpg://`) and `async_sessionmaker` for FastAPI routes.
   - Sync engine (`postgresql+psycopg://`) and `sessionmaker` for background workers.
   - `Base(DeclarativeBase)` and `get_db()` async dependency.
3. Define SQLAlchemy ORM models in `models/orm.py` mapping every legacy collection, using `UUID(as_uuid=True)` primary keys, foreign keys with `ON DELETE CASCADE`, `NUMERIC(18, 8)` for prices/quantities, and `JSONB` for nested configs.
4. Add partial unique indexes for concurrency locks (e.g., one active/pending/stopping session per `(user_id, mode)`).

### 3. Migrate CRUD, Dependencies, and Routes
1. Replace `PyObjectId` / `ObjectId` helpers with `uuid.UUID` (preserving string serialization in Pydantic response schemas so React frontend types remain unchanged).
2. Rewrite `crud/` functions as `async def` taking `AsyncSession`, replacing Mongo `$lookup`/`$or` aggregations with SQLAlchemy `select()`, `joinedload()`, and `or_()`.
3. Update `dependencies.py` (`get_db`, `get_current_user_from_token`) and `main.py` lifespan (initialize Postgres tables/listener instead of Mongo/Redis).
4. Update all FastAPI routes to `await` async CRUD/SQLAlchemy calls and remove `ThreadPoolExecutor` wrappers (`db_executor.py`).

### 4. Replace Celery, RedBeat, and Redis Streams
1. Create a `Procrastinate` app (`worker.py`) using the Postgres connection string (`postgresql://...`) and queues (`live_trading`, `paper_trading`, `backtesting`).
2. Convert Celery `@celery_app.task` functions to Procrastinate `@app.task` functions.
3. Replace `RedBeatSchedulerEntry` with a `@app.periodic` sweep task that checks `trading_sessions` where `status = 'scheduled'` and defers execution during market hours.
4. Replace `celery_app.control.revoke(..., signal='SIGKILL')` with setting `stop_requested = True` in `trading_sessions`, checked inside the runner's sleep loop.
5. Replace Redis Streams with:
   - `session_events` table (`id BIGSERIAL`, `task_id UUID`, `event_type`, `payload JSONB`, `created_at`).
   - Helper that inserts into `session_events` and calls `SELECT pg_notify('task_' || :task_id, :event_id::text)`.
   - Shared `asyncpg` `LISTEN` connection in FastAPI `websocket_manager.py` dispatching to per-client `asyncio.Queue`s while supporting `last_id` SQL catch-up.
6. Replace `cache_utils.py` with `cachetools.TTLCache` for static/ephemeral data only.

### 5. Update Infrastructure & Verify
1. Update `docker-compose.yml` and `docker-compose.prod.yml`: remove `mongo`, `redis`, `celery_beat`, `flower`; add `postgres` service with healthcheck; update worker command to `procrastinate --app=src.worker.app worker`.
2. Run syntax/type/diagnostic checks across all modified Python files.
3. Verify no leftover imports of `pymongo`, `motor`, `bson`, `redis`, `celery`, or `redbeat` remain in `backend/src/`.

## Quality Checklist
- [ ] Zero `pymongo`, `motor`, `bson`, `redis`, `celery`, or `redbeat` imports remain in `backend/src/`.
- [ ] All REST endpoint paths, Pydantic response shapes, and `/ws/task/{task_id}` WebSocket JSON frames remain backward-compatible with the React frontend.
- [ ] Financial columns use `NUMERIC(18, 8)` / `Decimal`, not `FLOAT`.
- [ ] Concurrency lock enforced via Postgres partial unique index, not in-memory state.
- [ ] `docker-compose.yml` includes `postgres` healthcheck and updated worker entrypoint.
