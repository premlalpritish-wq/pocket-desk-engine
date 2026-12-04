"""Immutable SHA-256 hash-chained PostgreSQL/SQLAlchemy audit ledger."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import asc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pocket_desk.db.models import AuditLedgerEntry, AuditLedgerHead

GENESIS_ENTRY_SHA256 = "0" * 64
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_LOOP_LEDGER_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_ledger_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOOP_LEDGER_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_LEDGER_LOCKS[loop] = lock
    return lock


@dataclass(frozen=True)
class AuditChainReport:
    """Verification report across the persisted SHA-256 hash chain."""

    verified: bool
    entry_count: int
    head_seq: int
    head_sha256: str
    errors: list[str]


def canonical_sha256(payload: Any) -> str:
    """Compute deterministic SHA-256 digest of JSON-serializable metadata."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _entry_hash_payload(
    *,
    seq: int,
    cycle_id: str,
    ticker: str,
    ts_iso: str,
    actor: str,
    event_type: str,
    phase_before: str,
    phase_after: str,
    guardrail_violation: bool,
    prev_entry_sha256: str,
    prompt_or_input_json: dict[str, Any],
    output_json: dict[str, Any],
) -> dict[str, Any]:
    return {
        "seq": seq,
        "cycle_id": cycle_id,
        "ticker": ticker,
        "ts_iso": ts_iso,
        "actor": actor,
        "event_type": event_type,
        "phase_before": phase_before,
        "phase_after": phase_after,
        "guardrail_violation": bool(guardrail_violation),
        "prev_entry_sha256": prev_entry_sha256,
        "prompt_or_input_json": prompt_or_input_json,
        "output_json": output_json,
    }


async def _insert_audit_entry_locked(
    session: AsyncSession,
    *,
    cycle_id: str,
    ticker: str,
    actor: str,
    event_type: str,
    phase_before: str,
    phase_after: str,
    guardrail_violation: bool,
    prompt_or_input_json: dict[str, Any],
    output_json: dict[str, Any],
) -> AuditLedgerEntry:
    bind = session.get_bind()
    is_postgres = bind is not None and bind.dialect.name == "postgresql"
    stmt = select(AuditLedgerHead).where(AuditLedgerHead.ledger_id == "main")
    if is_postgres:
        stmt = stmt.with_for_update()

    head = (await session.execute(stmt)).scalar_one_or_none()
    if head is None:
        head = AuditLedgerHead(
            ledger_id="main",
            last_seq=0,
            last_entry_sha256=GENESIS_ENTRY_SHA256,
        )
        session.add(head)
        await session.flush()

    next_seq = int(head.last_seq) + 1
    prev_hash = str(head.last_entry_sha256)
    now = datetime.now(UTC)
    ts_iso = now.isoformat()
    payload = _entry_hash_payload(
        seq=next_seq,
        cycle_id=cycle_id,
        ticker=ticker,
        ts_iso=ts_iso,
        actor=actor,
        event_type=event_type,
        phase_before=phase_before,
        phase_after=phase_after,
        guardrail_violation=guardrail_violation,
        prev_entry_sha256=prev_hash,
        prompt_or_input_json=prompt_or_input_json,
        output_json=output_json,
    )
    entry_hash = canonical_sha256(payload)
    record = AuditLedgerEntry(
        seq=next_seq,
        cycle_id=cycle_id,
        ticker=ticker,
        ts=now,
        ts_iso=ts_iso,
        actor=actor,
        event_type=event_type,
        phase_before=phase_before,
        phase_after=phase_after,
        guardrail_violation=bool(guardrail_violation),
        prev_entry_sha256=prev_hash,
        entry_sha256=entry_hash,
        prompt_or_input_json=prompt_or_input_json,
        output_json=output_json,
    )
    session.add(record)
    head.last_seq = next_seq
    head.last_entry_sha256 = entry_hash
    await session.flush()
    return record


async def append_audit_entry(
    session: AsyncSession,
    *,
    cycle_id: str,
    ticker: str,
    actor: str,
    event_type: str,
    phase_before: str,
    phase_after: str,
    guardrail_violation: bool,
    prompt_or_input_json: dict[str, Any],
    output_json: dict[str, Any],
) -> AuditLedgerEntry:
    """Append a single SHA-256 chained audit record inside an open transaction."""
    async with _get_ledger_lock():
        return await _insert_audit_entry_locked(
            session,
            cycle_id=cycle_id,
            ticker=ticker,
            actor=actor,
            event_type=event_type,
            phase_before=phase_before,
            phase_after=phase_after,
            guardrail_violation=guardrail_violation,
            prompt_or_input_json=prompt_or_input_json,
            output_json=output_json,
        )


async def append_audit_entry_atomic(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    cycle_id: str,
    ticker: str,
    actor: str,
    event_type: str,
    phase_before: str,
    phase_after: str,
    guardrail_violation: bool,
    prompt_or_input_json: dict[str, Any],
    output_json: dict[str, Any],
) -> AuditLedgerEntry:
    """Append an audit entry inside a lock-serialized full transaction commit boundary."""
    async with _get_ledger_lock():
        async with session_factory() as session:
            async with session.begin():
                return await _insert_audit_entry_locked(
                    session,
                    cycle_id=cycle_id,
                    ticker=ticker,
                    actor=actor,
                    event_type=event_type,
                    phase_before=phase_before,
                    phase_after=phase_after,
                    guardrail_violation=guardrail_violation,
                    prompt_or_input_json=prompt_or_input_json,
                    output_json=output_json,
                )


def verify_audit_chain(
    entries: Sequence[dict[str, Any]],
    *,
    require_genesis: bool = True,
) -> tuple[bool, list[str]]:
    """Verify sequential numbering, prev_entry_sha256 links, and canonical SHA-256 digests."""
    errors: list[str] = []
    if not entries:
        return True, []

    expected_prev = GENESIS_ENTRY_SHA256
    for idx, entry in enumerate(entries):
        expected_seq = idx + 1
        seq = entry.get("seq")
        if seq != expected_seq:
            errors.append(f"Entry {idx}: expected seq={expected_seq}, got {seq!r}")

        prev_hash = str(entry.get("prev_entry_sha256", ""))
        if not _SHA256_HEX_RE.match(prev_hash):
            errors.append(f"Entry {expected_seq}: invalid prev_entry_sha256 {prev_hash!r}")
        elif idx == 0 and require_genesis and prev_hash != GENESIS_ENTRY_SHA256:
            errors.append(f"Entry {expected_seq}: expected genesis prev hash, got {prev_hash[:12]}")
        elif idx > 0 and prev_hash != expected_prev:
            errors.append(
                f"Entry {expected_seq}: broken prev link ({prev_hash[:12]} != {expected_prev[:12]})"
            )

        stored_hash = str(entry.get("entry_sha256", ""))
        if not _SHA256_HEX_RE.match(stored_hash):
            errors.append(f"Entry {expected_seq}: invalid entry_sha256 {stored_hash!r}")
        else:
            payload = _entry_hash_payload(
                seq=int(entry["seq"]),
                cycle_id=str(entry["cycle_id"]),
                ticker=str(entry["ticker"]),
                ts_iso=str(entry["ts_iso"]),
                actor=str(entry["actor"]),
                event_type=str(entry["event_type"]),
                phase_before=str(entry["phase_before"]),
                phase_after=str(entry["phase_after"]),
                guardrail_violation=bool(entry["guardrail_violation"]),
                prev_entry_sha256=prev_hash,
                prompt_or_input_json=dict(entry["prompt_or_input_json"]),
                output_json=dict(entry["output_json"]),
            )
            recomputed = canonical_sha256(payload)
            if stored_hash != recomputed:
                errors.append(
                    f"Entry {expected_seq}: digest mismatch "
                    f"({stored_hash[:12]} != {recomputed[:12]})"
                )
        expected_prev = stored_hash

    return len(errors) == 0, errors


async def verify_db_audit_chain(session: AsyncSession) -> AuditChainReport:
    """Load all audit_ledger rows in sequence order and verify cryptographic integrity."""
    rows = (
        (await session.execute(select(AuditLedgerEntry).order_by(asc(AuditLedgerEntry.seq))))
        .scalars()
        .all()
    )
    dicts = [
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
        }
        for r in rows
    ]
    verified, errors = verify_audit_chain(dicts, require_genesis=True)
    head_seq = dicts[-1]["seq"] if dicts else 0
    head_sha = dicts[-1]["entry_sha256"] if dicts else GENESIS_ENTRY_SHA256
    return AuditChainReport(
        verified=verified,
        entry_count=len(dicts),
        head_seq=head_seq,
        head_sha256=head_sha,
        errors=errors,
    )
