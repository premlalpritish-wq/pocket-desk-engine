"""Parquet and JSONL audit-log snapshot exporter with optional AWS S3 upload."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import asc, select
from sqlalchemy.ext.asyncio import AsyncSession

from pocket_desk.config import Settings
from pocket_desk.db.models import AuditLedgerEntry, OhlcvBar


@dataclass(frozen=True)
class SnapshotExportResult:
    """Result metadata from exporting daily Parquet and audit JSONL snapshots."""

    bars_parquet_path: str
    audit_parquet_path: str
    audit_jsonl_path: str
    bars_rows: int
    audit_rows: int
    s3_uris: list[str]


def _upload_file_to_s3(local_path: Path, bucket: str, key: str, region: str) -> str:
    client = boto3.client("s3", region_name=region)
    client.upload_file(str(local_path), bucket, key)
    return f"s3://{bucket}/{key}"


async def export_daily_snapshots(
    session: AsyncSession,
    settings: Settings,
) -> SnapshotExportResult:
    """Export OHLCV bars and immutable audit ledger to Parquet + JSONL (and S3 if configured)."""
    date_tag = datetime.now(UTC).strftime("%Y-%m-%d")
    out_dir = settings.snapshot_dir / date_tag
    out_dir.mkdir(parents=True, exist_ok=True)

    bars = (
        (await session.execute(select(OhlcvBar).order_by(OhlcvBar.ticker.asc(), asc(OhlcvBar.ts))))
        .scalars()
        .all()
    )
    bars_records: list[dict[str, Any]] = [
        {
            "ticker": b.ticker,
            "interval": b.interval,
            "ts_iso": b.ts.isoformat(),
            "open": float(b.open),
            "high": float(b.high),
            "low": float(b.low),
            "close": float(b.close),
            "volume": float(b.volume),
            "vwap_bar": float(b.vwap_bar),
            "source_provider": b.source_provider,
        }
        for b in bars
    ]

    bars_parquet = out_dir / "ohlcv_bars.parquet"
    if bars_records:
        bars_table = pa.Table.from_pylist(bars_records)
    else:
        bars_table = pa.table(
            {
                "ticker": pa.array([], type=pa.string()),
                "interval": pa.array([], type=pa.string()),
                "ts_iso": pa.array([], type=pa.string()),
                "open": pa.array([], type=pa.float64()),
                "high": pa.array([], type=pa.float64()),
                "low": pa.array([], type=pa.float64()),
                "close": pa.array([], type=pa.float64()),
                "volume": pa.array([], type=pa.float64()),
                "vwap_bar": pa.array([], type=pa.float64()),
                "source_provider": pa.array([], type=pa.string()),
            }
        )
    pq.write_table(bars_table, bars_parquet, compression="snappy")

    audit_rows = (
        (await session.execute(select(AuditLedgerEntry).order_by(asc(AuditLedgerEntry.seq))))
        .scalars()
        .all()
    )
    audit_records: list[dict[str, Any]] = [
        {
            "seq": r.seq,
            "cycle_id": r.cycle_id,
            "ticker": r.ticker,
            "ts_iso": r.ts_iso,
            "actor": r.actor,
            "event_type": r.event_type,
            "phase_before": r.phase_before,
            "phase_after": r.phase_after,
            "guardrail_violation": bool(r.guardrail_violation),
            "prev_entry_sha256": r.prev_entry_sha256,
            "entry_sha256": r.entry_sha256,
            "prompt_or_input_json": json.dumps(r.prompt_or_input_json, sort_keys=True),
            "output_json": json.dumps(r.output_json, sort_keys=True),
        }
        for r in audit_rows
    ]

    audit_parquet = out_dir / "audit_ledger.parquet"
    if audit_records:
        audit_table = pa.Table.from_pylist(audit_records)
    else:
        audit_table = pa.table(
            {
                "seq": pa.array([], type=pa.int64()),
                "cycle_id": pa.array([], type=pa.string()),
                "ticker": pa.array([], type=pa.string()),
                "ts_iso": pa.array([], type=pa.string()),
                "actor": pa.array([], type=pa.string()),
                "event_type": pa.array([], type=pa.string()),
                "phase_before": pa.array([], type=pa.string()),
                "phase_after": pa.array([], type=pa.string()),
                "guardrail_violation": pa.array([], type=pa.bool_()),
                "prev_entry_sha256": pa.array([], type=pa.string()),
                "entry_sha256": pa.array([], type=pa.string()),
                "prompt_or_input_json": pa.array([], type=pa.string()),
                "output_json": pa.array([], type=pa.string()),
            }
        )
    pq.write_table(audit_table, audit_parquet, compression="snappy")

    audit_jsonl = out_dir / "audit_ledger.jsonl"
    jsonl_lines = [
        json.dumps(
            {
                "seq": r.seq,
                "cycle_id": r.cycle_id,
                "ticker": r.ticker,
                "ts_iso": r.ts_iso,
                "actor": r.actor,
                "event_type": r.event_type,
                "phase_before": r.phase_before,
                "phase_after": r.phase_after,
                "guardrail_violation": r.guardrail_violation,
                "prev_entry_sha256": r.prev_entry_sha256,
                "entry_sha256": r.entry_sha256,
                "prompt_or_input_json": r.prompt_or_input_json,
                "output_json": r.output_json,
            },
            sort_keys=True,
        )
        for r in audit_rows
    ]
    audit_jsonl.write_text("\n".join(jsonl_lines) + ("\n" if jsonl_lines else ""), encoding="utf-8")

    s3_uris: list[str] = []
    if settings.s3_snapshot_bucket:
        for path_obj in (bars_parquet, audit_parquet, audit_jsonl):
            key = f"snapshots/{date_tag}/{path_obj.name}"
            s3_uris.append(
                _upload_file_to_s3(path_obj, settings.s3_snapshot_bucket, key, settings.aws_region)
            )

    return SnapshotExportResult(
        bars_parquet_path=str(bars_parquet),
        audit_parquet_path=str(audit_parquet),
        audit_jsonl_path=str(audit_jsonl),
        bars_rows=len(bars_records),
        audit_rows=len(audit_records),
        s3_uris=s3_uris,
    )
