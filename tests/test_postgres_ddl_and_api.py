"""Integration tests for FastAPI endpoints, Telegram webhook, Parquet export, and PostgreSQL DDL."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pyarrow.parquet as pq
import pytest
from sqlalchemy import text

from pocket_desk.api import create_app

ROOT = Path(__file__).resolve().parent.parent


async def test_api_cycle_risk_webhook_and_parquet_export(db_bundle) -> None:
    settings, _, _ = db_bundle
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            cycle_resp = await client.post(
                "/api/v1/cycle/run",
                json={"tickers": ["AAPL", "MSFT", "NVDA"], "allow_live_network": False},
            )
            assert cycle_resp.status_code == 200
            cyc = cycle_resp.json()
            assert cyc["tickers_processed"] == 3
            assert cyc["bars_upserted"] > 0
            assert cyc["theses_created"] == 3

            ov = await client.get("/api/v1/overview")
            assert ov.status_code == 200
            ov_data = ov.json()
            assert len(ov_data["watchlist"]) == 12
            assert ov_data["audit_chain"]["verified"] is True

            detail = await client.get("/api/v1/ticker/AAPL")
            assert detail.status_code == 200
            assert len(detail.json()["bars"]) > 0

            # Manual ticket submission on a fresh watchlist ticker (JPM)
            prop_resp = await client.post(
                "/api/v1/orders/propose",
                json={
                    "ticker": "JPM",
                    "side": "BUY",
                    "strategy": "ZSCORE_MEAN_REVERSION",
                    "entry_price": 240.0,
                    "stop_loss": 235.0,
                    "take_profit": 250.0,
                    "confidence": 0.72,
                    "win_prob_est": 0.60,
                },
            )
            assert prop_resp.status_code == 200
            assert prop_resp.json()["approved"] is True

            # Drawdown breach simulation halts subsequent trades
            sim_resp = await client.post(
                "/api/v1/portfolio/simulate-drawdown", json={"drawdown_pct": 0.055}
            )
            assert sim_resp.status_code == 200
            assert sim_resp.json()["circuit_breaker_tripped"] is True

            blocked_resp = await client.post(
                "/api/v1/orders/propose",
                json={
                    "ticker": "MSFT",
                    "side": "BUY",
                    "strategy": "MOMENTUM_BREAKOUT",
                    "entry_price": 420.0,
                    "stop_loss": 412.0,
                    "take_profit": 436.0,
                    "confidence": 0.75,
                    "win_prob_est": 0.62,
                },
            )
            assert blocked_resp.status_code == 200
            assert blocked_resp.json()["approved"] is False
            assert "CIRCUIT_BREAKER_TRIPPED" in blocked_resp.json()["rejection_reason"]

            reset_resp = await client.post("/api/v1/portfolio/reset", json={})
            assert reset_resp.status_code == 200

            # Telegram webhook commands
            for cmd_text, expected in (
                ("/status", "Pocket Desk Status"),
                ("/theses", "Latest Grounded Theses"),
                ("/risk", "Latest Risk Gatekeeper Decisions"),
                ("/verify", "VERIFIED"),
            ):
                tg = await client.post(
                    "/api/v1/webhooks/telegram",
                    json={"message": {"chat": {"id": 12345}, "text": cmd_text}},
                )
                assert tg.status_code == 200
                assert expected in tg.json()["reply"]

            # Parquet + JSONL snapshot export
            snap = await client.post("/api/v1/snapshots/export", json={})
            assert snap.status_code == 200
            snap_data = snap.json()
            assert Path(snap_data["bars_parquet_path"]).exists()
            assert Path(snap_data["audit_parquet_path"]).exists()
            assert Path(snap_data["audit_jsonl_path"]).exists()
            table = pq.read_table(snap_data["audit_parquet_path"])
            assert table.num_rows == snap_data["audit_rows"]

            verify = await client.get("/api/v1/audit/verify")
            assert verify.status_code == 200
            assert verify.json()["verified"] is True


async def test_postgres_indexes_partitions_mv_and_immutability_trigger(db_bundle) -> None:
    settings, engine, _ = db_bundle
    if not settings.is_postgres:
        pytest.skip("PostgreSQL-only DDL check; skipped on SQLite.")

    async with engine.connect() as conn:
        idx_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_indexes "
                    "WHERE indexname = 'ix_ohlcv_bars_ticker_ts_desc';"
                )
            )
        ).scalar_one()
        assert idx_count == 1

        part_rel = (
            await conn.execute(
                text(
                    "SELECT relkind::text FROM pg_class WHERE relname = 'ohlcv_ticks_partitioned';"
                )
            )
        ).scalar_one()
        assert str(part_rel) == "p"

        mv_count = (
            await conn.execute(
                text("SELECT COUNT(*) FROM pg_matviews WHERE matviewname = 'mv_rolling_vwap_vol';")
            )
        ).scalar_one()
        assert mv_count == 1

    # Verify partitioned tick inserts via unified pool and trigger immutability on audit_ledger
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await client.post(
                "/api/v1/cycle/run",
                json={"tickers": ["AAPL"], "allow_live_network": False},
            )

    async with engine.connect() as conn:
        tick_count = (
            await conn.execute(text("SELECT COUNT(*) FROM ohlcv_ticks_partitioned;"))
        ).scalar_one()
        assert int(tick_count) > 0

    with pytest.raises(Exception, match="immutable"):
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM audit_ledger WHERE seq = 1;"))


def test_ecs_task_definition_is_valid_json() -> None:
    task_def_path = ROOT / "infra" / "aws" / "ecs-task-def.json"
    doc = json.loads(task_def_path.read_text(encoding="utf-8"))
    assert doc["family"] == "pocket-desk-engine"
    names = {c["name"] for c in doc["containerDefinitions"]}
    assert {"pocket-desk-api", "pocket-desk-worker"} <= names
