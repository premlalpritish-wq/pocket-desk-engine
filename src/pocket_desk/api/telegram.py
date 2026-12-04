"""Telegram webhook command router for pocket-desk-engine."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pocket_desk.config import Settings
from pocket_desk.db.models import AgentThesisRecord, OrderRecord, PortfolioState
from pocket_desk.ledger import verify_db_audit_chain
from pocket_desk.orchestrator import run_research_and_trade_cycle


async def handle_telegram_command(
    *,
    text: str,
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    asyncpg_pool: Any = None,
) -> str:
    """Parse and execute Telegram bot commands (/status, /scan, /theses, /risk, /verify)."""
    raw = text.strip()
    cmd = raw.split()[0].lower() if raw else "/help"
    if "@" in cmd:
        cmd = cmd.split("@", 1)[0]

    if cmd == "/scan":
        summary = await run_research_and_trade_cycle(
            engine=engine,
            session_factory=session_factory,
            settings=settings,
            allow_live_network=True,
            asyncpg_pool=asyncpg_pool,
        )
        return (
            f"Scan {summary.cycle_id} complete.\n"
            f"Bars: {summary.ingestion.bars_upserted} | "
            f"Filings: {summary.ingestion.filings_upserted}\n"
            f"Theses: {summary.theses_created} | Filled: {summary.orders_filled} | "
            f"Rejected: {summary.orders_rejected}\n"
            f"Equity: ${summary.final_equity:,.2f} (Drawdown {summary.drawdown_pct * 100.0:.2f}%)"
        )

    async with session_factory() as session:
        if cmd == "/status":
            p = (
                await session.execute(
                    select(PortfolioState).where(PortfolioState.account_id == "primary")
                )
            ).scalar_one()
            peak = max(float(p.peak_equity), 1.0)
            dd = max(0.0, (peak - float(p.total_equity)) / peak)
            breaker = "TRIPPED" if p.circuit_breaker_tripped else "ARMED"
            return (
                f"Pocket Desk Status\n"
                f"Equity: ${p.total_equity:,.2f} | Cash: ${p.cash:,.2f}\n"
                f"Peak: ${p.peak_equity:,.2f} | Drawdown: {dd * 100.0:.2f}% / "
                f"{settings.max_drawdown_pct * 100.0:.1f}%\n"
                f"Realized PnL: ${p.realized_pnl:+,.2f} | Breaker: {breaker}"
            )

        if cmd == "/theses":
            rows = (
                (
                    await session.execute(
                        select(AgentThesisRecord).order_by(desc(AgentThesisRecord.id)).limit(5)
                    )
                )
                .scalars()
                .all()
            )
            if not rows:
                return "No theses recorded yet. Send /scan to run a cycle."
            lines = ["Latest Grounded Theses:"]
            for r in rows:
                lines.append(
                    f"- {r.ticker}: {r.proposal_side} ({r.regime}, "
                    f"conf={r.confidence:.2f}, entry=${r.entry_price:.2f})"
                )
            return "\n".join(lines)

        if cmd == "/risk":
            orders = (
                (await session.execute(select(OrderRecord).order_by(desc(OrderRecord.id)).limit(5)))
                .scalars()
                .all()
            )
            if not orders:
                return "No risk decisions recorded yet."
            lines = ["Latest Risk Gatekeeper Decisions:"]
            for o in orders:
                note = (
                    o.rejection_reason
                    if o.rejection_reason
                    else f"qty={o.qty} @ ${o.fill_price or o.proposed_entry:.2f}"
                )
                lines.append(
                    f"- {o.ticker} {o.side} [{o.state}] "
                    f"risk={o.risk_fraction_applied * 100.0:.2f}% ({note})"
                )
            return "\n".join(lines)

        if cmd == "/verify":
            rep = await verify_db_audit_chain(session)
            status = "VERIFIED" if rep.verified else "TAMPERED"
            return (
                f"SHA-256 Ledger: {status}\n"
                f"Entries: {rep.entry_count} | Head seq #{rep.head_seq}\n"
                f"Head hash: {rep.head_sha256[:16]}..."
            )

    return (
        "Pocket Desk Commands:\n"
        "/status - Portfolio equity and drawdown breaker\n"
        "/scan - Run live ingestion and multi-agent cycle\n"
        "/theses - Latest grounded theses\n"
        "/risk - Latest deterministic gatekeeper decisions\n"
        "/verify - Verify SHA-256 audit ledger chain"
    )


async def send_telegram_reply(bot_token: str, chat_id: int | str, text: str) -> None:
    """Send reply back to Telegram Bot API when TELEGRAM_BOT_TOKEN is configured."""
    if not bot_token:
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json={"chat_id": chat_id, "text": text})
    except Exception:
        pass
