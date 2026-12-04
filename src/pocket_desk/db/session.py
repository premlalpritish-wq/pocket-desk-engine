"""Async SQLAlchemy engine + asyncpg connection pooling setup."""

from __future__ import annotations

from typing import Any

import asyncpg
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from pocket_desk.config import Settings

from .models import AuditLedgerHead, Base, PortfolioState
from .postgres_ddl import ensure_postgres_artifacts

GENESIS_ENTRY_SHA256 = "0" * 64


def build_engine(settings: Settings) -> AsyncEngine:
    """Create an async SQLAlchemy engine with asyncpg queue pooling for PostgreSQL."""
    if settings.is_postgres:
        return create_async_engine(
            settings.database_url,
            poolclass=AsyncAdaptedQueuePool,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout,
            pool_pre_ping=True,
            echo=False,
        )
    return create_async_engine(
        settings.database_url,
        connect_args={"check_same_thread": False},
        echo=False,
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the shared engine."""
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def create_asyncpg_pool(settings: Settings) -> asyncpg.Pool[Any] | None:
    """Create a direct asyncpg connection pool when running against PostgreSQL."""
    if not settings.is_postgres:
        return None
    return await asyncpg.create_pool(
        dsn=settings.asyncpg_dsn,
        min_size=2,
        max_size=settings.db_pool_size,
        command_timeout=30.0,
    )


async def init_database(
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    """Create tables, seed singleton head/portfolio rows, and install PostgreSQL DDL."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    if settings.is_postgres:
        await ensure_postgres_artifacts(engine)

    async with session_factory() as session:
        async with session.begin():
            head = (
                await session.execute(
                    select(AuditLedgerHead).where(AuditLedgerHead.ledger_id == "main")
                )
            ).scalar_one_or_none()
            if head is None:
                session.add(
                    AuditLedgerHead(
                        ledger_id="main",
                        last_seq=0,
                        last_entry_sha256=GENESIS_ENTRY_SHA256,
                    )
                )

            portfolio = (
                await session.execute(
                    select(PortfolioState).where(PortfolioState.account_id == "primary")
                )
            ).scalar_one_or_none()
            if portfolio is None:
                session.add(
                    PortfolioState(
                        account_id="primary",
                        initial_capital=settings.initial_capital,
                        cash=settings.initial_capital,
                        total_equity=settings.initial_capital,
                        peak_equity=settings.initial_capital,
                        realized_pnl=0.0,
                        unrealized_pnl=0.0,
                        circuit_breaker_tripped=False,
                        circuit_breaker_reason="",
                    )
                )
