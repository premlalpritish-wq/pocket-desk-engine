"""SQLAlchemy 2.0 ORM models with explicit composite (ticker, timestamp DESC) indexes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base for all pocket-desk-engine tables."""


class OhlcvBar(Base):
    """Intraday/daily OHLCV candles indexed by (ticker, ts DESC)."""

    __tablename__ = "ohlcv_bars"
    __table_args__ = (
        UniqueConstraint("ticker", "interval", "ts", name="uq_ohlcv_ticker_interval_ts"),
        Index("ix_ohlcv_bars_ticker_ts_desc", "ticker", "ts", postgresql_ops={"ts": "DESC"}),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    interval: Mapped[str] = mapped_column(String(16), nullable=False, default="5m")
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    vwap_bar: Mapped[float] = mapped_column(Float, nullable=False)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class OptionsVolSnapshot(Base):
    """Implied vs. realized volatility snapshots indexed by (ticker, ts DESC)."""

    __tablename__ = "options_vol_snapshots"
    __table_args__ = (
        Index("ix_opt_snap_ticker_ts_desc", "ticker", "ts", postgresql_ops={"ts": "DESC"}),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    spot_price: Mapped[float] = mapped_column(Float, nullable=False)
    atm_iv: Mapped[float] = mapped_column(Float, nullable=False)
    realized_vol_20d: Mapped[float] = mapped_column(Float, nullable=False)
    iv_rv_spread: Mapped[float] = mapped_column(Float, nullable=False)
    put_call_ratio: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    vix_level: Mapped[float] = mapped_column(Float, nullable=False)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)


class SecCatalystFiling(Base):
    """SEC EDGAR filing catalyst metadata indexed by (ticker, filed_at DESC)."""

    __tablename__ = "sec_catalyst_filings"
    __table_args__ = (
        UniqueConstraint("accession_number", name="uq_sec_accession"),
        Index(
            "ix_sec_filings_ticker_filed_desc",
            "ticker",
            "filed_at",
            postgresql_ops={"filed_at": "DESC"},
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    cik10: Mapped[str] = mapped_column(String(16), nullable=False)
    accession_number: Mapped[str] = mapped_column(String(32), nullable=False)
    form_type: Mapped[str] = mapped_column(String(16), nullable=False)
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    primary_doc: Mapped[str] = mapped_column(String(256), nullable=False)
    items: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    summary_headline: Mapped[str] = mapped_column(String(512), nullable=False)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)


class AgentThesisRecord(Base):
    """Grounded catalyst + quant signal thesis snapshots indexed by (ticker, ts DESC)."""

    __tablename__ = "agent_theses"
    __table_args__ = (
        Index("ix_agent_theses_ticker_ts_desc", "ticker", "ts", postgresql_ops={"ts": "DESC"}),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cycle_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    regime: Mapped[str] = mapped_column(String(32), nullable=False)
    volume_zscore: Mapped[float] = mapped_column(Float, nullable=False)
    price_zscore: Mapped[float] = mapped_column(Float, nullable=False)
    realized_vol: Mapped[float] = mapped_column(Float, nullable=False)
    implied_vol: Mapped[float] = mapped_column(Float, nullable=False)
    catalyst_summary: Mapped[str] = mapped_column(Text, nullable=False)
    citations_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    proposal_side: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy: Mapped[str] = mapped_column(String(48), nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    stop_loss: Mapped[float] = mapped_column(Float, nullable=False)
    take_profit: Mapped[float] = mapped_column(Float, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)


class OrderRecord(Base):
    """Order lifecycle records indexed by (ticker, created_at DESC)."""

    __tablename__ = "orders"
    __table_args__ = (
        Index(
            "ix_orders_ticker_created_desc",
            "ticker",
            "created_at",
            postgresql_ops={"created_at": "DESC"},
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    cycle_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    strategy: Mapped[str] = mapped_column(String(48), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_order_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    proposed_entry: Mapped[float] = mapped_column(Float, nullable=False)
    fill_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_loss: Mapped[float] = mapped_column(Float, nullable=False)
    take_profit: Mapped[float] = mapped_column(Float, nullable=False)
    kelly_raw: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    risk_fraction_applied: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    risk_dollars: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rejection_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    audit_entry_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class PortfolioState(Base):
    """Single-row authoritative paper-desk portfolio & circuit-breaker state."""

    __tablename__ = "portfolio_state"

    account_id: Mapped[str] = mapped_column(String(32), primary_key=True, default="primary")
    initial_capital: Mapped[float] = mapped_column(Float, nullable=False, default=100_000.0)
    cash: Mapped[float] = mapped_column(Float, nullable=False, default=100_000.0)
    total_equity: Mapped[float] = mapped_column(Float, nullable=False, default=100_000.0)
    peak_equity: Mapped[float] = mapped_column(Float, nullable=False, default=100_000.0)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unrealized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    circuit_breaker_tripped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    circuit_breaker_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class PositionRecord(Base):
    """Open paper positions held by the primary portfolio."""

    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("account_id", "ticker", name="uq_account_ticker"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(32), nullable=False, default="primary")
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False, default="BUY")
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_entry: Mapped[float] = mapped_column(Float, nullable=False)
    stop_loss: Mapped[float] = mapped_column(Float, nullable=False)
    take_profit: Mapped[float] = mapped_column(Float, nullable=False)
    last_price: Mapped[float] = mapped_column(Float, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class AuditLedgerHead(Base):
    """Row-locked head pointer ensuring strictly linear SHA-256 chain appends under concurrency."""

    __tablename__ = "audit_ledger_head"

    ledger_id: Mapped[str] = mapped_column(String(32), primary_key=True, default="main")
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_entry_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class AuditLedgerEntry(Base):
    """Append-only SHA-256 hash-chained audit log for agent prompts, tools, risk, and orders."""

    __tablename__ = "audit_ledger"
    __table_args__ = (
        Index("ix_audit_ledger_cycle_seq", "cycle_id", "seq"),
        Index("ix_audit_ledger_ticker_ts_desc", "ticker", "ts", postgresql_ops={"ts": "DESC"}),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False, default="SYSTEM")
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ts_iso: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    phase_before: Mapped[str] = mapped_column(String(32), nullable=False)
    phase_after: Mapped[str] = mapped_column(String(32), nullable=False)
    guardrail_violation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prev_entry_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    prompt_or_input_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
