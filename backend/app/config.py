"""Runtime configuration.

Everything needed to point the app at real credentials is read from the
environment, so going live is a matter of setting variables rather than
editing code. See the README's "Going live" table.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MM_", env_file=".env", extra="ignore")

    # SQLite by default: the curated dataset is ~60k rows, which is far below
    # the point where a server-based database earns its operational cost.
    # The schema is plain SQLAlchemy Core, so swapping in Postgres is a URL
    # change (see README, "Why SQLite").
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'market_modeler.db'}"

    curated_dir: Path = BASE_DIR / "data" / "curated"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # --- Live data credentials (all optional; unset means "use vendored data")
    kalshi_api_base: str = "https://api.elections.kalshi.com/trade-api/v2"
    kalshi_api_key_id: str | None = None
    kalshi_private_key_pem: str | None = None

    polymarket_gamma_base: str = "https://gamma-api.polymarket.com"
    polymarket_clob_base: str = "https://clob.polymarket.com"

    # Guard rails for live pulls so a misconfigured job cannot hammer a vendor.
    live_max_markets: int = 2000
    live_request_delay_seconds: float = 0.25

    @property
    def live_enabled(self) -> bool:
        """Kalshi's historical reads are public; a key only raises rate limits."""
        return bool(self.kalshi_api_key_id and self.kalshi_private_key_pem)


settings = Settings()
