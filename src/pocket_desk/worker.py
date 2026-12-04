"""Background async worker executing periodic research cycles and Parquet/S3 snapshots."""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import suppress

from pocket_desk.config import get_settings
from pocket_desk.db import build_engine, build_session_factory, create_asyncpg_pool, init_database
from pocket_desk.ledger import export_daily_snapshots
from pocket_desk.orchestrator import run_research_and_trade_cycle

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pocket_desk.worker")


async def run_worker_loop() -> None:
    """Continuously run ingestion, agent cycles, and daily Parquet/S3 snapshot exports."""
    settings = get_settings()
    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    asyncpg_pool = await create_asyncpg_pool(settings)
    await init_database(engine, session_factory, settings)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    cycle_num = 0
    try:
        while not stop_event.is_set():
            cycle_num += 1
            try:
                summary = await run_research_and_trade_cycle(
                    engine=engine,
                    session_factory=session_factory,
                    settings=settings,
                    allow_live_network=True,
                    asyncpg_pool=asyncpg_pool,
                )
                logger.info(
                    "Cycle %s complete: bars=%d, theses=%d, filled=%d, rejected=%d, equity=%.2f",
                    summary.cycle_id,
                    summary.ingestion.bars_upserted,
                    summary.theses_created,
                    summary.orders_filled,
                    summary.orders_rejected,
                    summary.final_equity,
                )
                if cycle_num % 4 == 1:
                    async with session_factory() as session:
                        snap = await export_daily_snapshots(session, settings)
                    logger.info(
                        "Snapshot exported: bars=%d, audit=%d, s3=%s",
                        snap.bars_rows,
                        snap.audit_rows,
                        snap.s3_uris,
                    )
            except Exception as exc:
                logger.exception("Worker cycle failed: %s", exc)

            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=float(settings.worker_interval_seconds)
                )
            except TimeoutError:
                continue
    finally:
        if asyncpg_pool is not None:
            await asyncpg_pool.close()
        await engine.dispose()


def main() -> None:
    asyncio.run(run_worker_loop())


if __name__ == "__main__":
    main()
