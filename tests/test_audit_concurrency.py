"""Async concurrency & race-condition tests for SHA-256 ledger and risk gatekeeper."""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.db.models import PortfolioState
from pocket_desk.ledger import append_audit_entry_atomic, verify_audit_chain, verify_db_audit_chain
from pocket_desk.orchestrator import evaluate_manual_proposal


async def test_concurrent_audit_ledger_appends_preserve_strict_sha256_chain(db_bundle) -> None:
    _, _, session_factory = db_bundle

    async def _worker(idx: int) -> str:
        entry = await append_audit_entry_atomic(
            session_factory,
            cycle_id=f"RACE-{idx}",
            ticker="AAPL",
            actor="concurrency_test",
            event_type="RACE_EVENT",
            phase_before="IDLE",
            phase_after="SETTLED",
            guardrail_violation=False,
            prompt_or_input_json={"worker": idx},
            output_json={"ok": True, "idx": idx},
        )
        return entry.entry_sha256

    hashes = await asyncio.gather(*[_worker(i) for i in range(25)])
    assert len(set(hashes)) == 25

    async with session_factory() as session:
        report = await verify_db_audit_chain(session)

    assert report.verified is True
    assert report.entry_count == 25
    assert report.head_seq == 25
    assert report.errors == []


def test_audit_chain_verifier_detects_tampering() -> None:
    entries = [
        {
            "seq": 1,
            "cycle_id": "C1",
            "ticker": "AAPL",
            "ts_iso": "2026-12-04T00:00:00+00:00",
            "actor": "test",
            "event_type": "EV",
            "phase_before": "IDLE",
            "phase_after": "SETTLED",
            "guardrail_violation": False,
            "prev_entry_sha256": "0" * 64,
            "entry_sha256": "a" * 64,
            "prompt_or_input_json": {"x": 1},
            "output_json": {"y": 2},
        }
    ]
    verified, errors = verify_audit_chain(entries)
    assert verified is False
    assert errors


async def test_concurrent_order_proposals_respect_concentration_and_cash(db_bundle) -> None:
    settings, _, session_factory = db_bundle
    prop = TradeProposal(
        ticker="NVDA",
        side="BUY",
        strategy="MOMENTUM_BREAKOUT",
        entry_price=140.0,
        stop_loss=136.0,
        take_profit=148.0,
        confidence=0.76,
        win_prob_est=0.62,
        reward_risk_ratio=2.0,
        price_zscore=1.8,
        iv_rv_spread=0.04,
        rationale="Concurrency race check",
    )

    async def _submit_one() -> bool:
        async with session_factory() as session:
            async with session.begin():
                decision, _ = await evaluate_manual_proposal(
                    session=session, settings=settings, proposal=prop
                )
                return decision.approved

    results = await asyncio.gather(*[_submit_one() for _ in range(10)])
    assert any(results)
    assert results.count(True) < 10

    async with session_factory() as session:
        portfolio = (
            await session.execute(
                select(PortfolioState).where(PortfolioState.account_id == "primary")
            )
        ).scalar_one()
        report = await verify_db_audit_chain(session)

    assert portfolio.cash >= 0.0
    assert report.verified is True
