# Bot Club - Algorithmic Trading Platform

A full-stack algorithmic trading platform built with **FastAPI**, **React**, **PostgreSQL**, **Procrastinate**, and **Docker** that enables users to build, backtest, and deploy live/paper trading strategies with real-time market data and WebSocket streaming.

## 🚀 Features

### Authentication & User Management
- Secure JWT-based authentication (OAuth2 password flow)
- User registration, login, and profile management
- Encrypted Alpaca API key storage (`Fernet` / `CONFIG_ENCRYPTION_KEY`) for paper and live accounts

### Trading Strategy Development
- Interactive visual strategy builder with YAML import/export and default templates
- Technical indicator calculations powered by Polars
- Multi-asset support (Crypto 24/7 and US Equities with regular/extended market hours scheduling)
- Risk management (risk-based, ATR-based, percentage, fixed position sizing, stop-loss, take-profit, and DCA)

### Enhanced Backtesting
- Asynchronous backtesting engine executed via Procrastinate worker queues
- Real-time backtest progress and log streaming over WebSockets
- Comprehensive performance metrics (Sharpe ratio, max drawdown, win rate, equity curve, completed trades)

### Live & Paper Trading Engine
- Unified `LiveStrategyRunner` executing against the Alpaca Trading & Market Data APIs
- Cooperative stop/shutdown via PostgreSQL `stop_requested` flag and automatic stale-session recovery
- Persistent portfolio state (`strategy_portfolios`, `position_lots`, `completed_trades`, `equity_curve`) with crash recovery and broker position reconciliation
- Periodic Procrastinate cron dispatcher (`dispatch_scheduled_stock_sessions`) for market-hours stock strategies
- Real-time WebSocket updates (`/ws/task/{task_id}`) backed by PostgreSQL `session_events` and `LISTEN`/`NOTIFY`

## 🏗️ Project Structure

```
app/
├── backend/                     # FastAPI backend & Procrastinate worker
│   ├── src/
│   │   ├── main.py              # FastAPI application entry point & WebSocket endpoint
│   │   ├── worker.py            # Procrastinate worker app configuration
│   │   ├── config.py            # Environment & PostgreSQL connection config
│   │   ├── dependencies.py      # Auth & async DB session dependencies
│   │   ├── database/
│   │   │   ├── client.py        # Async & sync SQLAlchemy engines/sessions
│   │   │   └── orm_models.py    # PostgreSQL ORM models (13 app tables)
│   │   ├── models/              # Pydantic schemas (user, strategy, backtest, trading_session, portfolio)
│   │   ├── crud/                # Database access helpers
│   │   ├── routes/              # FastAPI routers (auth, user, user_config, strategy, backtest, trading)
│   │   ├── services/
│   │   │   ├── backtest/        # BacktestRunner engine
│   │   │   ├── data_retrieval/  # Alpaca, Polygon, and Yahoo Finance data providers
│   │   │   └── trading/         # AlpacaTradingClient & LiveStrategyRunner
│   │   ├── tasks/               # Procrastinate background tasks & periodic dispatchers
│   │   └── utils/               # Indicators, condition checker, portfolio persistence, WebSocket manager
│   ├── requirements.txt
│   └── Dockerfile
├── frontend/                    # React 18 + Material-UI frontend
│   ├── src/
│   │   ├── api/                 # API client & endpoint wrappers (Client.js)
│   │   ├── components/          # Auth, dashboard, strategy builder, backtest, trading UI
│   │   ├── context/             # AuthContext, StrategyContext, AlpacaContext, DeployedStrategyContext
│   │   └── utils/               # API/WebSocket URL helpers
│   ├── package.json
│   ├── Dockerfile
│   └── Dockerfile.prod
├── nginx/                       # Reverse proxy & TLS config templates
├── certbot/                     # Let's Encrypt initialization scripts
├── terraform/                   # AWS EC2/infrastructure IaC
├── docker-compose.yml           # Local development stack (backend, worker, frontend, postgres)
└── docker-compose.prod.yml      # Production stack with Nginx & Certbot
```

## 🛠️ Technology Stack

### Backend & Worker
- **FastAPI** + **Uvicorn**: Async REST API and WebSocket server
- **Procrastinate**: PostgreSQL-backed background task queue (`live_trading`, `paper_trading`, `backtesting`) and periodic cron scheduler
- **SQLAlchemy 2.0** (`asyncpg` + `psycopg`): Async API queries and sync worker persistence
- **Polars**: High-performance DataFrame engine for OHLCV data and technical indicators
- **Alpaca / Polygon / yFinance**: Market data and order execution
- **Pydantic & PyJWT**: Request/response validation and JWT authentication

### Frontend
- **React 18** + **Material-UI (MUI)** + **MUI X DataGrid**
- **React Router v6**: Protected routing and navigation
- **Context API**: `AuthContext`, `StrategyContext`, `AlpacaContext`, and `DeployedStrategyContext` (dual paper/live state + WebSocket streaming)

### Database & Messaging
- **PostgreSQL 16**: Single source of truth for application data, job queues, and real-time event streaming (`session_events` + `LISTEN`/`NOTIFY`)

## 🚀 Getting Started

### Prerequisites
- **Docker & Docker Compose** (recommended)
- Or locally: **Python 3.11+**, **Node.js 18+**, and **PostgreSQL 16**

### Running with Docker Compose (Recommended)

```bash
# Build and start all services (backend, worker, frontend, postgres)
docker compose up --build

# Or run in detached mode
docker compose up -d --build
```

Services will be available at:
- **Frontend**: http://localhost:3000
- **Backend API**: http://localhost:8000
- **API Documentation (Swagger)**: http://localhost:8000/docs
- **PostgreSQL**: `localhost:5432`

### Environment Variables

#### Backend (`backend/.env`)
```env
DATABASE_URL=postgresql://postgres:postgres@postgres:5432/bot_club_db
JWT_SECRET_KEY=your-super-secret-jwt-key
CONFIG_ENCRYPTION_KEY=your-fernet-encryption-key
ENVIRONMENT=development
```

#### Frontend (`frontend/.env.local`)
```env
REACT_APP_API_URL=http://localhost:8000
```

## 📚 Key API & WebSocket Endpoints

### Authentication & User
- `POST /api/auth/register` - Register a new user
- `POST /api/auth/token` - Login and obtain JWT access token
- `GET /api/user/me` - Get current user profile
- `GET /api/user-config/` / `PUT /api/user-config/` - Manage encrypted Alpaca API keys

### Strategies & Backtesting
- `GET /api/strategy/user_strategies` - List user strategies
- `GET /api/strategy/default` - List default strategy templates
- `POST /api/strategy/` / `PUT /api/strategy/{id}` / `DELETE /api/strategy/{id}` - Strategy CRUD
- `POST /api/backtest/run` - Queue a backtest job on Procrastinate
- `GET /api/backtest/{backtest_id}` - Fetch backtest results and trades

### Live & Paper Trading
- `POST /api/trading/run` - Deploy a paper or live strategy (auto-recovers stale `stopping` sessions)
- `POST /api/trading/stop` - Cooperatively stop a running/pending/scheduled strategy via `stop_requested`
- `GET /api/trading/active` - List active, pending, and scheduled sessions with health status
- `GET /api/trading/session/{strategy_id}` - Fetch session details and saved portfolio state
- `WS /ws/task/{task_id}` - Real-time logs, positions, equity curve, and portfolio snapshots

## 📊 PostgreSQL Schema

- `users` & `user_configs`: User accounts and encrypted broker credentials
- `strategies` & `default_strategies`: User-created and template trading strategies
- `backtests` & `backtest_trades`: Backtest metadata, metrics, and simulated trades
- `trading_sessions`: Deployment lifecycle (`pending`, `active`, `stopping`, `stopped`, `scheduled`, `completed`, `error`), `stop_requested` flag, and heartbeat/iteration tracking
- `strategy_portfolios`, `position_lots`, `completed_trades`, `portfolio_snapshots`, `equity_curve`: Full live/paper portfolio state and trade history
- `session_events`: Persisted WebSocket event log with `pg_notify` fan-out
- `procrastinate_*`: Procrastinate job queue, worker, and periodic schedule tables

## 🔒 Security Features

- **JWT Authentication**: Stateless bearer-token authentication for REST and WebSocket connections
- **Credential Encryption**: Alpaca API keys encrypted at rest with Fernet (`CONFIG_ENCRYPTION_KEY`)
- **Password Hashing**: PBKDF2-SHA256 password hashing
- **CORS & Input Validation**: Strict Pydantic schemas and environment-configured CORS origins

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add some amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## 📝 License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.