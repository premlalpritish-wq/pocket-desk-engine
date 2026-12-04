"""Paper execution engines: Internal deterministic matching simulator & Alpaca Paper API adapter."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.config import Settings
from pocket_desk.db.models import OrderRecord, PortfolioState, PositionRecord
from pocket_desk.state_machine import OrderState, transition_order

from .gatekeeper import RiskDecision


@dataclass(frozen=True)
class ExecutionReceipt:
    """Normalized execution confirmation from internal simulator or Alpaca Paper."""

    broker: str
    broker_order_id: str
    state: OrderState
    fill_price: float
    filled_qty: int
    raw_response: dict[str, Any]


class InternalPaperSimulator:
    """Deterministic local matching simulator with 2 bps slippage and bracket tracking."""

    SLIPPAGE_BPS = 2.0

    def execute(self, proposal: TradeProposal, qty: int) -> ExecutionReceipt:
        slip = proposal.entry_price * (self.SLIPPAGE_BPS / 10_000.0)
        fill_price = (
            round(proposal.entry_price + slip, 4)
            if proposal.side == "BUY"
            else round(max(0.01, proposal.entry_price - slip), 4)
        )
        return ExecutionReceipt(
            broker="internal_paper_simulator",
            broker_order_id=f"SIM-{uuid.uuid4().hex[:12].upper()}",
            state=OrderState.FILLED,
            fill_price=fill_price,
            filled_qty=qty,
            raw_response={
                "simulator": "deterministic_v1",
                "slippage_bps": self.SLIPPAGE_BPS,
                "fill_price": fill_price,
                "qty": qty,
            },
        )


class AlpacaPaperBrokerAdapter:
    """Adapter routing Risk-Gatekeeper-approved orders to Alpaca Paper Trading v2 API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def submit_order(
        self,
        *,
        client_order_id: str,
        proposal: TradeProposal,
        qty: int,
    ) -> ExecutionReceipt:
        headers = {
            "APCA-API-KEY-ID": self.settings.alpaca_api_key,
            "APCA-API-SECRET-KEY": self.settings.alpaca_api_secret,
        }
        payload = {
            "symbol": proposal.ticker,
            "qty": str(qty),
            "side": proposal.side.lower(),
            "type": "market",
            "time_in_force": "day",
            "client_order_id": client_order_id,
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{proposal.take_profit:.2f}"},
            "stop_loss": {"stop_price": f"{proposal.stop_loss:.2f}"},
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{self.settings.alpaca_base_url.rstrip('/')}/v2/orders",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
        filled_avg = data.get("filled_avg_price")
        fill_p = float(filled_avg) if filled_avg else proposal.entry_price
        status_str = str(data.get("status", "accepted")).lower()
        order_state = OrderState.FILLED if status_str == "filled" else OrderState.ROUTED
        return ExecutionReceipt(
            broker="alpaca_paper_v2",
            broker_order_id=str(data.get("id", "")),
            state=order_state,
            fill_price=fill_p,
            filled_qty=qty,
            raw_response=data,
        )


def _recompute_portfolio_totals(
    portfolio: PortfolioState,
    positions: list[PositionRecord],
    max_drawdown_pct: float,
) -> None:
    """Update unrealized PnL, total equity, peak equity, and circuit-breaker flag."""
    unrealized = 0.0
    net_position_value = 0.0
    for pos in positions:
        if pos.side == "BUY":
            unrealized += (pos.last_price - pos.avg_entry) * pos.qty
            net_position_value += pos.last_price * pos.qty
        else:
            unrealized += (pos.avg_entry - pos.last_price) * pos.qty
            net_position_value -= pos.last_price * pos.qty

    portfolio.unrealized_pnl = round(unrealized, 2)
    portfolio.total_equity = round(float(portfolio.cash) + net_position_value, 2)
    if portfolio.total_equity > portfolio.peak_equity:
        portfolio.peak_equity = portfolio.total_equity

    peak = max(float(portfolio.peak_equity), 1.0)
    dd = (peak - float(portfolio.total_equity)) / peak
    if dd >= max_drawdown_pct:
        portfolio.circuit_breaker_tripped = True
        portfolio.circuit_breaker_reason = (
            f"Max drawdown {dd * 100.0:.2f}% breached {max_drawdown_pct * 100.0:.2f}% limit"
        )


async def route_approved_order(
    session: AsyncSession,
    *,
    settings: Settings,
    cycle_id: str,
    proposal: TradeProposal,
    decision: RiskDecision,
    portfolio: PortfolioState,
) -> tuple[OrderRecord, ExecutionReceipt | None]:
    """Persist order state transitions and update portfolio/positions deterministically."""
    client_order_id = f"PDE-{cycle_id[:10]}-{proposal.ticker}-{uuid.uuid4().hex[:6].upper()}"
    state = OrderState.PROPOSED

    if not decision.approved:
        state = transition_order(state, OrderState.RISK_REJECTED)
        rec = OrderRecord(
            client_order_id=client_order_id,
            cycle_id=cycle_id,
            ticker=proposal.ticker,
            side=proposal.side,
            strategy=proposal.strategy,
            state=state.value,
            broker="gatekeeper_halt",
            broker_order_id="",
            qty=0,
            proposed_entry=proposal.entry_price,
            fill_price=None,
            stop_loss=proposal.stop_loss,
            take_profit=proposal.take_profit,
            kelly_raw=decision.kelly_raw,
            risk_fraction_applied=decision.risk_fraction_applied,
            risk_dollars=decision.risk_dollars,
            rejection_reason=decision.rejection_reason,
        )
        session.add(rec)
        await session.flush()
        return rec, None

    state = transition_order(state, OrderState.RISK_APPROVED)
    state = transition_order(state, OrderState.ROUTED)

    receipt: ExecutionReceipt
    if settings.alpaca_api_key and settings.alpaca_api_secret:
        try:
            adapter = AlpacaPaperBrokerAdapter(settings)
            receipt = await adapter.submit_order(
                client_order_id=client_order_id, proposal=proposal, qty=decision.qty
            )
        except Exception:
            receipt = InternalPaperSimulator().execute(proposal, decision.qty)
    else:
        receipt = InternalPaperSimulator().execute(proposal, decision.qty)

    if receipt.state == OrderState.FILLED:
        state = transition_order(state, OrderState.FILLED)

    # Apply fill to cash and positions
    fill_notional = receipt.fill_price * receipt.filled_qty
    existing = (
        await session.execute(
            select(PositionRecord).where(
                PositionRecord.account_id == portfolio.account_id,
                PositionRecord.ticker == proposal.ticker,
            )
        )
    ).scalar_one_or_none()

    if proposal.side == "BUY":
        portfolio.cash = round(float(portfolio.cash) - fill_notional, 2)
    else:
        portfolio.cash = round(float(portfolio.cash) + fill_notional, 2)

    if existing is None:
        session.add(
            PositionRecord(
                account_id=portfolio.account_id,
                ticker=proposal.ticker,
                side=proposal.side,
                qty=receipt.filled_qty,
                avg_entry=receipt.fill_price,
                stop_loss=proposal.stop_loss,
                take_profit=proposal.take_profit,
                last_price=receipt.fill_price,
            )
        )
    elif existing.side == proposal.side:
        new_qty = existing.qty + receipt.filled_qty
        existing.avg_entry = round(
            ((existing.avg_entry * existing.qty) + (receipt.fill_price * receipt.filled_qty))
            / new_qty,
            4,
        )
        existing.qty = new_qty
        existing.stop_loss = proposal.stop_loss
        existing.take_profit = proposal.take_profit
        existing.last_price = receipt.fill_price
    else:
        # Close or reduce opposite position
        if receipt.filled_qty >= existing.qty:
            realized = (
                (receipt.fill_price - existing.avg_entry) * existing.qty
                if existing.side == "BUY"
                else (existing.avg_entry - receipt.fill_price) * existing.qty
            )
            portfolio.realized_pnl = round(float(portfolio.realized_pnl) + realized, 2)
            rem_qty = receipt.filled_qty - existing.qty
            if rem_qty == 0:
                await session.delete(existing)
            else:
                existing.side = proposal.side
                existing.qty = rem_qty
                existing.avg_entry = receipt.fill_price
                existing.stop_loss = proposal.stop_loss
                existing.take_profit = proposal.take_profit
                existing.last_price = receipt.fill_price
        else:
            realized = (
                (receipt.fill_price - existing.avg_entry) * receipt.filled_qty
                if existing.side == "BUY"
                else (existing.avg_entry - receipt.fill_price) * receipt.filled_qty
            )
            portfolio.realized_pnl = round(float(portfolio.realized_pnl) + realized, 2)
            existing.qty -= receipt.filled_qty
            existing.last_price = receipt.fill_price

    await session.flush()
    all_positions = (
        (
            await session.execute(
                select(PositionRecord).where(PositionRecord.account_id == portfolio.account_id)
            )
        )
        .scalars()
        .all()
    )
    _recompute_portfolio_totals(portfolio, list(all_positions), settings.max_drawdown_pct)

    rec = OrderRecord(
        client_order_id=client_order_id,
        cycle_id=cycle_id,
        ticker=proposal.ticker,
        side=proposal.side,
        strategy=proposal.strategy,
        state=state.value,
        broker=receipt.broker,
        broker_order_id=receipt.broker_order_id,
        qty=receipt.filled_qty,
        proposed_entry=proposal.entry_price,
        fill_price=receipt.fill_price,
        stop_loss=proposal.stop_loss,
        take_profit=proposal.take_profit,
        kelly_raw=decision.kelly_raw,
        risk_fraction_applied=decision.risk_fraction_applied,
        risk_dollars=decision.risk_dollars,
        rejection_reason="",
    )
    session.add(rec)
    await session.flush()
    return rec, receipt


async def mark_to_market_and_settle_brackets(
    session: AsyncSession,
    *,
    settings: Settings,
    latest_prices: dict[str, float],
) -> list[dict[str, Any]]:
    """Mark open positions to latest prices and trigger simulated stop/target exits."""
    stmt = select(PortfolioState).where(PortfolioState.account_id == "primary")
    if settings.is_postgres:
        stmt = stmt.with_for_update()
    portfolio = (await session.execute(stmt)).scalar_one()
    positions = (
        (
            await session.execute(
                select(PositionRecord).where(PositionRecord.account_id == portfolio.account_id)
            )
        )
        .scalars()
        .all()
    )

    closed_events: list[dict[str, Any]] = []
    remaining: list[PositionRecord] = []
    for pos in positions:
        px = latest_prices.get(pos.ticker, pos.last_price)
        pos.last_price = float(px)

        hit_reason = ""
        if pos.side == "BUY":
            if px <= pos.stop_loss:
                hit_reason = "STOP_LOSS_TRIGGERED"
            elif px >= pos.take_profit:
                hit_reason = "TAKE_PROFIT_TRIGGERED"
        else:
            if px >= pos.stop_loss:
                hit_reason = "STOP_LOSS_TRIGGERED"
            elif px <= pos.take_profit:
                hit_reason = "TAKE_PROFIT_TRIGGERED"

        if hit_reason:
            notional = px * pos.qty
            if pos.side == "BUY":
                portfolio.cash = round(float(portfolio.cash) + notional, 2)
                pnl = (px - pos.avg_entry) * pos.qty
            else:
                portfolio.cash = round(float(portfolio.cash) - notional, 2)
                pnl = (pos.avg_entry - px) * pos.qty
            portfolio.realized_pnl = round(float(portfolio.realized_pnl) + pnl, 2)
            closed_events.append(
                {
                    "ticker": pos.ticker,
                    "side": pos.side,
                    "qty": pos.qty,
                    "entry": pos.avg_entry,
                    "exit_price": px,
                    "realized_pnl": round(pnl, 2),
                    "reason": hit_reason,
                }
            )
            await session.delete(pos)
        else:
            remaining.append(pos)

    _recompute_portfolio_totals(portfolio, remaining, settings.max_drawdown_pct)
    await session.flush()
    return closed_events
