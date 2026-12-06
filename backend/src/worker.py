from __future__ import annotations

import os
from pathlib import Path

import procrastinate
from dotenv import load_dotenv

from .config import get_psycopg_conninfo

env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(
        conninfo=get_psycopg_conninfo(),
    ),
    import_paths=[
        "src.tasks.backtest_task",
        "src.tasks.trading_tasks",
    ],
)
