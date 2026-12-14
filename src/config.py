"""Central configuration loader for TailEdge."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal zero-dependency .env loader (does not overwrite existing env vars)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    coingecko_demo_key: str
    coingecko_pro_key: str
    solana_rpc_url: str
    cache_db_path: Path
    host: str
    port: int

    @property
    def api_tier(self) -> str:
        if self.coingecko_pro_key:
            return "pro"
        if self.coingecko_demo_key:
            return "demo"
        return "public"


def get_settings() -> Settings:
    data_dir = BASE_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        coingecko_demo_key=os.getenv("COINGECKO_DEMO_API_KEY", "").strip(),
        coingecko_pro_key=os.getenv("COINGECKO_PRO_API_KEY", "").strip(),
        solana_rpc_url=os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com").strip()
        or "https://api.mainnet-beta.solana.com",
        cache_db_path=Path(os.getenv("TAILEDGE_CACHE_DB", str(data_dir / "cache.db"))),
        host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=int(os.getenv("PORT", "19110")),
    )
