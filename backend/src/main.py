import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning, module="pydantic")

from dotenv import load_dotenv  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

# Load environment variables from .env file
# This looks for .env in the backend directory (parent of src)
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

from fastapi import FastAPI, WebSocket  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402

from .routes import auth, user, user_config, strategy, backtest_routes, trading_routes  # noqa: E402
from .database.client import AsyncSessionLocal, check_db_health, close_db, init_db  # noqa: E402
from .utils.websocket_manager import websocket_manager  # noqa: E402
from .services.default_strategies import initialize_default_strategies  # noqa: E402
from .worker import app as procrastinate_app  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Handle application startup and shutdown events.
    """
    print("Starting up application...")

    await init_db()
    print("PostgreSQL tables initialized")

    try:
        await websocket_manager.start()
        print("PostgreSQL LISTEN/NOTIFY WebSocket bridge started")
    except Exception as e:
        print(f"Warning: Could not start WebSocket LISTEN bridge: {e}")

    try:
        async with AsyncSessionLocal() as db:
            await initialize_default_strategies(db)
        print("Default strategies initialized successfully")
    except Exception as e:
        print(f"Error initializing default strategies: {e}")

    async with procrastinate_app.open_async():
        print("Procrastinate app opened")
        yield

    print("Shutting down application...")
    try:
        await websocket_manager.stop()
    except Exception as e:
        print(f"Error stopping WebSocket LISTEN bridge: {e}")

    await close_db()


# Create FastAPI app with lifespan events
app = FastAPI(
    title="Bot Club API",
    description="Algorithmic Trading Platform API",
    version="1.0.0",
    lifespan=lifespan,
)
# --- CORS Middleware Configuration ---
origins = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
    if o.strip()
]

allowed_methods = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]
allowed_headers = [
    "Authorization",
    "Content-Type",
    "Accept",
    "Origin",
    "X-Requested-With",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=allowed_methods,
    allow_headers=allowed_headers,
    expose_headers=["Content-Length", "X-Request-Id"],
)
# Include routers
app.include_router(auth.router, prefix="/api/auth", tags=["authentication"])
app.include_router(user.router, prefix="/api/users", tags=["users"])
app.include_router(user_config.router, prefix="/api/user-config", tags=["user-config"])
app.include_router(strategy.router, prefix="/api/strategy", tags=["strategies"])
app.include_router(backtest_routes.router, prefix="/api/backtest", tags=["backtests"])
app.include_router(trading_routes.router, prefix="/api/trading", tags=["trading"])


@app.websocket("/ws/task/{task_id}")
async def websocket_endpoint(websocket: WebSocket, task_id: str):
    last_id = websocket.query_params.get("last_id", "0")
    await websocket_manager.connect(websocket, task_id, last_id=last_id)


@app.get("/")
async def root():
    return {"message": "Trading Bot API", "status": "running"}


@app.get("/health")
async def health_check():
    """Health check endpoint for container monitoring"""
    health = {"status": "healthy"}

    try:
        await check_db_health()
        health["database"] = "connected"
    except Exception as e:
        health["status"] = "unhealthy"
        health["database"] = f"disconnected: {str(e)}"

    return health
