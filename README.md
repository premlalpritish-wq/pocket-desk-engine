# pocket-desk-engine

Multi-agent financial research, deterministic non-LLM risk gatekeeper, and paper-trading execution engine accessible from a mobile-first pocket blotter or Telegram webhook.

## Live Demo & Local Execution

- **Static Snapshot UI (GitHub Pages)**: [https://premlalpritish-wq.github.io/pocket-desk-engine/](https://premlalpritish-wq.github.io/pocket-desk-engine/)
  - Serves an exported PostgreSQL 16 snapshot (`docs/data/live_snapshot.json`) paired with an in-browser deterministic Kelly/risk calculator and SHA-256 chain link check.
  - Append `?api=http://localhost:8000` (or any live FastAPI endpoint) to drive the live backend directly from the UI.
- **Full Live Stack (1-Command Docker Compose)**:
  ```bash
  docker compose up -d --build
  ```
  Boots PostgreSQL 16 (`db`), FastAPI (`api` on `http://localhost:8000`), and the background ingestion/snapshot worker (`worker`).

## Core Architecture

```mermaid
flowchart LR
    ING["Async Ingestion (asyncio + httpx + Semaphore(4))"] --> PG["PostgreSQL 16 (Unified SQLAlchemy asyncpg Pool, Partitions, MV)"]
    PG --> CAT["Catalyst & Regime Module (Deterministic Grounding + Optional OpenAI Polish)"]
    CAT --> SIG["Quantitative Signal Module (Deterministic Statistical Edge)"]
    SIG --> RISK["Non-LLM Risk Gatekeeper (Kelly + 2% Cap + 5% Breaker)"]
    RISK --> EXEC["Paper Matching Simulator / Alpaca Paper v2"]
    PG --> LED["SHA-256 Hash-Chained Audit Ledger (SELECT FOR UPDATE)"]
    CAT --> LED
    SIG --> LED
    RISK --> LED
    EXEC --> LED
    LED --> S3["PyArrow Parquet + JSONL -> AWS S3 Snapshots"]
    PG --> API["FastAPI + Mobile Blotter UI + Telegram Webhook"]
```

### 1. Async Ingestion & Unified PostgreSQL Data Layer
- **Concurrent Feeds (`src/pocket_desk/ingestion/feeds.py`)**: Pulls 5-minute intraday OHLCV bars, `^VIX` implied-volatility benchmarks, and official SEC EDGAR submissions (`8-K`, `10-Q`, `10-K`, `4`) across a 12-ticker liquid watchlist (`AAPL`, `MSFT`, `NVDA`, `AMZN`, `GOOGL`, `META`, `TSLA`, `AMD`, `AVGO`, `JPM`, `LLY`, `XOM`) using `asyncio.gather` bounded by `asyncio.Semaphore(4)`. Falls back per ticker to a clearly labeled `deterministic_replay_fixture` when offline.
- **Single Bounded SQLAlchemy `asyncpg` Pool (`src/pocket_desk/db/session.py`)**: Each process (`api` and `worker`) maintains one shared SQLAlchemy async engine (`AsyncAdaptedQueuePool`, `pool_size=10`, `max_overflow=20`) over the `postgresql+asyncpg://` driver so RDS connection usage remains predictable.
- **PostgreSQL Schema & DDL (`src/pocket_desk/db/models.py`, `postgres_ddl.py`)**:
  - Explicit composite `(ticker, ts DESC)` indexes on `ohlcv_bars`, `options_vol_snapshots`, `sec_catalyst_filings`, `agent_theses`, `orders`, and `audit_ledger`.
  - Monthly range-partitioned tick archive (`ohlcv_ticks_partitioned` with `PARTITION BY RANGE (ts)`), populated in batches via the shared SQLAlchemy async engine.
  - Materialized view `mv_rolling_vwap_vol` computing rolling 20-bar session VWAP, annualized realized volatility, and volume Z-scores, refreshed via `REFRESH MATERIALIZED VIEW CONCURRENTLY`.

### 2. Research Modules, Risk Gatekeeper & Cross-Process Audit Ledger
Adapts the deterministic state-machine and SHA-256 audit-ledger patterns from `hybrid-fedbatch-twin` and `machi-koro-2-digital-twin`:

- **Catalyst & Regime Module (`src/pocket_desk/agents/catalyst_agent.py`)**: Computes volume Z-score anomalies (`|z_vol| >= 1.5`) and classifies regimes (`VOL_EXPANSION`, `TREND_BREAKOUT`, `MEAN_REVERTING`, `QUIET_NORMAL`) deterministically. Every report attaches `GroundedCitation` objects and passes `verify_zero_hallucinated_numbers()`, rejecting any ungrounded numeric token with `CitationGroundingError`. When `OPENAI_API_KEY` is configured, `_optional_llm_polish()` optionally rewrites the summary prose and re-verifies every number against the citation list; with no API key set, zero external LLM inference runs.
- **Quantitative Signal Module (`src/pocket_desk/agents/quant_signal_agent.py`)**: 100% deterministic quantitative heuristics computing 20-bar VWAP Z-score mean reversion, volume-confirmed Donchian range breakouts, implied-vs-realized volatility dispersion, and 14-bar ATR brackets, returning a frozen Pydantic `TradeProposal`.
- **Deterministic Non-LLM Risk Gatekeeper (`src/pocket_desk/risk/gatekeeper.py`)**: Hard-coded Python guardrails enforcing:
  - **Max Drawdown Circuit Breaker**: Halts all new orders if `(peak_equity - total_equity) / peak_equity >= 0.05`.
  - **Pre-Trade Sanity Checks**: Watchlist membership, directional bracket geometry, stop distance bounds `[0.15%, 10.0%]`, reward/risk `>= 1.20`, confidence `>= 0.52`, and `20%` single-ticker notional concentration cap.
  - **Fractional Kelly + 2.00% Risk Cap**: Computes `f* = p - (1 - p) / b`, rejects non-positive `f*`, applies `0.25 * f*` clamped strictly to `0.02` equity risk per trade, and sizes integer shares with a 5 bps slippage buffer.
- **Cross-Process Serialization & Immutable Ledger (`src/pocket_desk/ledger/audit_chain.py`, `orchestrator.py`)**:
  - Cross-container safe on PostgreSQL using row-level `SELECT ... FOR UPDATE` without in-process `asyncio.Lock` wrappers.
  - Research/signal calculation runs completely outside any row lock; execution transactions enforce uniform lock ordering (`PortfolioState` before `AuditLedgerHead`) to prevent deadlocks between `api` and `worker`.
  - Append-only SHA-256 hash chain from `GENESIS_ENTRY_SHA256` (`"0" * 64`), protected on PostgreSQL by trigger `trg_audit_ledger_immutable` (`BEFORE UPDATE OR DELETE`) and verified via `GET /api/v1/audit/verify`.

## Local Development (`uv`)

```bash
uv sync --dev
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

### Telegram Webhook Commands

Configure your Telegram Bot webhook to `POST /api/v1/webhooks/telegram` (optionally setting `TELEGRAM_WEBHOOK_SECRET` and `TELEGRAM_BOT_TOKEN` in `.env`), or test locally with `curl`:

```bash
curl -s -X POST http://localhost:8000/api/v1/webhooks/telegram \
  -H "Content-Type: application/json" \
  -d '{"message": {"chat": {"id": 12345}, "text": "/status"}}'
```

Supported pocket commands: `/status`, `/scan`, `/theses`, `/risk`, `/verify`.

## AWS Reference Deployment (`infra/aws/ecs-task-def.json`)

[infra/aws/ecs-task-def.json](infra/aws/ecs-task-def.json) provides a **reference ECS Fargate task definition** co-locating `pocket-desk-api` and `pocket-desk-worker` with AWS Secrets Manager bindings (`DATABASE_URL`, `ALPACA_API_KEY`, `ALPACA_API_SECRET`, `TELEGRAM_BOT_TOKEN`), CloudWatch Logs, and an S3 snapshot bucket (`S3_SNAPSHOT_BUCKET`). Before registering the task definition, replace the `ACCOUNT_ID` placeholders, image URI, and region with your target AWS environment values.
