"""PostgreSQL-specific partitioning, materialized views, and immutability triggers."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from .models import OhlcvBar


def _partition_bounds(reference: datetime) -> list[tuple[str, str, str]]:
    """Return (partition_name, start_iso, end_iso) for current and next month."""
    month_start = reference.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    following_month = (next_month + timedelta(days=32)).replace(day=1)
    return [
        (
            f"ohlcv_ticks_{month_start.strftime('%Y_%m')}",
            month_start.strftime("%Y-%m-%d"),
            next_month.strftime("%Y-%m-%d"),
        ),
        (
            f"ohlcv_ticks_{next_month.strftime('%Y_%m')}",
            next_month.strftime("%Y-%m-%d"),
            following_month.strftime("%Y-%m-%d"),
        ),
    ]


async def ensure_postgres_artifacts(engine: AsyncEngine) -> None:
    """Create partitioned ticks table, rolling VWAP/vol materialized view, and immutable trigger."""
    now = datetime.now(UTC)
    partitions = _partition_bounds(now)

    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS ohlcv_ticks_partitioned (
                    ticker VARCHAR(16) NOT NULL,
                    ts TIMESTAMPTZ NOT NULL,
                    price DOUBLE PRECISION NOT NULL,
                    size DOUBLE PRECISION NOT NULL,
                    source VARCHAR(64) NOT NULL,
                    PRIMARY KEY (ticker, ts)
                ) PARTITION BY RANGE (ts);
                """
            )
        )
        for part_name, start_iso, end_iso in partitions:
            await conn.execute(
                text(
                    f"""
                    CREATE TABLE IF NOT EXISTS {part_name}
                    PARTITION OF ohlcv_ticks_partitioned
                    FOR VALUES FROM ('{start_iso}') TO ('{end_iso}');
                    """
                )
            )
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS ohlcv_ticks_default
                PARTITION OF ohlcv_ticks_partitioned DEFAULT;
                """
            )
        )
        await conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_ticks_part_ticker_ts_desc
                ON ohlcv_ticks_partitioned (ticker, ts DESC);
                """
            )
        )

        # Rolling VWAP and 20-bar annualized realized volatility materialized view
        await conn.execute(
            text(
                """
                CREATE MATERIALIZED VIEW IF NOT EXISTS mv_rolling_vwap_vol AS
                WITH ranked AS (
                    SELECT
                        ticker,
                        ts,
                        close,
                        volume,
                        vwap_bar,
                        LN(
                            NULLIF(close, 0.0)
                            / NULLIF(LAG(close) OVER (PARTITION BY ticker ORDER BY ts), 0.0)
                        ) AS log_ret,
                        ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY ts DESC) AS rn
                    FROM ohlcv_bars
                ),
                recent AS (
                    SELECT * FROM ranked WHERE rn <= 20
                )
                SELECT
                    ticker,
                    MAX(ts) AS latest_ts,
                    (ARRAY_AGG(close ORDER BY rn ASC))[1] AS latest_close,
                    (ARRAY_AGG(volume ORDER BY rn ASC))[1] AS latest_volume,
                    COALESCE(
                        SUM(vwap_bar * volume) / NULLIF(SUM(volume), 0.0),
                        (ARRAY_AGG(close ORDER BY rn ASC))[1]
                    ) AS rolling_vwap_20,
                    COALESCE(
                        STDDEV_SAMP(log_ret) * SQRT(252.0 * 78.0),
                        0.18
                    ) AS realized_vol_annualized,
                    COALESCE(AVG(volume), 0.0) AS mean_volume_20,
                    COALESCE(STDDEV_SAMP(volume), 0.0) AS std_volume_20,
                    CASE
                        WHEN COALESCE(STDDEV_SAMP(volume), 0.0) > 1e-9
                        THEN (
                            (ARRAY_AGG(volume ORDER BY rn ASC))[1] - AVG(volume)
                        ) / STDDEV_SAMP(volume)
                        ELSE 0.0
                    END AS volume_zscore_20,
                    COUNT(*) AS bar_count
                FROM recent
                GROUP BY ticker
                WITH DATA;
                """
            )
        )
        await conn.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS ix_mv_rolling_vwap_vol_ticker
                ON mv_rolling_vwap_vol (ticker);
                """
            )
        )

        # Enforce database-level append-only immutability on audit_ledger
        await conn.execute(
            text(
                """
                CREATE OR REPLACE FUNCTION prevent_audit_ledger_mutation()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'audit_ledger is append-only immutable (seq=%)', OLD.seq;
                END;
                $$ LANGUAGE plpgsql;
                """
            )
        )
        await conn.execute(
            text("DROP TRIGGER IF EXISTS trg_audit_ledger_immutable ON audit_ledger;")
        )
        await conn.execute(
            text(
                """
                CREATE TRIGGER trg_audit_ledger_immutable
                BEFORE UPDATE OR DELETE ON audit_ledger
                FOR EACH ROW
                EXECUTE FUNCTION prevent_audit_ledger_mutation();
                """
            )
        )


async def refresh_rolling_metrics_view(engine: AsyncEngine) -> None:
    """Refresh mv_rolling_vwap_vol concurrently outside an open transaction block."""
    if engine.dialect.name != "postgresql":
        return
    async with engine.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit_conn.execute(
            text("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_rolling_vwap_vol;")
        )


async def query_rolling_metrics(
    session: AsyncSession, ticker: str | None = None
) -> dict[str, dict[str, Any]]:
    """Read rolling VWAP, RV, and volume Z-score from PG view or SQLite."""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "sqlite"
    if dialect_name == "postgresql":
        sql = "SELECT * FROM mv_rolling_vwap_vol"
        params: dict[str, Any] = {}
        if ticker:
            sql += " WHERE ticker = :ticker"
            params["ticker"] = ticker
        rows = (await session.execute(text(sql), params)).mappings().all()
        return {
            str(r["ticker"]): {
                "ticker": str(r["ticker"]),
                "latest_ts": r["latest_ts"],
                "latest_close": float(r["latest_close"]),
                "latest_volume": float(r["latest_volume"]),
                "rolling_vwap_20": float(r["rolling_vwap_20"]),
                "realized_vol_annualized": float(r["realized_vol_annualized"]),
                "mean_volume_20": float(r["mean_volume_20"]),
                "std_volume_20": float(r["std_volume_20"]),
                "volume_zscore_20": float(r["volume_zscore_20"]),
                "bar_count": int(r["bar_count"]),
                "source": "pg_materialized_view",
            }
            for r in rows
        }

    # Portable SQLite fallback computing identical rolling 20-bar metrics
    stmt = select(OhlcvBar).order_by(OhlcvBar.ticker.asc(), desc(OhlcvBar.ts))
    if ticker:
        stmt = stmt.where(OhlcvBar.ticker == ticker)
    bars = (await session.execute(stmt)).scalars().all()
    grouped: dict[str, list[OhlcvBar]] = {}
    for bar in bars:
        bucket = grouped.setdefault(bar.ticker, [])
        if len(bucket) < 20:
            bucket.append(bar)

    result: dict[str, dict[str, Any]] = {}
    for sym, recent_desc in grouped.items():
        ordered = list(reversed(recent_desc))
        closes = [b.close for b in ordered]
        vols = [b.volume for b in ordered]
        vwaps = [b.vwap_bar for b in ordered]
        vol_sum = sum(vols)
        rolling_vwap = (
            sum(v * w for v, w in zip(vols, vwaps, strict=True)) / vol_sum
            if vol_sum > 0
            else closes[-1]
        )
        log_rets = [
            math.log(closes[i] / closes[i - 1])
            for i in range(1, len(closes))
            if closes[i] > 0 and closes[i - 1] > 0
        ]
        if len(log_rets) >= 2:
            mean_r = sum(log_rets) / len(log_rets)
            var_r = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
            realized_vol = math.sqrt(max(var_r, 0.0)) * math.sqrt(252.0 * 78.0)
        else:
            realized_vol = 0.18
        mean_v = sum(vols) / len(vols)
        if len(vols) >= 2:
            var_v = sum((v - mean_v) ** 2 for v in vols) / (len(vols) - 1)
            std_v = math.sqrt(max(var_v, 0.0))
        else:
            std_v = 0.0
        vol_z = ((vols[-1] - mean_v) / std_v) if std_v > 1e-9 else 0.0
        result[sym] = {
            "ticker": sym,
            "latest_ts": ordered[-1].ts,
            "latest_close": float(closes[-1]),
            "latest_volume": float(vols[-1]),
            "rolling_vwap_20": float(rolling_vwap),
            "realized_vol_annualized": float(realized_vol),
            "mean_volume_20": float(mean_v),
            "std_volume_20": float(std_v),
            "volume_zscore_20": float(vol_z),
            "bar_count": len(ordered),
            "source": "sqlite_rolling_query",
        }
    return result
