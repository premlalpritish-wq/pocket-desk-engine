"""Deterministic, explicitly labeled fallback OHLCV bars and SEC filings for offline/CI runs."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from pocket_desk.config import WATCHLIST_BY_TICKER

_ANCHOR_PRICES: dict[str, float] = {
    "AAPL": 236.40,
    "MSFT": 428.90,
    "NVDA": 141.25,
    "AMZN": 212.60,
    "GOOGL": 176.80,
    "META": 592.15,
    "TSLA": 348.50,
    "AMD": 139.40,
    "AVGO": 172.30,
    "JPM": 244.10,
    "LLY": 814.70,
    "XOM": 117.85,
}


def generate_fixture_bars(
    ticker: str,
    *,
    n_bars: int = 78,
    end_ts: datetime | None = None,
) -> list[dict[str, Any]]:
    """Generate deterministic 5-minute OHLCV candles tagged as deterministic_replay_fixture."""
    anchor = _ANCHOR_PRICES.get(ticker, 150.0)
    asset = WATCHLIST_BY_TICKER.get(ticker)
    vol_scale = 0.0022 * (asset.beta_proxy if asset else 1.1)
    end_dt = (end_ts or datetime.now(UTC)).replace(second=0, microsecond=0)
    seed_offset = sum(ord(ch) for ch in ticker) % 17

    bars: list[dict[str, Any]] = []
    price = anchor * 0.992
    for idx in range(n_bars):
        ts = end_dt - timedelta(minutes=5 * (n_bars - 1 - idx))
        phase = (idx + seed_offset) * 0.31
        drift = 0.00018 if idx < n_bars - 6 else (0.0011 if seed_offset % 2 == 0 else -0.0012)
        wave = math.sin(phase) * vol_scale + math.cos(phase * 0.5) * (vol_scale * 0.4)
        ret = drift + wave
        open_p = round(price, 4)
        close_p = round(max(1.0, price * (1.0 + ret)), 4)
        spread = max(abs(close_p - open_p), anchor * 0.0009)
        high_p = round(max(open_p, close_p) + spread * 0.45, 4)
        low_p = round(max(0.5, min(open_p, close_p) - spread * 0.42), 4)
        base_vol = 220_000.0 + (seed_offset * 15_000.0)
        vol_mult = 2.8 if idx >= n_bars - 2 else (1.0 + 0.25 * abs(math.sin(phase)))
        volume = round(base_vol * vol_mult, 2)
        vwap_bar = round((high_p + low_p + close_p) / 3.0, 4)
        bars.append(
            {
                "ticker": ticker,
                "interval": "5m",
                "ts": ts,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "volume": volume,
                "vwap_bar": vwap_bar,
                "source_provider": "deterministic_replay_fixture",
            }
        )
        price = close_p
    return bars


def generate_fixture_filings(
    ticker: str,
    *,
    reference_ts: datetime | None = None,
) -> list[dict[str, Any]]:
    """Generate deterministic SEC filing records explicitly tagged as replay fixtures."""
    asset = WATCHLIST_BY_TICKER.get(ticker)
    cik10 = asset.cik10 if asset else "0000000000"
    ref = reference_ts or datetime.now(UTC)
    filed_at = (ref - timedelta(days=3)).replace(hour=20, minute=15, second=0, microsecond=0)
    accession = f"{cik10}-26-000{sum(ord(c) for c in ticker) % 900 + 100}"
    acc_clean = accession.replace("-", "")
    return [
        {
            "ticker": ticker,
            "cik10": cik10,
            "accession_number": accession,
            "form_type": "8-K",
            "filed_at": filed_at,
            "primary_doc": f"{ticker.lower()}_8k_fixture.htm",
            "items": "2.02,9.01",
            "summary_headline": f"[FIXTURE] {ticker} Form 8-K Items 2.02,9.01",
            "source_url": f"https://www.sec.gov/Archives/edgar/data/{int(cik10)}/{acc_clean}/",
        }
    ]
