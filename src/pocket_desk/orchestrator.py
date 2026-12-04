"""End-to-end stateful multi-agent research, risk evaluation, and paper execution orchestrator."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import asc, desc, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pocket_desk.agents import CatalystRegimeAgent, QuantSignalAgent
from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.config import WATCHLIST, Settings
from pocket_desk.db.models import (
    AgentThesisRecord,
    OhlcvBar,
    OptionsVolSnapshot,
    PortfolioState,
    PositionRecord,
    SecCatalystFiling,
)
from pocket_desk.db.postgres_ddl import query_rolling_metrics
from pocket_desk.ingestion import IngestionResult, ingest_watchlist
from pocket_desk.ledger import append_audit_entry, append_audit_entry_atomic
from pocket_desk.risk import (
    DeterministicRiskGatekeeper,
    RiskDecision,
    mark_to_market_and_settle_brackets,
    route_approved_order,
)
from pocket_desk.state_machine import CyclePhase, transition_cycle


@dataclass
class CycleSummary:
    """Result summary for one full multi-agent research & paper execution cycle."""

    cycle_id: str
    ingestion: IngestionResult
    theses_created: int
    orders_filled: int
    orders_rejected: int
    brackets_closed: int
    final_equity: float
    drawdown_pct: float
    circuit_breaker_tripped: bool


async def run_research_and_trade_cycle(
    *,
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    tickers: list[str] | None = None,
    allow_live_network: bool = True,
) -> CycleSummary:
    """Execute ingestion -> research -> signal -> risk gatekeeper -> paper execution."""
    cycle_id = f"CYC-{uuid.uuid4().hex[:12].upper()}"
    phase = CyclePhase.IDLE

    ingestion = await ingest_watchlist(
        engine,
        session_factory,
        settings,
        tickers=tickers,
        allow_live_network=allow_live_network,
    )
    phase = transition_cycle(phase, CyclePhase.INGESTED)

    catalyst_agent = CatalystRegimeAgent(settings)
    quant_agent = QuantSignalAgent()
    gatekeeper = DeterministicRiskGatekeeper(settings)

    selected_tickers = [a.ticker for a in WATCHLIST if tickers is None or a.ticker in set(tickers)]
    theses_created = 0
    orders_filled = 0
    orders_rejected = 0
    brackets_closed = 0

    # 1. Commit INGESTION_COMPLETED in its own short transaction (no PortfolioState lock held)
    await append_audit_entry_atomic(
        session_factory,
        cycle_id=cycle_id,
        ticker="WATCHLIST",
        actor="async_ingestion",
        event_type="INGESTION_COMPLETED",
        phase_before=CyclePhase.IDLE.value,
        phase_after=phase.value,
        guardrail_violation=False,
        prompt_or_input_json={
            "tickers": selected_tickers,
            "allow_live": allow_live_network,
        },
        output_json={
            "bars_upserted": ingestion.bars_upserted,
            "filings_upserted": ingestion.filings_upserted,
            "snapshots_created": ingestion.snapshots_created,
            "vix_level": ingestion.vix_level,
            "live_tickers": ingestion.live_tickers,
            "fixture_tickers": ingestion.fixture_tickers,
        },
    )

    # 2. Short mark-to-market & bracket settlement transaction:
    # Lock order strictly PortfolioState -> AuditLedgerHead.
    async with session_factory() as session:
        async with session.begin():
            rolling_map = await query_rolling_metrics(session)
            latest_prices = {t: float(row["latest_close"]) for t, row in rolling_map.items()}
            closed_brackets = await mark_to_market_and_settle_brackets(
                session, settings=settings, latest_prices=latest_prices
            )
            brackets_closed = len(closed_brackets)
            for evt in closed_brackets:
                await append_audit_entry(
                    session,
                    cycle_id=cycle_id,
                    ticker=str(evt["ticker"]),
                    actor="paper_simulator",
                    event_type="BRACKET_SETTLED",
                    phase_before=phase.value,
                    phase_after=phase.value,
                    guardrail_violation=False,
                    prompt_or_input_json={"exit_check": evt["reason"]},
                    output_json=evt,
                )

    # 3. Per-ticker research & signal computation completely outside any PortfolioState lock
    for sym in selected_tickers:
        async with session_factory() as session:
            bars = list(
                (
                    await session.execute(
                        select(OhlcvBar).where(OhlcvBar.ticker == sym).order_by(asc(OhlcvBar.ts))
                    )
                )
                .scalars()
                .all()
            )
            if not bars:
                continue

            vol_snap = (
                await session.execute(
                    select(OptionsVolSnapshot)
                    .where(OptionsVolSnapshot.ticker == sym)
                    .order_by(desc(OptionsVolSnapshot.ts))
                    .limit(1)
                )
            ).scalar_one_or_none()
            filings = list(
                (
                    await session.execute(
                        select(SecCatalystFiling)
                        .where(SecCatalystFiling.ticker == sym)
                        .order_by(desc(SecCatalystFiling.filed_at))
                        .limit(3)
                    )
                )
                .scalars()
                .all()
            )

        report = await catalyst_agent.analyze(
            ticker=sym,
            bars=bars,
            vol_snap=vol_snap,
            filings=filings,
            rolling_row=rolling_map.get(sym),
        )
        ticker_phase = transition_cycle(CyclePhase.INGESTED, CyclePhase.CATALYST_ANALYZED)
        proposal = quant_agent.evaluate(bars=bars, catalyst=report)

        if proposal.side == "HOLD":
            ticker_phase = transition_cycle(ticker_phase, CyclePhase.NO_SIGNAL_SKIP)
            async with session_factory() as session:
                async with session.begin():
                    await append_audit_entry(
                        session,
                        cycle_id=cycle_id,
                        ticker=sym,
                        actor="catalyst_regime_agent",
                        event_type="CATALYST_THESIS",
                        phase_before=CyclePhase.INGESTED.value,
                        phase_after=CyclePhase.CATALYST_ANALYZED.value,
                        guardrail_violation=False,
                        prompt_or_input_json=report.prompt_payload,
                        output_json={
                            "regime": report.regime.value,
                            "volume_anomaly": report.volume_anomaly,
                            "summary_text": report.summary_text,
                            "citations": [c.model_dump(mode="json") for c in report.citations],
                        },
                    )
                    session.add(
                        AgentThesisRecord(
                            cycle_id=cycle_id,
                            ticker=sym,
                            regime=report.regime.value,
                            volume_zscore=report.volume_zscore,
                            price_zscore=proposal.price_zscore,
                            realized_vol=report.realized_vol,
                            implied_vol=report.implied_vol,
                            catalyst_summary=report.summary_text,
                            citations_json=[c.model_dump(mode="json") for c in report.citations],
                            proposal_side=proposal.side,
                            strategy=proposal.strategy,
                            entry_price=proposal.entry_price,
                            stop_loss=proposal.stop_loss,
                            take_profit=proposal.take_profit,
                            confidence=proposal.confidence,
                            phase=ticker_phase.value,
                        )
                    )
            theses_created += 1
            continue

        # Actionable proposal: acquire PortfolioState FOR UPDATE FIRST, then AuditLedgerHead
        async with session_factory() as session:
            async with session.begin():
                stmt = select(PortfolioState).where(PortfolioState.account_id == "primary")
                if settings.is_postgres:
                    stmt = stmt.with_for_update()
                portfolio = (await session.execute(stmt)).scalar_one()
                positions = list(
                    (
                        await session.execute(
                            select(PositionRecord).where(PositionRecord.account_id == "primary")
                        )
                    )
                    .scalars()
                    .all()
                )

                await append_audit_entry(
                    session,
                    cycle_id=cycle_id,
                    ticker=sym,
                    actor="catalyst_regime_agent",
                    event_type="CATALYST_THESIS",
                    phase_before=CyclePhase.INGESTED.value,
                    phase_after=ticker_phase.value,
                    guardrail_violation=False,
                    prompt_or_input_json=report.prompt_payload,
                    output_json={
                        "regime": report.regime.value,
                        "volume_anomaly": report.volume_anomaly,
                        "summary_text": report.summary_text,
                        "citations": [c.model_dump(mode="json") for c in report.citations],
                    },
                )

                ticker_phase = transition_cycle(ticker_phase, CyclePhase.SIGNAL_PROPOSED)
                await append_audit_entry(
                    session,
                    cycle_id=cycle_id,
                    ticker=sym,
                    actor="quant_signal_agent",
                    event_type="TRADE_PROPOSAL",
                    phase_before=CyclePhase.CATALYST_ANALYZED.value,
                    phase_after=ticker_phase.value,
                    guardrail_violation=False,
                    prompt_or_input_json={
                        "regime": report.regime.value,
                        "vwap": report.rolling_vwap,
                    },
                    output_json=proposal.model_dump(mode="json"),
                )

                decision = gatekeeper.evaluate(
                    proposal=proposal, portfolio=portfolio, existing_positions=positions
                )
                prev_phase = ticker_phase
                if decision.guardrail_violation and "CIRCUIT_BREAKER" in decision.rejection_reason:
                    portfolio.circuit_breaker_tripped = True
                    portfolio.circuit_breaker_reason = decision.rejection_reason
                    ticker_phase = transition_cycle(ticker_phase, CyclePhase.HALTED_CIRCUIT_BREAKER)
                else:
                    ticker_phase = transition_cycle(ticker_phase, CyclePhase.RISK_EVALUATED)

                risk_entry = await append_audit_entry(
                    session,
                    cycle_id=cycle_id,
                    ticker=sym,
                    actor="deterministic_risk_gatekeeper",
                    event_type="RISK_DECISION",
                    phase_before=prev_phase.value,
                    phase_after=ticker_phase.value,
                    guardrail_violation=decision.guardrail_violation,
                    prompt_or_input_json=proposal.model_dump(mode="json"),
                    output_json={
                        "approved": decision.approved,
                        "qty": decision.qty,
                        "kelly_raw": decision.kelly_raw,
                        "risk_fraction_applied": decision.risk_fraction_applied,
                        "risk_dollars": decision.risk_dollars,
                        "rejection_reason": decision.rejection_reason,
                        "checks": decision.checks,
                    },
                )

                order_rec, receipt = await route_approved_order(
                    session,
                    settings=settings,
                    cycle_id=cycle_id,
                    proposal=proposal,
                    decision=decision,
                    portfolio=portfolio,
                )
                order_rec.audit_entry_sha256 = risk_entry.entry_sha256

                if receipt is not None:
                    orders_filled += 1
                    routed_phase = transition_cycle(ticker_phase, CyclePhase.ORDER_ROUTED)
                    ticker_phase = transition_cycle(routed_phase, CyclePhase.SETTLED)
                    await append_audit_entry(
                        session,
                        cycle_id=cycle_id,
                        ticker=sym,
                        actor=receipt.broker,
                        event_type="ORDER_EXECUTED",
                        phase_before=routed_phase.value,
                        phase_after=ticker_phase.value,
                        guardrail_violation=False,
                        prompt_or_input_json={
                            "client_order_id": order_rec.client_order_id,
                            "qty": order_rec.qty,
                        },
                        output_json={
                            "broker_order_id": receipt.broker_order_id,
                            "state": order_rec.state,
                            "fill_price": receipt.fill_price,
                        },
                    )
                else:
                    orders_rejected += 1
                    if ticker_phase == CyclePhase.RISK_EVALUATED:
                        ticker_phase = transition_cycle(ticker_phase, CyclePhase.SETTLED)

                session.add(
                    AgentThesisRecord(
                        cycle_id=cycle_id,
                        ticker=sym,
                        regime=report.regime.value,
                        volume_zscore=report.volume_zscore,
                        price_zscore=proposal.price_zscore,
                        realized_vol=report.realized_vol,
                        implied_vol=report.implied_vol,
                        catalyst_summary=report.summary_text,
                        citations_json=[c.model_dump(mode="json") for c in report.citations],
                        proposal_side=proposal.side,
                        strategy=proposal.strategy,
                        entry_price=proposal.entry_price,
                        stop_loss=proposal.stop_loss,
                        take_profit=proposal.take_profit,
                        confidence=proposal.confidence,
                        phase=ticker_phase.value,
                    )
                )
        theses_created += 1

    async with session_factory() as session:
        portfolio_end = (
            await session.execute(
                select(PortfolioState).where(PortfolioState.account_id == "primary")
            )
        ).scalar_one()
        peak_end = max(float(portfolio_end.peak_equity), 1.0)
        dd_end = max(0.0, (peak_end - float(portfolio_end.total_equity)) / peak_end)

    return CycleSummary(
        cycle_id=cycle_id,
        ingestion=ingestion,
        theses_created=theses_created,
        orders_filled=orders_filled,
        orders_rejected=orders_rejected,
        brackets_closed=brackets_closed,
        final_equity=float(portfolio_end.total_equity),
        drawdown_pct=round(dd_end, 6),
        circuit_breaker_tripped=bool(portfolio_end.circuit_breaker_tripped),
    )


async def evaluate_manual_proposal(
    *,
    session: AsyncSession,
    settings: Settings,
    proposal: TradeProposal,
) -> tuple[RiskDecision, dict[str, Any]]:
    """Evaluate and route proposal under PortfolioState -> AuditLedgerHead lock order."""
    cycle_id = f"MAN-{uuid.uuid4().hex[:10].upper()}"
    stmt = select(PortfolioState).where(PortfolioState.account_id == "primary")
    if settings.is_postgres:
        stmt = stmt.with_for_update()
    portfolio = (await session.execute(stmt)).scalar_one()
    positions = list(
        (
            await session.execute(
                select(PositionRecord).where(PositionRecord.account_id == "primary")
            )
        )
        .scalars()
        .all()
    )
    gatekeeper = DeterministicRiskGatekeeper(settings)
    decision = gatekeeper.evaluate(
        proposal=proposal, portfolio=portfolio, existing_positions=positions
    )

    phase_before = CyclePhase.SIGNAL_PROPOSED
    phase_after = (
        CyclePhase.HALTED_CIRCUIT_BREAKER
        if decision.guardrail_violation and "CIRCUIT_BREAKER" in decision.rejection_reason
        else CyclePhase.RISK_EVALUATED
    )
    if phase_after == CyclePhase.HALTED_CIRCUIT_BREAKER:
        portfolio.circuit_breaker_tripped = True
        portfolio.circuit_breaker_reason = decision.rejection_reason

    risk_entry = await append_audit_entry(
        session,
        cycle_id=cycle_id,
        ticker=proposal.ticker,
        actor="deterministic_risk_gatekeeper",
        event_type="MANUAL_RISK_EVALUATION",
        phase_before=phase_before.value,
        phase_after=phase_after.value,
        guardrail_violation=decision.guardrail_violation,
        prompt_or_input_json=proposal.model_dump(mode="json"),
        output_json={
            "approved": decision.approved,
            "qty": decision.qty,
            "kelly_raw": decision.kelly_raw,
            "risk_fraction_applied": decision.risk_fraction_applied,
            "risk_dollars": decision.risk_dollars,
            "rejection_reason": decision.rejection_reason,
            "checks": decision.checks,
        },
    )

    order_rec, receipt = await route_approved_order(
        session,
        settings=settings,
        cycle_id=cycle_id,
        proposal=proposal,
        decision=decision,
        portfolio=portfolio,
    )
    order_rec.audit_entry_sha256 = risk_entry.entry_sha256
    if receipt is not None:
        await append_audit_entry(
            session,
            cycle_id=cycle_id,
            ticker=proposal.ticker,
            actor=receipt.broker,
            event_type="MANUAL_ORDER_EXECUTED",
            phase_before=CyclePhase.ORDER_ROUTED.value,
            phase_after=CyclePhase.SETTLED.value,
            guardrail_violation=False,
            prompt_or_input_json={"client_order_id": order_rec.client_order_id},
            output_json={
                "broker_order_id": receipt.broker_order_id,
                "fill_price": receipt.fill_price,
                "qty": order_rec.qty,
                "state": order_rec.state,
            },
        )
    return decision, {
        "cycle_id": cycle_id,
        "client_order_id": order_rec.client_order_id,
        "order_state": order_rec.state,
        "fill_price": order_rec.fill_price,
        "broker": order_rec.broker,
        "audit_entry_sha256": risk_entry.entry_sha256,
    }
