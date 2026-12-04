# pocket-desk-engine

Multi-agent financial research, deterministic non-LLM risk gatekeeper, and paper-trading execution engine accessible from a mobile-first pocket blotter or Telegram webhook.

## Live Demo Endpoints

- **Mobile Pocket App (GitHub Pages)**: [https://premlalpritish-wq.github.io/pocket-desk-engine/](https://premlalpritish-wq.github.io/pocket-desk-engine/) (loads the exported PostgreSQL snapshot with an in-browser deterministic Kelly/risk gatekeeper and SHA-256 chain verifier; append `?api=<https-backend-url>` to connect to a live backend).
- **Live PostgreSQL + FastAPI Tunnel (Active Demo Session)**: `https://textbooks-midnight-supervisor-improved.trycloudflare.com` (connected directly to PostgreSQL + `asyncpg` and live Yahoo Finance v8 / SEC EDGAR feeds; also usable via `https://premlalpritish-wq.github.io/pocket-desk-engine/?api=https://textbooks-midnight-supervisor-improved.trycloudflare.com`).

## Core Architecture

```mermaid
flowchart LR
    ING["Async Ingestion (asyncio + httpx + Semaphore(4))"] --> PG["PostgreSQL 16 (asyncpg pool, partitions, MV)"]
    PG --> CAT["Catalyst & Regime Agent (Citation Grounding)"]
    CAT --> SIG["Quantitative Signal Agent (TradeProposal)"]
    SIG --> RISK["Non-LLM Risk Gatekeeper (Kelly + 2% Cap + 5% Breaker)"]
    RISK --> EXEC["Paper Matching Simulator / Alpaca Paper v2"]
    PG --> LED["SHA-256 Hash-Chained Audit Ledger"]
    CAT --> LED
    SIG --> LED
    RISK --> LED
    EXEC --> LED
    LED --> S3["PyArrow Parquet + JSONL -> AWS S3 Snapshots"]
    PG --> API["FastAPI + Mobile Blotter UI + Telegram Webhook"]
```

### 1. Async Ingestion & PostgreSQL Data Layer
- **Concurrent Feeds (`src/pocket_desk/ingestion/feeds.py`)**: Pulls 5-minute intraday OHLCV candles, `^VIX` implied-volatility benchmarks, and official SEC EDGAR submissions (`8-K`, `10-Q`, `10-K`, `4`) for a 12-ticker liquid watchlist (`AAPL`, `MSFT`, `NVDA`, `AMZN`, `GOOGL`, `META`, `TSLA`, `AMD`, `AVGO`, `JPM`, `LLY`, `XOM`) using `asyncio.gather` bounded by `asyncio.Semaphore(4)`. Falls back per ticker to a clearly labeled `deterministic_replay_fixture` when offline.
- **PostgreSQL + `asyncpg` (`src/pocket_desk/db/`)**:
  - Explicit composite `(ticker, ts DESC)` indexes on `ohlcv_bars`, `options_vol_snapshots`, `sec_catalyst_filings`, `agent_theses`, `orders`, and `audit_ledger`.
  - Monthly range-partitioned tick archive (`ohlcv_ticks_partitioned` with `PARTITION BY RANGE (ts)`), populated via direct `asyncpg.Pool.executemany`.
  - Materialized view `mv_rolling_vwap_vol` computing rolling 20-bar session VWAP, annualized realized volatility, and volume Z-scores, refreshed via `REFRESH MATERIALIZED VIEW CONCURRENTLY`.

### 2. Stateful Multi-Agent Research & Deterministic Risk Graph
Reuses the deterministic state-machine and cryptographic audit-ledger patterns built in `hybrid-fedbatch-twin` and `machi-koro-2-digital-twin`:

- **Catalyst & Regime Agent (`src/pocket_desk/agents/catalyst_agent.py`)**: Detects volume anomalies (`|z_vol| >= 1.5`) and volatility regimes (`VOL_EXPANSION`, `TREND_BREAKOUT`, `MEAN_REVERTING`, `QUIET_NORMAL`). Enforces `verify_zero_hallucinated_numbers()` against `GroundedCitation` objects, raising `CitationGroundingError` if any numeric token is absent from the source citations.
- **Quantitative Signal Agent (`src/pocket_desk/agents/quant_signal_agent.py`)**: Computes 20-bar VWAP Z-score mean reversion, volume-confirmed Donchian momentum breakouts, and implied-vs-realized volatility dispersion edge, outputting a frozen Pydantic `TradeProposal`.
- **Deterministic Non-LLM Risk Gatekeeper (`src/pocket_desk/risk/gatekeeper.py`)**: Hard-coded Python guardrails under row-level `SELECT ... FOR UPDATE` portfolio locking:
  - **Max Drawdown Circuit Breaker**: Halts all new orders if `(peak_equity - total_equity) / peak_equity >= 0.05`.
  - **Pre-Trade Sanity Checks**: Watchlist membership, directional bracket geometry, stop distance bounds `[0.15%, 10.0%]`, reward/risk `>= 1.20`, confidence `>= 0.52`, and `20%` single-ticker notional concentration cap.
  - **Fractional Kelly + 2.00% Risk Cap**: Computes `f* = p - (1 - p) / b`, rejects non-positive `f*`, applies `0.25 * f*` clamped strictly to `0.02` equity risk per trade, and sizes integer shares with a 5 bps slippage buffer.
- **Immutable SHA-256 Audit Ledger (`src/pocket_desk/ledger/audit_chain.py`)**: Appends every ingestion batch, agent prompt/output, risk decision, and fill into an append-only hash chain from `GENESIS_ENTRY_SHA256` (`"0" * 64`), protected on PostgreSQL by `BEFORE UPDATE OR DELETE` trigger `trg_audit_ledger_immutable` and verified via `GET /api/v1/audit/verify`.

## Quickstart (One-Command Docker Stack)

```bash
docker compose up -d --build
```

This boots PostgreSQL 16 (`db`), FastAPI (`api` on `http://localhost:8000`), and the background research/snapshot worker (`worker`).

### Local Development (`uv`)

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

## AWS Deployment (ECS Fargate + ALB + RDS PostgreSQL + S3)

Deployment manifests are located in:
- [infra/aws/ecs-task-def.json](infra/aws/ecs-task-def.json): Fargate task definition running `pocket-desk-api` and `pocket-desk-worker` with Secrets Manager bindings and CloudWatch logging.
- [infra/terraform/main.tf](infra/terraform/main.tf): VPC, public/private subnets, Application Load Balancer (`/health`), ECS Fargate cluster and service, encrypted RDS PostgreSQL 16 (`db.t4g.micro`), and versioned/encrypted S3 bucket for daily Parquet + JSONL audit snapshots.

```bash
cd infra/terraform
terraform init
terraform apply \
  -var="container_image=<ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com/pocket-desk-engine:latest" \
  -var="db_password=<STRONG_PASSWORD>" \
  -var="snapshot_bucket_name=pocket-desk-snapshots-prod"
```
