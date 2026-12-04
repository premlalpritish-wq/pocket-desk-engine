"""FastAPI HTTP API, Telegram webhook endpoint, and mobile-first static UI server."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select

from pocket_desk.agents.schemas import TradeProposal
from pocket_desk.config import WATCHLIST, WATCHLIST_BY_TICKER, Settings, get_settings
from pocket_desk.db import (
    AgentThesisRecord,
    AuditLedgerEntry,
    OhlcvBar,
    OptionsVolSnapshot,
    OrderRecord,
    PortfolioState,
    PositionRecord,
    SecCatalystFiling,
    build_engine,
    build_session_factory,
    create_asyncpg_pool,
    init_database,
    query_rolling_metrics,
)
from pocket_desk.ledger import append_audit_entry, export_daily_snapshots, verify_db_audit_chain
from pocket_desk.orchestrator import evaluate_manual_proposal, run_research_and_trade_cycle

from .telegram import handle_telegram_command, send_telegram_reply

logger = logging.getLogger("pocket_desk.api")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class CycleRunRequest(BaseModel):
    tickers: list[str] | None = None
    allow_live_network: bool = True


class ManualProposalRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=16)
    side: Literal["BUY", "SELL"]
    strategy: Literal["ZSCORE_MEAN_REVERSION", "MOMENTUM_BREAKOUT", "IV_RV_DISPERSION"] = (
        "ZSCORE_MEAN_REVERSION"
    )
    entry_price: float = Field(gt=0.0)
    stop_loss: float = Field(gt=0.0)
    take_profit: float = Field(gt=0.0)
    confidence: float = Field(ge=0.0, le=1.0, default=0.68)
    win_prob_est: float = Field(ge=0.0, le=1.0, default=0.58)
    rationale: str = "Founder pocket blotter ticket"


class DrawdownSimRequest(BaseModel):
    drawdown_pct: float = Field(ge=0.01, le=0.50, default=0.055)


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application with asyncpg/SQLAlchemy lifespan."""
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        asyncpg_pool = await create_asyncpg_pool(settings)
        await init_database(engine, session_factory, settings)

        app_instance.state.settings = settings
        app_instance.state.engine = engine
        app_instance.state.session_factory = session_factory
        app_instance.state.asyncpg_pool = asyncpg_pool

        async with session_factory() as session:
            bar_count = (
                await session.execute(select(func.count()).select_from(OhlcvBar))
            ).scalar_one()
        if int(bar_count) == 0 and settings.environment != "test":
            try:
                await run_research_and_trade_cycle(
                    engine=engine,
                    session_factory=session_factory,
                    settings=settings,
                    allow_live_network=True,
                    asyncpg_pool=asyncpg_pool,
                )
            except Exception as exc:
                logger.warning("Startup bootstrap cycle warning: %s", exc)

        yield

        if asyncpg_pool is not None:
            await asyncpg_pool.close()
        await engine.dispose()

    app_instance = FastAPI(
        title="Pocket Desk Engine",
        version="0.1.0",
        description=(
            "Multi-agent financial research, deterministic risk gatekeeper, "
            "and paper execution engine."
        ),
        lifespan=lifespan,
    )

    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if STATIC_DIR.exists():
        app_instance.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app_instance.get("/", include_in_schema=False)
    async def serve_root() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app_instance.get("/styles.css", include_in_schema=False)
    async def serve_styles() -> FileResponse:
        return FileResponse(STATIC_DIR / "styles.css", media_type="text/css")

    @app_instance.get("/app.js", include_in_schema=False)
    async def serve_app_js() -> FileResponse:
        return FileResponse(STATIC_DIR / "app.js", media_type="application/javascript")

    @app_instance.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        async with sf() as session:
            chain = await verify_db_audit_chain(session)
            bar_count = int(
                (await session.execute(select(func.count()).select_from(OhlcvBar))).scalar_one()
            )
        return {
            "status": "ok",
            "database": "postgresql" if cfg.is_postgres else "sqlite",
            "watchlist_count": len(WATCHLIST),
            "bars_stored": bar_count,
            "chain_verified": chain.verified,
            "chain_head_seq": chain.head_seq,
            "chain_head_sha256": chain.head_sha256,
        }

    @app_instance.get("/api/v1/overview")
    async def get_overview(request: Request) -> dict[str, Any]:
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        async with sf() as session:
            portfolio = (
                await session.execute(
                    select(PortfolioState).where(PortfolioState.account_id == "primary")
                )
            ).scalar_one()
            positions = list(
                (
                    await session.execute(
                        select(PositionRecord).order_by(PositionRecord.ticker.asc())
                    )
                )
                .scalars()
                .all()
            )
            orders = list(
                (
                    await session.execute(
                        select(OrderRecord).order_by(desc(OrderRecord.id)).limit(15)
                    )
                )
                .scalars()
                .all()
            )
            theses = list(
                (
                    await session.execute(
                        select(AgentThesisRecord).order_by(desc(AgentThesisRecord.id)).limit(60)
                    )
                )
                .scalars()
                .all()
            )
            rolling = await query_rolling_metrics(session)
            chain = await verify_db_audit_chain(session)

            # Latest snapshot per ticker
            vol_snaps = list(
                (
                    await session.execute(
                        select(OptionsVolSnapshot).order_by(desc(OptionsVolSnapshot.ts)).limit(60)
                    )
                )
                .scalars()
                .all()
            )
            latest_bar_sources: dict[str, str] = {}
            for asset in WATCHLIST:
                b = (
                    await session.execute(
                        select(OhlcvBar)
                        .where(OhlcvBar.ticker == asset.ticker)
                        .order_by(desc(OhlcvBar.ts))
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if b is not None:
                    latest_bar_sources[asset.ticker] = b.source_provider

        latest_thesis_by_ticker: dict[str, AgentThesisRecord] = {}
        for t in theses:
            if t.ticker not in latest_thesis_by_ticker:
                latest_thesis_by_ticker[t.ticker] = t

        latest_vol_by_ticker: dict[str, OptionsVolSnapshot] = {}
        for v in vol_snaps:
            if v.ticker not in latest_vol_by_ticker:
                latest_vol_by_ticker[v.ticker] = v

        watchlist_rows: list[dict[str, Any]] = []
        for asset in WATCHLIST:
            r_row = rolling.get(asset.ticker)
            th = latest_thesis_by_ticker.get(asset.ticker)
            vs = latest_vol_by_ticker.get(asset.ticker)
            watchlist_rows.append(
                {
                    "ticker": asset.ticker,
                    "company": asset.company,
                    "sector": asset.sector,
                    "cik10": asset.cik10,
                    "last_price": round(float(r_row["latest_close"]), 2)
                    if r_row
                    else (round(th.entry_price, 2) if th else None),
                    "rolling_vwap": round(float(r_row["rolling_vwap_20"]), 2) if r_row else None,
                    "volume_zscore": round(float(r_row["volume_zscore_20"]), 2) if r_row else 0.0,
                    "realized_vol": round(float(r_row["realized_vol_annualized"]), 4)
                    if r_row
                    else (th.realized_vol if th else 0.18),
                    "implied_vol": vs.atm_iv if vs else (th.implied_vol if th else 0.20),
                    "iv_rv_spread": vs.iv_rv_spread if vs else 0.0,
                    "vix_level": vs.vix_level if vs else None,
                    "regime": th.regime if th else "UNSCANNED",
                    "signal_side": th.proposal_side if th else "HOLD",
                    "strategy": th.strategy if th else "NONE",
                    "confidence": th.confidence if th else 0.0,
                    "price_zscore": th.price_zscore if th else 0.0,
                    "entry_price": th.entry_price if th else None,
                    "stop_loss": th.stop_loss if th else None,
                    "take_profit": th.take_profit if th else None,
                    "source_provider": latest_bar_sources.get(asset.ticker, "none"),
                }
            )

        peak = max(float(portfolio.peak_equity), 1.0)
        dd_pct = max(0.0, (peak - float(portfolio.total_equity)) / peak)

        return {
            "engine_mode": "PostgreSQL + asyncpg" if cfg.is_postgres else "SQLite Async + Replay",
            "risk_limits": {
                "max_risk_per_trade_pct": cfg.max_risk_per_trade_pct,
                "max_drawdown_pct": cfg.max_drawdown_pct,
                "max_single_position_pct": cfg.max_single_position_pct,
                "kelly_fraction_multiplier": cfg.kelly_fraction_multiplier,
            },
            "portfolio": {
                "initial_capital": portfolio.initial_capital,
                "cash": portfolio.cash,
                "total_equity": portfolio.total_equity,
                "peak_equity": portfolio.peak_equity,
                "drawdown_pct": round(dd_pct, 6),
                "realized_pnl": portfolio.realized_pnl,
                "unrealized_pnl": portfolio.unrealized_pnl,
                "circuit_breaker_tripped": portfolio.circuit_breaker_tripped,
                "circuit_breaker_reason": portfolio.circuit_breaker_reason,
            },
            "audit_chain": {
                "verified": chain.verified,
                "entry_count": chain.entry_count,
                "head_seq": chain.head_seq,
                "head_sha256": chain.head_sha256,
            },
            "watchlist": watchlist_rows,
            "positions": [
                {
                    "ticker": p.ticker,
                    "side": p.side,
                    "qty": p.qty,
                    "avg_entry": p.avg_entry,
                    "last_price": p.last_price,
                    "stop_loss": p.stop_loss,
                    "take_profit": p.take_profit,
                    "unrealized_pnl": round(
                        (
                            (p.last_price - p.avg_entry)
                            if p.side == "BUY"
                            else (p.avg_entry - p.last_price)
                        )
                        * p.qty,
                        2,
                    ),
                }
                for p in positions
            ],
            "recent_orders": [
                {
                    "client_order_id": o.client_order_id,
                    "ticker": o.ticker,
                    "side": o.side,
                    "strategy": o.strategy,
                    "state": o.state,
                    "broker": o.broker,
                    "qty": o.qty,
                    "proposed_entry": o.proposed_entry,
                    "fill_price": o.fill_price,
                    "stop_loss": o.stop_loss,
                    "take_profit": o.take_profit,
                    "risk_fraction_applied": o.risk_fraction_applied,
                    "risk_dollars": o.risk_dollars,
                    "rejection_reason": o.rejection_reason,
                    "audit_entry_sha256": o.audit_entry_sha256,
                    "created_at": o.created_at.isoformat(),
                }
                for o in orders
            ],
        }

    @app_instance.get("/api/v1/ticker/{ticker}")
    async def get_ticker_detail(ticker: str, request: Request) -> dict[str, Any]:
        sym = ticker.upper()
        if sym not in WATCHLIST_BY_TICKER:
            raise HTTPException(status_code=404, detail=f"Ticker {sym} is not in watchlist")
        asset = WATCHLIST_BY_TICKER[sym]
        sf = request.app.state.session_factory
        async with sf() as session:
            bars = list(
                (
                    await session.execute(
                        select(OhlcvBar)
                        .where(OhlcvBar.ticker == sym)
                        .order_by(desc(OhlcvBar.ts))
                        .limit(60)
                    )
                )
                .scalars()
                .all()
            )
            bars.reverse()
            filings = list(
                (
                    await session.execute(
                        select(SecCatalystFiling)
                        .where(SecCatalystFiling.ticker == sym)
                        .order_by(desc(SecCatalystFiling.filed_at))
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )
            thesis = (
                await session.execute(
                    select(AgentThesisRecord)
                    .where(AgentThesisRecord.ticker == sym)
                    .order_by(desc(AgentThesisRecord.id))
                    .limit(1)
                )
            ).scalar_one_or_none()
            vol_snap = (
                await session.execute(
                    select(OptionsVolSnapshot)
                    .where(OptionsVolSnapshot.ticker == sym)
                    .order_by(desc(OptionsVolSnapshot.ts))
                    .limit(1)
                )
            ).scalar_one_or_none()

        return {
            "ticker": sym,
            "company": asset.company,
            "sector": asset.sector,
            "cik10": asset.cik10,
            "bars": [
                {
                    "ts": b.ts.isoformat(),
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "vwap_bar": b.vwap_bar,
                    "source_provider": b.source_provider,
                }
                for b in bars
            ],
            "filings": [
                {
                    "accession_number": f.accession_number,
                    "form_type": f.form_type,
                    "filed_at": f.filed_at.strftime("%Y-%m-%d"),
                    "items": f.items,
                    "summary_headline": f.summary_headline,
                    "source_url": f.source_url,
                }
                for f in filings
            ],
            "volatility": {
                "atm_iv": vol_snap.atm_iv if vol_snap else None,
                "realized_vol_20d": vol_snap.realized_vol_20d if vol_snap else None,
                "iv_rv_spread": vol_snap.iv_rv_spread if vol_snap else None,
                "put_call_ratio": vol_snap.put_call_ratio if vol_snap else None,
                "vix_level": vol_snap.vix_level if vol_snap else None,
                "source_provider": vol_snap.source_provider if vol_snap else "none",
            },
            "thesis": {
                "cycle_id": thesis.cycle_id,
                "regime": thesis.regime,
                "volume_zscore": thesis.volume_zscore,
                "price_zscore": thesis.price_zscore,
                "realized_vol": thesis.realized_vol,
                "implied_vol": thesis.implied_vol,
                "catalyst_summary": thesis.catalyst_summary,
                "citations": thesis.citations_json,
                "proposal_side": thesis.proposal_side,
                "strategy": thesis.strategy,
                "entry_price": thesis.entry_price,
                "stop_loss": thesis.stop_loss,
                "take_profit": thesis.take_profit,
                "confidence": thesis.confidence,
                "phase": thesis.phase,
            }
            if thesis
            else None,
        }

    @app_instance.post("/api/v1/cycle/run")
    async def run_cycle_endpoint(body: CycleRunRequest, request: Request) -> dict[str, Any]:
        summary = await run_research_and_trade_cycle(
            engine=request.app.state.engine,
            session_factory=request.app.state.session_factory,
            settings=request.app.state.settings,
            tickers=body.tickers,
            allow_live_network=body.allow_live_network,
            asyncpg_pool=request.app.state.asyncpg_pool,
        )
        return {
            "cycle_id": summary.cycle_id,
            "tickers_processed": summary.ingestion.tickers_processed,
            "bars_upserted": summary.ingestion.bars_upserted,
            "filings_upserted": summary.ingestion.filings_upserted,
            "vix_level": summary.ingestion.vix_level,
            "live_tickers": summary.ingestion.live_tickers,
            "fixture_tickers": summary.ingestion.fixture_tickers,
            "theses_created": summary.theses_created,
            "orders_filled": summary.orders_filled,
            "orders_rejected": summary.orders_rejected,
            "brackets_closed": summary.brackets_closed,
            "final_equity": summary.final_equity,
            "drawdown_pct": summary.drawdown_pct,
            "circuit_breaker_tripped": summary.circuit_breaker_tripped,
        }

    @app_instance.post("/api/v1/orders/propose")
    async def propose_order(body: ManualProposalRequest, request: Request) -> dict[str, Any]:
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        stop_dist = abs(body.entry_price - body.stop_loss)
        reward_dist = abs(body.take_profit - body.entry_price)
        rr = (reward_dist / stop_dist) if stop_dist > 0 else 0.0
        try:
            proposal = TradeProposal(
                ticker=body.ticker.upper(),
                side=body.side,
                strategy=body.strategy,
                entry_price=body.entry_price,
                stop_loss=body.stop_loss,
                take_profit=body.take_profit,
                confidence=body.confidence,
                win_prob_est=body.win_prob_est,
                reward_risk_ratio=round(rr, 3),
                price_zscore=0.0,
                iv_rv_spread=0.0,
                rationale=body.rationale,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        async with sf() as session:
            async with session.begin():
                decision, receipt_info = await evaluate_manual_proposal(
                    session=session, settings=cfg, proposal=proposal
                )
        return {
            "approved": decision.approved,
            "guardrail_violation": decision.guardrail_violation,
            "qty": decision.qty,
            "kelly_raw": decision.kelly_raw,
            "risk_fraction_applied": decision.risk_fraction_applied,
            "risk_dollars": decision.risk_dollars,
            "notional_dollars": decision.notional_dollars,
            "drawdown_pct": decision.drawdown_pct,
            "rejection_reason": decision.rejection_reason,
            "checks": decision.checks,
            "execution": receipt_info,
        }

    @app_instance.post("/api/v1/portfolio/simulate-drawdown")
    async def simulate_drawdown(body: DrawdownSimRequest, request: Request) -> dict[str, Any]:
        """Inject a controlled drawdown test so founders can verify the 5% circuit breaker."""
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        async with sf() as session:
            async with session.begin():
                portfolio = (
                    await session.execute(
                        select(PortfolioState).where(PortfolioState.account_id == "primary")
                    )
                ).scalar_one()
                peak = max(float(portfolio.peak_equity), float(portfolio.total_equity), 1.0)
                portfolio.peak_equity = peak
                new_eq = round(peak * (1.0 - body.drawdown_pct), 2)
                portfolio.total_equity = new_eq
                portfolio.cash = min(float(portfolio.cash), new_eq)
                tripped = body.drawdown_pct >= cfg.max_drawdown_pct
                portfolio.circuit_breaker_tripped = tripped
                portfolio.circuit_breaker_reason = (
                    f"Simulated drawdown test: {body.drawdown_pct * 100.0:.2f}% "
                    f">= {cfg.max_drawdown_pct * 100.0:.2f}% threshold"
                    if tripped
                    else ""
                )
                entry = await append_audit_entry(
                    session,
                    cycle_id="SIM-DRAWDOWN",
                    ticker="PORTFOLIO",
                    actor="risk_stress_test",
                    event_type="DRAWDOWN_BREACH_SIMULATED",
                    phase_before="IDLE",
                    phase_after="HALTED_CIRCUIT_BREAKER" if tripped else "IDLE",
                    guardrail_violation=tripped,
                    prompt_or_input_json={"simulated_drawdown_pct": body.drawdown_pct},
                    output_json={
                        "total_equity": portfolio.total_equity,
                        "peak_equity": portfolio.peak_equity,
                        "circuit_breaker_tripped": tripped,
                    },
                )
        return {
            "total_equity": new_eq,
            "peak_equity": peak,
            "drawdown_pct": body.drawdown_pct,
            "circuit_breaker_tripped": tripped,
            "audit_entry_sha256": entry.entry_sha256,
        }

    @app_instance.post("/api/v1/portfolio/reset")
    async def reset_portfolio(request: Request) -> dict[str, Any]:
        """Reset paper cash/positions/breaker back to initial capital while keeping audit log."""
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        async with sf() as session:
            async with session.begin():
                portfolio = (
                    await session.execute(
                        select(PortfolioState).where(PortfolioState.account_id == "primary")
                    )
                ).scalar_one()
                positions = (
                    (
                        await session.execute(
                            select(PositionRecord).where(PositionRecord.account_id == "primary")
                        )
                    )
                    .scalars()
                    .all()
                )
                for pos in positions:
                    await session.delete(pos)

                portfolio.cash = cfg.initial_capital
                portfolio.total_equity = cfg.initial_capital
                portfolio.peak_equity = cfg.initial_capital
                portfolio.realized_pnl = 0.0
                portfolio.unrealized_pnl = 0.0
                portfolio.circuit_breaker_tripped = False
                portfolio.circuit_breaker_reason = ""
                entry = await append_audit_entry(
                    session,
                    cycle_id="PORTFOLIO-RESET",
                    ticker="PORTFOLIO",
                    actor="founder_desk",
                    event_type="PORTFOLIO_RESET",
                    phase_before="HALTED_CIRCUIT_BREAKER",
                    phase_after="IDLE",
                    guardrail_violation=False,
                    prompt_or_input_json={"initial_capital": cfg.initial_capital},
                    output_json={"cash": portfolio.cash, "circuit_breaker_tripped": False},
                )
        return {
            "status": "reset",
            "initial_capital": cfg.initial_capital,
            "audit_entry_sha256": entry.entry_sha256,
        }

    @app_instance.get("/api/v1/audit/ledger")
    async def get_audit_ledger(request: Request, limit: int = 50) -> dict[str, Any]:
        sf = request.app.state.session_factory
        bounded = max(1, min(limit, 200))
        async with sf() as session:
            rows = list(
                (
                    await session.execute(
                        select(AuditLedgerEntry).order_by(desc(AuditLedgerEntry.seq)).limit(bounded)
                    )
                )
                .scalars()
                .all()
            )
        return {
            "entries": [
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
        }

    @app_instance.get("/api/v1/audit/verify")
    async def verify_audit_endpoint(request: Request) -> dict[str, Any]:
        sf = request.app.state.session_factory
        async with sf() as session:
            report = await verify_db_audit_chain(session)
        return {
            "verified": report.verified,
            "entry_count": report.entry_count,
            "head_seq": report.head_seq,
            "head_sha256": report.head_sha256,
            "errors": report.errors,
        }

    @app_instance.post("/api/v1/snapshots/export")
    async def export_snapshot_endpoint(request: Request) -> dict[str, Any]:
        sf = request.app.state.session_factory
        cfg: Settings = request.app.state.settings
        async with sf() as session:
            res = await export_daily_snapshots(session, cfg)
        return {
            "bars_parquet_path": res.bars_parquet_path,
            "audit_parquet_path": res.audit_parquet_path,
            "audit_jsonl_path": res.audit_jsonl_path,
            "bars_rows": res.bars_rows,
            "audit_rows": res.audit_rows,
            "s3_uris": res.s3_uris,
        }

    @app_instance.post("/api/v1/webhooks/telegram")
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> JSONResponse:
        cfg: Settings = request.app.state.settings
        if (
            cfg.telegram_webhook_secret
            and x_telegram_bot_api_secret_token != cfg.telegram_webhook_secret
        ):
            raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")

        payload = await request.json()
        message = payload.get("message") or payload.get("edited_message") or {}
        text = str(message.get("text") or "/help")
        chat_id = (message.get("chat") or {}).get("id")

        reply_text = await handle_telegram_command(
            text=text,
            engine=request.app.state.engine,
            session_factory=request.app.state.session_factory,
            settings=cfg,
            asyncpg_pool=request.app.state.asyncpg_pool,
        )
        if chat_id is not None and cfg.telegram_bot_token:
            await send_telegram_reply(cfg.telegram_bot_token, chat_id, reply_text)

        return JSONResponse({"ok": True, "reply": reply_text})

    return app_instance


app = create_app()
