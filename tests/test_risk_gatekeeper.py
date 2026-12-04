"""Unit tests for the deterministic non-LLM Risk Gatekeeper."""

from __future__ import annotations

import pytest

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.config import Settings
from pocket_desk.db.models import PortfolioState, PositionRecord
from pocket_desk.risk import DeterministicRiskGatekeeper


def _portfolio(
    *,
    cash: float = 100_000.0,
    equity: float = 100_000.0,
    peak: float = 100_000.0,
    tripped: bool = False,
) -> PortfolioState:
    return PortfolioState(
        account_id="primary",
        initial_capital=100_000.0,
        cash=cash,
        total_equity=equity,
        peak_equity=peak,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        circuit_breaker_tripped=tripped,
        circuit_breaker_reason="",
    )


def _proposal(**overrides: object) -> TradeProposal:
    base: dict[str, object] = {
        "ticker": "AAPL",
        "side": "BUY",
        "strategy": "ZSCORE_MEAN_REVERSION",
        "entry_price": 200.0,
        "stop_loss": 196.0,
        "take_profit": 208.0,
        "confidence": 0.72,
        "win_prob_est": 0.60,
        "reward_risk_ratio": 2.0,
        "price_zscore": -1.9,
        "iv_rv_spread": 0.03,
        "rationale": "Unit test proposal",
    }
    base.update(overrides)
    return TradeProposal(**base)


def test_kelly_sizing_hard_clamped_at_two_percent_risk_cap() -> None:
    settings = Settings(environment="test")
    gate = DeterministicRiskGatekeeper(settings)
    # High edge (p=0.85, b=4.0 -> f*=0.8125, 0.25*f*=20.3%) must clamp to 2.00%
    prop = _proposal(
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=108.0,
        win_prob_est=0.85,
        reward_risk_ratio=4.0,
    )
    decision = gate.evaluate(proposal=prop, portfolio=_portfolio(), existing_positions=[])

    assert decision.approved is True
    assert decision.guardrail_violation is False
    assert decision.risk_fraction_applied == pytest.approx(0.02, abs=1e-6)
    assert decision.risk_dollars <= 100_000.0 * 0.02 + 1e-6
    assert decision.notional_dollars <= 100_000.0 * 0.20 + 1e-6
    assert decision.qty >= 1


def test_non_positive_kelly_rejected() -> None:
    settings = Settings(environment="test")
    gate = DeterministicRiskGatekeeper(settings)
    # p=0.35, b=1.3 -> f* = 0.35 - 0.65/1.3 = -0.15 <= 0
    prop = _proposal(
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=102.6,
        win_prob_est=0.35,
        reward_risk_ratio=1.3,
    )
    decision = gate.evaluate(proposal=prop, portfolio=_portfolio(), existing_positions=[])

    assert decision.approved is False
    assert decision.guardrail_violation is True
    assert "NON_POSITIVE_KELLY" in decision.rejection_reason
    assert decision.qty == 0


def test_drawdown_circuit_breaker_halts_all_trades() -> None:
    settings = Settings(environment="test")
    gate = DeterministicRiskGatekeeper(settings)
    # 5.5% drawdown from 100k peak -> 94.5k equity
    port = _portfolio(cash=94_500.0, equity=94_500.0, peak=100_000.0, tripped=False)
    decision = gate.evaluate(proposal=_proposal(), portfolio=port, existing_positions=[])

    assert decision.approved is False
    assert decision.guardrail_violation is True
    assert "CIRCUIT_BREAKER_TRIPPED" in decision.rejection_reason


def test_pre_trade_sanity_checks_and_concentration_cap() -> None:
    settings = Settings(environment="test")
    gate = DeterministicRiskGatekeeper(settings)

    # Tight stop < 0.15%
    tight_stop = _proposal(entry_price=200.0, stop_loss=199.90, take_profit=202.0)
    d1 = gate.evaluate(proposal=tight_stop, portfolio=_portfolio(), existing_positions=[])
    assert d1.approved is False
    assert "stop distance" in d1.rejection_reason

    # Non-watchlist ticker
    bad_ticker = _proposal(ticker="ZZZZ")
    d2 = gate.evaluate(proposal=bad_ticker, portfolio=_portfolio(), existing_positions=[])
    assert d2.approved is False
    assert "outside approved watchlist" in d2.rejection_reason

    # Concentration cap already saturated at $20k (20% of $100k)
    full_pos = PositionRecord(
        account_id="primary",
        ticker="AAPL",
        side="BUY",
        qty=100,
        avg_entry=200.0,
        stop_loss=195.0,
        take_profit=210.0,
        last_price=200.0,
    )
    d3 = gate.evaluate(proposal=_proposal(), portfolio=_portfolio(), existing_positions=[full_pos])
    assert d3.approved is False
    assert "CONCENTRATION_CAP" in d3.rejection_reason
