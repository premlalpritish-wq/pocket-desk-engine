"""Application settings and liquid equity watchlist with SEC EDGAR CIKs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class WatchlistAsset:
    """Single liquid equity covered by ingestion, catalyst, and quant signal pipelines."""

    ticker: str
    company: str
    cik10: str
    sector: str
    beta_proxy: float


WATCHLIST: list[WatchlistAsset] = [
    WatchlistAsset("AAPL", "Apple Inc.", "0000320193", "Technology", 1.15),
    WatchlistAsset("MSFT", "Microsoft Corp.", "0000789019", "Technology", 1.05),
    WatchlistAsset("NVDA", "NVIDIA Corp.", "0001045810", "Semiconductors", 1.65),
    WatchlistAsset("AMZN", "Amazon.com Inc.", "0001018724", "Consumer Discretionary", 1.25),
    WatchlistAsset("GOOGL", "Alphabet Inc.", "0001652044", "Communication Services", 1.12),
    WatchlistAsset("META", "Meta Platforms Inc.", "0001326801", "Communication Services", 1.32),
    WatchlistAsset("TSLA", "Tesla Inc.", "0001318605", "Automotive", 1.85),
    WatchlistAsset("AMD", "Advanced Micro Devices", "0000002488", "Semiconductors", 1.72),
    WatchlistAsset("AVGO", "Broadcom Inc.", "0001730168", "Semiconductors", 1.38),
    WatchlistAsset("JPM", "JPMorgan Chase & Co.", "0000019617", "Financials", 0.95),
    WatchlistAsset("LLY", "Eli Lilly and Co.", "0000059478", "Healthcare", 0.82),
    WatchlistAsset("XOM", "Exxon Mobil Corp.", "0000034088", "Energy", 0.78),
]

WATCHLIST_BY_TICKER: dict[str, WatchlistAsset] = {a.ticker: a for a in WATCHLIST}


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "pocket-desk-engine"
    environment: str = "local"
    database_url: str = "sqlite+aiosqlite:///./pocket_desk.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout: int = 30

    initial_capital: float = 100_000.0
    max_risk_per_trade_pct: float = 0.02
    max_drawdown_pct: float = 0.05
    max_single_position_pct: float = 0.20
    kelly_fraction_multiplier: float = 0.25

    sec_user_agent: str = "PocketDeskEngine/1.0 (research@pocketdesk.dev)"
    ingestion_concurrency: int = 4
    worker_interval_seconds: int = 300
    snapshot_dir: Path = Path("snapshots")

    # Optional external integrations
    alpaca_api_key: str = ""
    alpaca_api_secret: str = ""
    alpaca_base_url: str = "https://paper-api.alpaca.markets"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    s3_snapshot_bucket: str = ""
    aws_region: str = "us-east-1"

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def asyncpg_dsn(self) -> str:
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def get_settings() -> Settings:
    return Settings()
