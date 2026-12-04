"""Run the live local FastAPI + PostgreSQL (pgserver) stack without Docker daemon privilege."""

from __future__ import annotations

import os
from pathlib import Path

import pgserver
import uvicorn

from pocket_desk.api.app import create_app
from pocket_desk.config import Settings


def main() -> None:
    pg_dir = Path(".local_pgdata").resolve()
    pg_dir.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(pg_dir)
    dsn = server.get_uri().replace("postgresql://", "postgresql+asyncpg://", 1)
    os.environ["DATABASE_URL"] = dsn
    settings = Settings(database_url=dsn, environment="local_postgres")
    app = create_app(settings)
    port = int(os.environ.get("PORT", "8010"))
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    finally:
        server.cleanup()


if __name__ == "__main__":
    main()
