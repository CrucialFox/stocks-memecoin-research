"""Configuration loaded from environment variables and an optional local .env file.

Secrets never live in source control: copy `.env.example` to `.env` (git-ignored) and fill in
only the keys you have. Real environment variables always win over `.env` values.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_WATCHLIST = (
    "AAPL,MSFT,NVDA,AMZN,GOOGL,META,AVGO,AMD,TSLA,NFLX,JPM,XOM,UNH,LLY,COST,HD,CAT,"
    "PLTR,CRWD,ANET,AXON,APP,UBER,SOFI,HOOD,RKLB,IONQ,DUOL,ELF,CELH"
)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8765
    price_provider: str = "yahoo"          # yahoo | tiingo | csv
    sec_user_agent: str = ""
    tiingo_api_key: str = ""
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    x_bearer_token: str = ""
    enable_gdelt: bool = True
    watchlist: list[str] = field(default_factory=list)
    cache_dir: Path = ROOT / "data" / "cache"
    imports_dir: Path = ROOT / "data" / "imports"
    runs_dir: Path = ROOT / "data" / "backtests"
    news_dir: Path = ROOT / "data" / "news"
    offline: bool = False                   # never touch the network (cached/sample/import only)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    news_tz: str = ""                       # e.g. "+08:00"; empty = this computer's local time

    def key_status(self) -> dict:
        """Which optional credentials are configured. Booleans only; never echo secrets."""
        return {
            "SEC_USER_AGENT": bool(self.sec_user_agent),
            "TIINGO_API_KEY": bool(self.tiingo_api_key),
            "X_BEARER_TOKEN": bool(self.x_bearer_token),
            "TELEGRAM_BOT_TOKEN": bool(self.telegram_bot_token),
            "TELEGRAM_CHAT_ID": bool(self.telegram_chat_id),
            "SOLANA_RPC_URL_custom": self.solana_rpc_url != "https://api.mainnet-beta.solana.com",
        }


def load_settings(env_file: Path | None = None) -> Settings:
    _load_dotenv(env_file or ROOT / ".env")
    wl = os.environ.get("WATCHLIST") or DEFAULT_WATCHLIST
    s = Settings(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8765")),
        price_provider=os.environ.get("PRICE_PROVIDER", "yahoo").strip().lower(),
        sec_user_agent=os.environ.get("SEC_USER_AGENT", "").strip(),
        tiingo_api_key=os.environ.get("TIINGO_API_KEY", "").strip(),
        solana_rpc_url=os.environ.get("SOLANA_RPC_URL", "").strip() or "https://api.mainnet-beta.solana.com",
        x_bearer_token=os.environ.get("X_BEARER_TOKEN", "").strip(),
        enable_gdelt=_flag("ENABLE_GDELT", True),
        watchlist=[t.strip().upper() for t in wl.split(",") if t.strip()],
        offline=_flag("OFFLINE", False),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        news_tz=os.environ.get("NEWS_TZ", "").strip(),
    )
    if os.environ.get("CACHE_DIR"):
        s.cache_dir = Path(os.environ["CACHE_DIR"])
    for d in (s.cache_dir, s.imports_dir, s.runs_dir, s.news_dir, s.imports_dir / "prices"):
        d.mkdir(parents=True, exist_ok=True)
    return s
