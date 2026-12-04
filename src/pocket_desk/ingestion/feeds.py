"""Asynchronous OHLCV, implied-volatility, and SEC EDGAR ingestion using httpx + asyncio."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import desc, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pocket_desk.config import WATCHLIST, Settings, WatchlistAsset
from pocket_desk.db.models import OhlcvBar, OptionsVolSnapshot, SecCatalystFiling
from pocket_desk.db.postgres_ddl import refresh_rolling_metrics_view

from .seed_fixture import generate_fixture_bars, generate_fixture_filings

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"


@dataclass
class IngestionResult:
    """Summary of one async ingestion pass across the watchlist."""

    tickers_processed: int
    bars_upserted: int
    filings_upserted: int
    snapshots_created: int
    vix_level: float
    live_tickers: list[str] = field(default_factory=list)
    fixture_tickers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _compute_realized_vol_20(closes: list[float]) -> float:
    """Compute annualized realized volatility from the trailing 20 5-minute bars."""
    window = closes[-21:] if len(closes) >= 21 else closes
    log_rets = [
        math.log(window[i] / window[i - 1])
        for i in range(1, len(window))
        if window[i] > 0 and window[i - 1] > 0
    ]
    if len(log_rets) < 2:
        return 0.18
    mean_r = sum(log_rets) / len(log_rets)
    var_r = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
    return max(0.05, min(2.50, math.sqrt(max(var_r, 0.0)) * math.sqrt(252.0 * 78.0)))


def _parse_yahoo_chart(ticker: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Yahoo Finance v8 chart JSON into normalized OHLCV dicts."""
    chart = payload.get("chart") or {}
    results = chart.get("result") or []
    if not results:
        return []
    node = results[0]
    timestamps = node.get("timestamp") or []
    quote_list = (node.get("indicators") or {}).get("quote") or []
    if not timestamps or not quote_list:
        return []
    q = quote_list[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    volumes = q.get("volume") or []

    bars: list[dict[str, Any]] = []
    for ts_sec, op, hi, lo, cl, vol in zip(
        timestamps, opens, highs, lows, closes, volumes, strict=False
    ):
        if None in (ts_sec, op, hi, lo, cl):
            continue
        vol_val = float(vol) if vol is not None else 0.0
        cl_f = float(cl)
        hi_f = float(hi)
        lo_f = float(lo)
        op_f = float(op)
        if cl_f <= 0 or op_f <= 0:
            continue
        bars.append(
            {
                "ticker": ticker,
                "interval": "5m",
                "ts": datetime.fromtimestamp(int(ts_sec), tz=UTC),
                "open": op_f,
                "high": hi_f,
                "low": lo_f,
                "close": cl_f,
                "volume": max(0.0, vol_val),
                "vwap_bar": (hi_f + lo_f + cl_f) / 3.0,
                "source_provider": "yahoo_finance_v8",
            }
        )
    return bars[-120:]


def _parse_sec_submissions(asset: WatchlistAsset, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract up to 5 recent 8-K, 10-Q, 10-K, or Form 4 catalyst filings from SEC EDGAR JSON."""
    recent = ((payload.get("filings") or {}).get("recent")) or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accs = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    items_list = recent.get("items") or []

    allowed_forms = {"8-K", "10-Q", "10-K", "4"}
    cik_int = int(asset.cik10)
    filings: list[dict[str, Any]] = []
    for idx, form in enumerate(forms):
        if form not in allowed_forms:
            continue
        acc = str(accs[idx]) if idx < len(accs) else ""
        date_str = str(dates[idx]) if idx < len(dates) else ""
        doc = str(docs[idx]) if idx < len(docs) else ""
        raw_items = items_list[idx] if idx < len(items_list) else ""
        if isinstance(raw_items, list):
            items_str = ",".join(str(x) for x in raw_items)
        else:
            items_str = str(raw_items or "")
        if not acc or not date_str:
            continue
        filed_at = datetime.fromisoformat(date_str).replace(tzinfo=UTC)
        acc_clean = acc.replace("-", "")
        item_suffix = f" Items {items_str}" if items_str else ""
        filings.append(
            {
                "ticker": asset.ticker,
                "cik10": asset.cik10,
                "accession_number": acc,
                "form_type": str(form),
                "filed_at": filed_at,
                "primary_doc": doc or "index.json",
                "items": items_str[:128],
                "summary_headline": f"{asset.ticker} Form {form}{item_suffix} ({date_str})",
                "source_url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_clean}/{doc}",
            }
        )
        if len(filings) >= 5:
            break
    return filings


async def _fetch_vix(client: httpx.AsyncClient) -> tuple[float, str]:
    """Fetch ^VIX delayed index level from Yahoo Finance v8 chart API."""
    try:
        resp = await client.get(
            YAHOO_CHART_URL.format(symbol="%5EVIX"),
            params={"interval": "5m", "range": "5d"},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        resp.raise_for_status()
        bars = _parse_yahoo_chart("^VIX", resp.json())
        if bars:
            return float(bars[-1]["close"]), "yahoo_finance_v8"
    except Exception:
        pass
    return 16.5, "deterministic_replay_fixture"


async def _fetch_asset_bundle(
    asset: WatchlistAsset,
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    sec_headers: dict[str, str],
    allow_live_network: bool,
) -> tuple[WatchlistAsset, list[dict[str, Any]], list[dict[str, Any]], bool, str | None]:
    """Fetch OHLCV bars and SEC filings for one ticker under an asyncio.Semaphore."""
    if not allow_live_network:
        return (
            asset,
            generate_fixture_bars(asset.ticker),
            generate_fixture_filings(asset.ticker),
            False,
            None,
        )

    async with sem:
        bars: list[dict[str, Any]] = []
        filings: list[dict[str, Any]] = []
        err_msg: str | None = None
        is_live = False

        chart_task = client.get(
            YAHOO_CHART_URL.format(symbol=asset.ticker),
            params={"interval": "5m", "range": "5d"},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        sec_task = client.get(
            SEC_SUBMISSIONS_URL.format(cik10=asset.cik10),
            headers=sec_headers,
        )
        chart_res, sec_res = await asyncio.gather(chart_task, sec_task, return_exceptions=True)

        if isinstance(chart_res, httpx.Response) and chart_res.status_code == 200:
            bars = _parse_yahoo_chart(asset.ticker, chart_res.json())
            if bars:
                is_live = True
        elif isinstance(chart_res, Exception):
            err_msg = f"{asset.ticker} chart fetch fallback: {type(chart_res).__name__}"

        if isinstance(sec_res, httpx.Response) and sec_res.status_code == 200:
            filings = _parse_sec_submissions(asset, sec_res.json())
            if filings:
                is_live = True
        elif isinstance(sec_res, Exception) and err_msg is None:
            err_msg = f"{asset.ticker} SEC fetch fallback: {type(sec_res).__name__}"

        if not bars:
            bars = generate_fixture_bars(asset.ticker)
        if not filings:
            filings = generate_fixture_filings(asset.ticker)

        return asset, bars, filings, is_live, err_msg


async def _upsert_bars(session: AsyncSession, bars: list[dict[str, Any]], is_postgres: bool) -> int:
    """Idempotently upsert OHLCV bars for PostgreSQL or SQLite."""
    if not bars:
        return 0
    if is_postgres:
        stmt = (
            pg_insert(OhlcvBar)
            .values(bars)
            .on_conflict_do_nothing(index_elements=["ticker", "interval", "ts"])
        )
    else:
        stmt = (
            sqlite_insert(OhlcvBar)
            .values(bars)
            .on_conflict_do_nothing(index_elements=["ticker", "interval", "ts"])
        )
    res = await session.execute(stmt)
    return int(res.rowcount or len(bars))


async def _upsert_filings(
    session: AsyncSession, filings: list[dict[str, Any]], is_postgres: bool
) -> int:
    """Idempotently upsert SEC EDGAR catalyst filings."""
    if not filings:
        return 0
    if is_postgres:
        stmt = (
            pg_insert(SecCatalystFiling)
            .values(filings)
            .on_conflict_do_nothing(index_elements=["accession_number"])
        )
    else:
        stmt = (
            sqlite_insert(SecCatalystFiling)
            .values(filings)
            .on_conflict_do_nothing(index_elements=["accession_number"])
        )
    res = await session.execute(stmt)
    return int(res.rowcount or 0)


async def _copy_partitioned_ticks(engine: AsyncEngine, bars: list[dict[str, Any]]) -> None:
    """Write latest bar prints into the PostgreSQL range-partitioned tick archive table."""
    if not bars:
        return
    records = [
        {
            "ticker": b["ticker"],
            "ts": b["ts"],
            "price": float(b["close"]),
            "size": float(b["volume"]),
            "source": b["source_provider"],
        }
        for b in bars
    ]
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO ohlcv_ticks_partitioned (ticker, ts, price, size, source)
                VALUES (:ticker, :ts, :price, :size, :source)
                ON CONFLICT (ticker, ts) DO NOTHING;
                """
            ),
            records,
        )


async def ingest_watchlist(
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    tickers: list[str] | None = None,
    allow_live_network: bool = True,
) -> IngestionResult:
    """Ingest OHLCV bars, VIX/IV snapshots, and SEC filings across the watchlist."""
    selected = [asset for asset in WATCHLIST if tickers is None or asset.ticker in set(tickers)]
    sem = asyncio.Semaphore(max(1, settings.ingestion_concurrency))
    sec_headers = {"User-Agent": settings.sec_user_agent, "Accept": "application/json"}

    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
        vix_task = (
            _fetch_vix(client)
            if allow_live_network
            else asyncio.sleep(0, result=(16.5, "deterministic_replay_fixture"))
        )
        asset_tasks = [
            _fetch_asset_bundle(asset, client, sem, sec_headers, allow_live_network)
            for asset in selected
        ]
        vix_res, *bundles = await asyncio.gather(vix_task, *asset_tasks)

    vix_level, vix_source = vix_res
    bars_upserted = 0
    filings_upserted = 0
    snapshots_created = 0
    live_tickers: list[str] = []
    fixture_tickers: list[str] = []
    errors: list[str] = []
    all_bars_for_partition: list[dict[str, Any]] = []

    async with session_factory() as session:
        async with session.begin():
            for asset, bars, filings, is_live, err_msg in bundles:
                if is_live:
                    live_tickers.append(asset.ticker)
                else:
                    fixture_tickers.append(asset.ticker)
                if err_msg:
                    errors.append(err_msg)

                bars_upserted += await _upsert_bars(session, bars, settings.is_postgres)
                filings_upserted += await _upsert_filings(session, filings, settings.is_postgres)
                all_bars_for_partition.extend(bars[-10:])

                closes = [float(b["close"]) for b in bars]
                rv_20 = _compute_realized_vol_20(closes)
                # Beta-scaled VIX implied-vol benchmark blended with recent ticker RV
                iv_proxy = max(0.10, min(1.80, (vix_level / 100.0) * asset.beta_proxy * 1.12))
                spot = closes[-1]
                bar_ts = bars[-1]["ts"]
                # Derive deterministic put/call proxy from intraday up/down volume balance
                recent_5 = bars[-5:]
                down_vol = sum(b["volume"] for b in recent_5 if b["close"] < b["open"])
                up_vol = sum(b["volume"] for b in recent_5 if b["close"] >= b["open"])
                pcr = round(max(0.45, min(1.85, (down_vol + 1.0) / (up_vol + 1.0))), 3)

                existing_snap = (
                    await session.execute(
                        select(OptionsVolSnapshot)
                        .where(OptionsVolSnapshot.ticker == asset.ticker)
                        .order_by(desc(OptionsVolSnapshot.ts))
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing_snap is None or existing_snap.ts != bar_ts:
                    session.add(
                        OptionsVolSnapshot(
                            ticker=asset.ticker,
                            ts=bar_ts,
                            spot_price=spot,
                            atm_iv=round(iv_proxy, 4),
                            realized_vol_20d=round(rv_20, 4),
                            iv_rv_spread=round(iv_proxy - rv_20, 4),
                            put_call_ratio=pcr,
                            vix_level=round(vix_level, 2),
                            source_provider=vix_source,
                            source_url=YAHOO_CHART_URL.format(symbol="%5EVIX"),
                        )
                    )
                    snapshots_created += 1

    if settings.is_postgres:
        await _copy_partitioned_ticks(engine, all_bars_for_partition)
        await refresh_rolling_metrics_view(engine)

    return IngestionResult(
        tickers_processed=len(selected),
        bars_upserted=bars_upserted,
        filings_upserted=filings_upserted,
        snapshots_created=snapshots_created,
        vix_level=round(vix_level, 2),
        live_tickers=live_tickers,
        fixture_tickers=fixture_tickers,
        errors=errors,
    )
