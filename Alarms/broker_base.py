"""
broker_base.py — Abstract broker interface.

The Telegram UI and main.py talk ONLY to this interface, so the execution
layer can be swapped from the paper engine (DemoBroker) to a real
Binance USDT-M Futures implementation (BinanceLiveBroker) without touching
any other file. Just set MODE=LIVE in .env.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from models import MarketTick


class BrokerBase(ABC):
    """Common contract for every execution backend (DEMO / TESTNET / LIVE)."""

    @abstractmethod
    async def startup(self) -> None:
        """Load persisted state and prepare the engine."""

    @abstractmethod
    async def on_tick(self, tick: MarketTick) -> None:
        """Feed one live market tick into the engine (fills, SL/TP, funding...)."""

    @abstractmethod
    async def draft_order(
        self,
        side: str,
        symbol: str,
        entry: float,
        sl: float,
        tp1: Optional[float] = None,
        tp2: Optional[float] = None,
        risk_pct: Optional[float] = None,
        otype: str = "LIMIT",
        note: str = "",
        oco_group: Optional[str] = None,
        tp1_close_pct: float = 50.0,
        auto_be_after_tp1: bool = True,
    ):
        """Validate + size an order, save it as PENDING_CONFIRM, return (order, warnings)."""

    @abstractmethod
    async def confirm_order(self, order_id: str) -> str:
        """Confirm a PENDING_CONFIRM order -> OPEN (or immediate MARKET fill). Bengali result text."""

    @abstractmethod
    async def cancel_order(self, order_id: str) -> str:
        """Cancel an OPEN / PENDING_CONFIRM order. Bengali result text."""

    @abstractmethod
    async def cancel_all_orders(self) -> str:
        """Cancel every OPEN order. Bengali result text."""

    @abstractmethod
    async def market_close(self, symbol: str, pct: float = 50.0) -> str:
        """Close `pct`% of the open position at market. Bengali result text."""

    @abstractmethod
    async def move_to_breakeven(self, symbol: str) -> str:
        """Move the position SL to a fee-adjusted breakeven. Bengali result text."""

    @abstractmethod
    async def daily_roll(self) -> str:
        """Send/reset the UTC daily report (unlock daily lock). Bengali report text."""
