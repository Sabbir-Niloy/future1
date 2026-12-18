"""
broker_binance_stub.py — Clean interface-compliant placeholder for the future
Binance USDT-M Testnet / LIVE integration.

Migration path (DEMO -> TESTNET -> LIVE), all 100% free:
  1. TESTNET: register at https://testnet.binancefuture.com and create
     HMAC API keys (futures testnet keys are free).
  2. Implement signed REST calls here:
       - POST /fapi/v1/order                      (entry orders, STOP_MARKET, TAKE_PROFIT/TAKE_PROFIT_MARKET)
       - DELETE /fapi/v1/order                    (OCO sibling cancellation)
       - POST /fapi/v1/leverage, /fapi/v1/marginType  (isolated, leverage)
       - GET  /fapi/v2/account, /fapi/v2/positionRisk (balances, liquidation prices)
       - user-data stream listenKey for private fills
  3. Set MODE=LIVE in .env; main.py will pick BinanceLiveBroker instead of DemoBroker.

SECURITY: use an API key with trading enabled but WITHDRAWALS DISABLED — always.
"""
from __future__ import annotations

from typing import Optional

from broker_base import BrokerBase
from models import MarketTick

_NOT_IMPL = (
    "⛔ LIVE ব্রোকার এখনো ইমপ্লিমেন্ট করা হয়নি — broker_binance_stub.py দেখুন এবং "
    "MODE=DEMO ব্যবহার করুন। (See docstring for the testnet integration roadmap.)"
)


class BinanceLiveBroker(BrokerBase):
    """Drop-in replacement for DemoBroker once the signed REST/WS layer is written."""

    def __init__(
        self,
        store,
        market_data,
        api_key: str = "",
        api_secret: str = "",
        testnet: bool = True,
    ) -> None:
        self.store = store
        self.market_data = market_data
        self.api_key = api_key
        self.api_secret = api_secret
        self.testnet = testnet

    async def startup(self) -> None:
        raise NotImplementedError(_NOT_IMPL)

    async def on_tick(self, tick: MarketTick) -> None:
        raise NotImplementedError(_NOT_IMPL)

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
        raise NotImplementedError(_NOT_IMPL)

    async def confirm_order(self, order_id: str) -> str:
        raise NotImplementedError(_NOT_IMPL)

    async def cancel_order(self, order_id: str) -> str:
        raise NotImplementedError(_NOT_IMPL)

    async def cancel_all_orders(self) -> str:
        raise NotImplementedError(_NOT_IMPL)

    async def market_close(self, symbol: str, pct: float = 50.0) -> str:
        raise NotImplementedError(_NOT_IMPL)

    async def move_to_breakeven(self, symbol: str) -> str:
        raise NotImplementedError(_NOT_IMPL)

    async def daily_roll(self) -> str:
        raise NotImplementedError(_NOT_IMPL)
