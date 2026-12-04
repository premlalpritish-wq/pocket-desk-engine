"""Async concurrency, race-condition, and deadlock tests for PostgreSQL FOR UPDATE locking."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.db.models import PortfolioState
from pocket_desk.ledger import append_audit_entry_atomic, verify_audit_chain, verify_db_audit_chain
from pocket_desk.orchestrator import evaluate_manual_proposal, run_research_and_trade_cycle


async def test_concurrent_audit_ledger_appends_preserve_strict_sha256_chain(db_bundle) -> None:
    settings, _, session_factory = db_bundle
    if not settings.is_postgres:
        pytest.skip("Cross-process SELECT ... FOR UPDATE concurrency requires PostgreSQL.")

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
    if not settings.is_postgres:
        pytest.skip("Cross-process SELECT ... FOR UPDATE concurrency requires PostgreSQL.")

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


async def test_cycle_and_concurrent_manual_proposals_zero_deadlocks(db_bundle) -> None:
    settings, engine, session_factory = db_bundle
    if not settings.is_postgres:
        pytest.skip("Cross-process deadlock verification requires PostgreSQL.")

    jpm_prop = TradeProposal(
        ticker="JPM",
        side="BUY",
        strategy="ZSCORE_MEAN_REVERSION",
        entry_price=240.0,
        stop_loss=235.0,
        take_profit=250.0,
        confidence=0.74,
        win_prob_est=0.61,
        reward_risk_ratio=2.0,
        price_zscore=-1.8,
        iv_rv_spread=0.03,
        rationale="Concurrent deadlock check JPM",
    )
    aapl_prop = TradeProposal(
        ticker="AAPL",
        side="BUY",
        strategy="MOMENTUM_BREAKOUT",
        entry_price=235.0,
        stop_loss=230.0,
        take_profit=245.0,
        confidence=0.74,
        win_prob_est=0.61,
        reward_risk_ratio=2.0,
        price_zscore=1.6,
        iv_rv_spread=0.02,
        rationale="Concurrent deadlock check AAPL",
    )

    async def _submit_manual(prop: TradeProposal) -> bool:
        async with session_factory() as session:
            async with session.begin():
                decision, _ = await evaluate_manual_proposal(
                    session=session, settings=settings, proposal=prop
                )
                return decision.approved

    cycle_coro = run_research_and_trade_cycle(
        engine=engine,
        session_factory=session_factory,
        settings=settings,
        tickers=["AAPL", "MSFT", "NVDA"],
        allow_live_network=False,
    )
    manual_coros = [_submit_manual(jpm_prop if idx % 2 == 0 else aapl_prop) for idx in range(8)]

    results = await asyncio.gather(cycle_coro, *manual_coros)
    cycle_summary = results[0]
    assert cycle_summary.theses_created == 3

    async with session_factory() as session:
        portfolio = (
            await session.execute(
                select(PortfolioState).where(PortfolioState.account_id == "primary")
            )
        ).scalar_one()
        report = await verify_db_audit_chain(session)

    assert portfolio.cash >= 0.0
    assert report.verified is True
    assert report.errors == []
