"""Non-LLM deterministic risk gatekeeper: Kelly sizing, 2% risk cap, drawdown circuit breaker."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.config import WATCHLIST_BY_TICKER, Settings
from pocket_desk.db.models import PortfolioState, PositionRecord


@dataclass(frozen=True)
class RiskDecision:
    """Deterministic risk evaluation output."""

    approved: bool
    guardrail_violation: bool
    qty: int
    kelly_raw: float
    risk_fraction_applied: float
    risk_dollars: float
    notional_dollars: float
    drawdown_pct: float
    rejection_reason: str
    checks: dict[str, bool] = field(default_factory=dict)


class DeterministicRiskGatekeeper:
    """Hard-coded Python risk guardrails that cannot be overridden by any LLM output."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def evaluate(
        self,
        *,
        proposal: TradeProposal,
        portfolio: PortfolioState,
        existing_positions: list[PositionRecord],
    ) -> RiskDecision:
        """Run circuit breaker, pre-trade sanity checks, and Kelly/2% risk cap sizing."""
        peak = max(float(portfolio.peak_equity), 1.0)
        equity = float(portfolio.total_equity)
        drawdown_pct = max(0.0, (peak - equity) / peak)

        checks: dict[str, bool] = {
            "circuit_breaker_clear": False,
            "watchlist_member": False,
            "actionable_side": False,
            "finite_positive_prices": False,
            "bracket_geometry_valid": False,
            "stop_distance_in_bounds": False,
            "reward_risk_ge_1_2": False,
            "confidence_ge_0_52": False,
            "positive_kelly_edge": False,
            "within_position_cap": False,
            "size_ge_1_share": False,
        }

        if portfolio.circuit_breaker_tripped or drawdown_pct >= self.settings.max_drawdown_pct:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=(
                    f"CIRCUIT_BREAKER_TRIPPED: drawdown {drawdown_pct * 100.0:.2f}% "
                    f">= {self.settings.max_drawdown_pct * 100.0:.2f}% max limit."
                ),
                checks=checks,
            )
        checks["circuit_breaker_clear"] = True

        if proposal.ticker not in WATCHLIST_BY_TICKER:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=f"SANITY_REJECT: {proposal.ticker} is outside approved watchlist.",
                checks=checks,
            )
        checks["watchlist_member"] = True

        if proposal.side not in ("BUY", "SELL"):
            return RiskDecision(
                approved=False,
                guardrail_violation=False,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason="HOLD signal requires no execution.",
                checks=checks,
            )
        checks["actionable_side"] = True

        prices = (proposal.entry_price, proposal.stop_loss, proposal.take_profit)
        if not all(math.isfinite(p) and p > 0.0 for p in prices):
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason="SANITY_REJECT: non-finite or non-positive price fields.",
                checks=checks,
            )
        checks["finite_positive_prices"] = True

        if proposal.side == "BUY":
            geom_ok = proposal.stop_loss < proposal.entry_price < proposal.take_profit
        else:
            geom_ok = proposal.take_profit < proposal.entry_price < proposal.stop_loss
        if not geom_ok:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=(
                    "SANITY_REJECT: invalid directional stop_loss / take_profit geometry."
                ),
                checks=checks,
            )
        checks["bracket_geometry_valid"] = True

        stop_dist = abs(proposal.entry_price - proposal.stop_loss)
        reward_dist = abs(proposal.take_profit - proposal.entry_price)
        stop_pct = stop_dist / proposal.entry_price
        if stop_pct < 0.0015 or stop_pct > 0.10:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=(
                    f"SANITY_REJECT: stop distance {stop_pct * 100.0:.2f}% outside [0.15%, 10.0%]."
                ),
                checks=checks,
            )
        checks["stop_distance_in_bounds"] = True

        rr_ratio = reward_dist / stop_dist
        if rr_ratio < 1.20:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=f"SANITY_REJECT: reward/risk {rr_ratio:.2f} < 1.20 floor.",
                checks=checks,
            )
        checks["reward_risk_ge_1_2"] = True

        if proposal.confidence < 0.52:
            return RiskDecision(
                approved=False,
                guardrail_violation=False,
                qty=0,
                kelly_raw=0.0,
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=f"LOW_CONFIDENCE: {proposal.confidence:.2f} < 0.52 threshold.",
                checks=checks,
            )
        checks["confidence_ge_0_52"] = True

        p = float(proposal.win_prob_est)
        kelly_raw = p - ((1.0 - p) / rr_ratio)
        if kelly_raw <= 0.0:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=round(kelly_raw, 6),
                risk_fraction_applied=0.0,
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=f"NON_POSITIVE_KELLY: f*={kelly_raw:.4f} <= 0.",
                checks=checks,
            )
        checks["positive_kelly_edge"] = True

        # Fractional Kelly clamped hard at 2.00% portfolio equity risk per trade
        risk_fraction = min(
            self.settings.max_risk_per_trade_pct,
            max(0.0, kelly_raw * self.settings.kelly_fraction_multiplier),
        )
        max_risk_budget = equity * risk_fraction
        slippage_buffer = proposal.entry_price * 0.0005
        per_share_risk = stop_dist + slippage_buffer
        qty_by_risk = math.floor(max_risk_budget / per_share_risk)

        existing_notional = sum(
            abs(pos.qty * pos.last_price)
            for pos in existing_positions
            if pos.ticker == proposal.ticker
        )
        max_ticker_notional = equity * self.settings.max_single_position_pct
        remaining_ticker_notional = max(0.0, max_ticker_notional - existing_notional)
        if remaining_ticker_notional < proposal.entry_price:
            return RiskDecision(
                approved=False,
                guardrail_violation=True,
                qty=0,
                kelly_raw=round(kelly_raw, 6),
                risk_fraction_applied=round(risk_fraction, 6),
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=(
                    f"CONCENTRATION_CAP: {proposal.ticker} notional already at "
                    f"{existing_notional:.2f} / {max_ticker_notional:.2f} max."
                ),
                checks=checks,
            )
        checks["within_position_cap"] = True

        qty_by_notional = math.floor(remaining_ticker_notional / proposal.entry_price)
        available_buying_power = max(0.0, float(portfolio.cash) * 0.98)
        qty_by_cash = math.floor(available_buying_power / proposal.entry_price)

        qty = min(qty_by_risk, qty_by_notional, qty_by_cash)
        if qty < 1:
            return RiskDecision(
                approved=False,
                guardrail_violation=False,
                qty=0,
                kelly_raw=round(kelly_raw, 6),
                risk_fraction_applied=round(risk_fraction, 6),
                risk_dollars=0.0,
                notional_dollars=0.0,
                drawdown_pct=round(drawdown_pct, 6),
                rejection_reason=(
                    "INSUFFICIENT_SIZING: order size < 1 share under risk/cash caps."
                ),
                checks=checks,
            )
        checks["size_ge_1_share"] = True

        actual_risk_dollars = round(qty * stop_dist, 2)
        actual_notional = round(qty * proposal.entry_price, 2)
        return RiskDecision(
            approved=True,
            guardrail_violation=False,
            qty=int(qty),
            kelly_raw=round(kelly_raw, 6),
            risk_fraction_applied=round(risk_fraction, 6),
            risk_dollars=actual_risk_dollars,
            notional_dollars=actual_notional,
            drawdown_pct=round(drawdown_pct, 6),
            rejection_reason="",
            checks=checks,
        )
