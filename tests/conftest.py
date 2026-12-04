"""Shared async database and application test fixtures."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pocket_desk.config import Settings
from pocket_desk.db import build_engine, build_session_factory, init_database


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Return isolated Settings using TEST_DATABASE_URL when provided, else tmp SQLite."""
    db_url = os.environ.get("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    return Settings(
        environment="test",
        database_url=db_url,
        snapshot_dir=tmp_path / "snapshots",
        sec_user_agent="PocketDeskTest/1.0 (test@pocketdesk.dev)",
    )


@pytest.fixture
async def db_bundle(
    test_settings: Settings,
) -> AsyncIterator[tuple[Settings, AsyncEngine, async_sessionmaker[AsyncSession]]]:
    """Initialize a clean schema per test for both SQLite and PostgreSQL CI databases."""
    engine = build_engine(test_settings)
    session_factory = build_session_factory(engine)

    if test_settings.is_postgres:
        async with engine.begin() as conn:
            await conn.execute(
                text("DROP TRIGGER IF EXISTS trg_audit_ledger_immutable ON audit_ledger;")
            )
            await conn.execute(
                text("DROP MATERIALIZED VIEW IF EXISTS mv_rolling_vwap_vol CASCADE;")
            )
            for tbl in (
                "ohlcv_ticks_partitioned",
                "audit_ledger",
                "audit_ledger_head",
                "orders",
                "agent_theses",
                "positions",
                "portfolio_state",
                "sec_catalyst_filings",
                "options_vol_snapshots",
                "ohlcv_bars",
            ):
                await conn.execute(text(f"DROP TABLE IF EXISTS {tbl} CASCADE;"))

    await init_database(engine, session_factory, test_settings)
    try:
        yield test_settings, engine, session_factory
    finally:
        await engine.dispose()
