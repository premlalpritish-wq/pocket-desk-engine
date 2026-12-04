"""Tests for Catalyst citation grounding, Quant Signal proposals, and FSM guards."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pocket_desk.agents import (
    CatalystRegimeAgent,
    CitationGroundingError,
    GroundedCitation,
    QuantSignalAgent,
    verify_zero_hallucinated_numbers,
)
from pocket_desk.db.models import OhlcvBar, OptionsVolSnapshot, SecCatalystFiling
from pocket_desk.state_machine import (
    CyclePhase,
    InvalidStateTransitionError,
    OrderState,
    transition_cycle,
    transition_order,
)


def _sample_bars(ticker: str = "MSFT") -> list[OhlcvBar]:
    now = datetime.now(UTC)
    bars: list[OhlcvBar] = []
    price = 420.0
    for idx in range(30):
        ts = now - timedelta(minutes=5 * (30 - idx))
        if idx == 29:
            price *= 1.018
            vol = 950_000.0
        else:
            price *= 1.0005 if idx % 2 == 0 else 0.9997
            vol = 200_000.0
        bars.append(
            OhlcvBar(
                ticker=ticker,
                interval="5m",
                ts=ts,
                open=price * 0.999,
                high=price * 1.002,
                low=price * 0.998,
                close=round(price, 4),
                volume=vol,
                vwap_bar=round(price, 4),
                source_provider="unit_test_bars",
            )
        )
    return bars


async def test_catalyst_agent_enforces_zero_hallucinated_numbers() -> None:
    bars = _sample_bars("MSFT")
    snap = OptionsVolSnapshot(
        ticker="MSFT",
        ts=bars[-1].ts,
        spot_price=bars[-1].close,
        atm_iv=0.26,
        realized_vol_20d=0.19,
        iv_rv_spread=0.07,
        put_call_ratio=0.92,
        vix_level=17.5,
        source_provider="unit_test_vix",
        source_url="https://example.com/vix",
    )
    filing = SecCatalystFiling(
        ticker="MSFT",
        cik10="0000789019",
        accession_number="0000789019-26-000111",
        form_type="8-K",
        filed_at=bars[-1].ts - timedelta(days=2),
        primary_doc="msft8k.htm",
        items="2.02",
        summary_headline="MSFT Form 8-K",
        source_url="https://www.sec.gov/Archives/edgar/data/789019/000078901926000111/msft8k.htm",
    )

    agent = CatalystRegimeAgent()
    report = await agent.analyze(ticker="MSFT", bars=bars, vol_snap=snap, filings=[filing])
    verify_zero_hallucinated_numbers(report.summary_text, report.citations)
    assert report.volume_anomaly is True
    assert len(report.citations) >= 5


def test_grounding_verifier_rejects_invented_number() -> None:
    citations = [
        GroundedCitation(
            citation_id="AAPL-CLOSE",
            source_type="market_bar",
            metric_name="latest_close",
            value=235.10,
            unit="USD",
            reference="bar@1",
        )
    ]
    with pytest.raises(CitationGroundingError):
        verify_zero_hallucinated_numbers(
            "AAPL closed at 235.10 after revenue surged 42.7% on unverified guidance.",
            citations,
        )


async def test_quant_signal_agent_and_state_machine_guards() -> None:
    bars = _sample_bars("MSFT")
    catalyst = await CatalystRegimeAgent().analyze(
        ticker="MSFT", bars=bars, vol_snap=None, filings=[]
    )
    proposal = QuantSignalAgent().evaluate(bars=bars, catalyst=catalyst)
    assert proposal.side == "BUY"
    assert proposal.stop_loss < proposal.entry_price < proposal.take_profit

    assert transition_cycle(CyclePhase.IDLE, CyclePhase.INGESTED) == CyclePhase.INGESTED
    with pytest.raises(InvalidStateTransitionError):
        transition_cycle(CyclePhase.IDLE, CyclePhase.ORDER_ROUTED)

    assert (
        transition_order(OrderState.PROPOSED, OrderState.RISK_APPROVED) == OrderState.RISK_APPROVED
    )
    with pytest.raises(InvalidStateTransitionError):
        transition_order(OrderState.RISK_REJECTED, OrderState.FILLED)
