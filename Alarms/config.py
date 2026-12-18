"""
config.py — Environment settings (.env) + shared execution constants + symbol fallbacks.
"""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from models import SymbolSpec

# ---------------- Execution constants ----------------
DEFAULT_MMR = 0.004            # 0.4% tier-1 maintenance margin rate (BTC/ETH assumption)
BE_FEE_ADJUST = 0.0010         # 0.10% fee-adjusted breakeven buffer (both directions)
FUNDING_INTERVAL_SEC = 8 * 3600
DAILY_REPORT_UTC_HOUR = 0
DAILY_REPORT_UTC_MINUTE = 2    # 00:02 UTC == 06:02 AM BDT

RECONNECT_BASE_DELAY = 1.0     # exponential backoff 1s -> 2s -> 4s ... max 30s
RECONNECT_MAX_DELAY = 30.0
WS_STALE_TIMEOUT = 15.0        # no message for 15s -> force reconnect
DISCONNECT_ALERT_AFTER_SEC = 60.0
CONFIRM_EXPIRY_SECONDS = 60    # Telegram confirmation card lifetime
HISTORY_LIMIT_MAX = 100

FAPI_REST_BASE = "https://fapi.binance.com"
FAPI_WS_COMBINED = "wss://fstream.binance.com/stream?streams="


class EnvSettings(BaseSettings):
    """Loaded from .env / environment variables (names are case-insensitive)."""
    mode: str = "DEMO"
    telegram_bot_token: str = ""
    allowed_telegram_user_id: int = 0
    firebase_credentials_path: str = "./serviceAccountKey.json"
    default_symbols: str = "ETHUSDT,BTCUSDT"
    tz: str = "Asia/Dhaka"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def symbols(self) -> list[str]:
        return [s.strip().upper() for s in self.default_symbols.split(",") if s.strip()]


# ---------------- Safe fallback symbol specs (if exchangeInfo is rate-limited) ----------------
DEFAULT_SPEC_FALLBACKS: dict[str, SymbolSpec] = {
    "BTCUSDT": SymbolSpec(
        symbol="BTCUSDT", tick_size=0.10, step_size=0.001, min_qty=0.001,
        min_notional=100.0, mmr=DEFAULT_MMR, price_precision=1, qty_precision=3,
    ),
    "ETHUSDT": SymbolSpec(
        symbol="ETHUSDT", tick_size=0.01, step_size=0.001, min_qty=0.001,
        min_notional=20.0, mmr=DEFAULT_MMR, price_precision=2, qty_precision=3,
    ),
}


def fallback_spec(symbol: str) -> SymbolSpec:
    """Generic safe spec for symbols missing from exchangeInfo."""
    symbol = symbol.upper()
    if symbol in DEFAULT_SPEC_FALLBACKS:
        return DEFAULT_SPEC_FALLBACKS[symbol]
    return SymbolSpec(
        symbol=symbol, tick_size=0.01, step_size=0.001, min_qty=0.001,
        min_notional=20.0, mmr=DEFAULT_MMR, price_precision=2, qty_precision=3,
    )
