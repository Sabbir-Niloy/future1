"""
models.py — Pydantic models for the whole system.

These models are the single source of truth for the Firestore documents
(config/settings, orders/{id}, positions/{symbol}, trades/{id},
daily_stats/{YYYY-MM-DD}) and for in-memory market ticks.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class SymbolSpec(BaseModel):
    """Exchange symbol filters (from /fapi/v1/exchangeInfo) + liquidation config."""
    symbol: str
    tick_size: float = 0.01          # price increment
    step_size: float = 0.001         # qty increment
    min_qty: float = 0.001
    min_notional: float = 20.0       # e.g. $20 on ETHUSDT
    mmr: float = 0.004               # 0.4% tier-1 maintenance margin rate (BTC/ETH)
    price_precision: int = 2
    qty_precision: int = 3


class Settings(BaseModel):
    """Mirrors Firestore document `config/settings`."""
    mode: str = "DEMO"                       # DEMO | LIVE
    wallet_balance: float = 10.0             # USDT, realized equity
    available_balance: float = 10.0          # wallet - locked isolated margins - reserved order margins
    leverage: int = Field(default=5, ge=1, le=20)
    margin_mode: str = "ISOLATED"
    default_risk_pct: float = 1.0
    daily_max_loss_pct: float = 2.0
    maker_fee: float = 0.0002                # 0.02%
    taker_fee: float = 0.0005                # 0.05%
    slippage_bps: float = 2.0                # 0.02% adverse slippage for MARKET / STOP_MARKET / SL
    enforce_min_notional: bool = False       # DEMO default: warn only
    bot_enabled: bool = True
    daily_locked: bool = False
    tp_source: str = "MARK"                  # MARK | LAST — price used for TP1/TP2 checks
    updated_at: Optional[str] = None


class Order(BaseModel):
    """Mirrors Firestore collection `orders/{order_id}`."""
    id: str
    symbol: str                              # e.g. ETHUSDT
    side: str                                # LONG | SHORT
    type: str                                # LIMIT | STOP_MARKET | MARKET
    post_only: bool = True
    entry_price: float                       # LIMIT price / STOP trigger / MARKET reference
    trigger_price: Optional[float] = None    # STOP_MARKET trigger
    sl: float
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    tp1_close_pct: float = 50.0
    auto_be_after_tp1: bool = True
    risk_pct: float = 1.0
    qty: float = 0.0
    estimated_margin: float = 0.0
    estimated_max_loss: float = 0.0
    oco_group: Optional[str] = None
    status: str = "PENDING_CONFIRM"          # PENDING_CONFIRM | OPEN | FILLED | CANCELLED | REJECTED
    created_at: str = ""
    updated_at: str = ""
    note: str = ""


class Position(BaseModel):
    """Mirrors Firestore document `positions/{symbol}` — one active isolated position per symbol."""
    symbol: str
    side: str                                # LONG | SHORT
    qty: float
    initial_qty: float
    entry_price: float
    sl: float
    initial_sl: float
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    tp1_hit: bool = False
    tp1_close_pct: float = 50.0
    auto_be_after_tp1: bool = True
    leverage: int = 5
    isolated_margin: float
    liquidation_price: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0              # in-memory only, not persisted
    fees_paid: float = 0.0
    funding_paid: float = 0.0                # signed: positive = paid, negative = received
    opened_at: str = ""
    opened_ts: float = 0.0                   # unix epoch
    last_funding_settled: float = 0.0        # unix epoch of last settled funding boundary
    source_order_id: str = ""


class Trade(BaseModel):
    """Mirrors Firestore collection `trades/{trade_id}` — closed-trade audit log."""
    id: str
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    qty: float
    gross_pnl: float
    total_fees: float
    slippage_cost: float
    funding_paid: float
    net_pnl: float
    r_multiple: float = 0.0
    close_reason: str                        # TP1 | TP2 | SL | BE | MANUAL | LIQUIDATION
    opened_at: str = ""
    closed_at: str = ""


class DailyStats(BaseModel):
    """Mirrors Firestore document `daily_stats/{YYYY-MM-DD}` (UTC date)."""
    date: str
    starting_balance: float
    realized_pnl: float = 0.0
    fees_paid: float = 0.0
    funding_paid: float = 0.0
    trades_count: int = 0
    wins: int = 0
    losses: int = 0
    locked: bool = False


class MarketTick(BaseModel):
    """Latest combined state of one symbol (aggTrade last price + markPrice stream)."""
    symbol: str
    last_price: float = 0.0                  # from @aggTrade — LIMIT / STOP_MARKET entries
    mark_price: float = 0.0                  # from @markPrice@1s — SL / Liquidation / uPnL
    funding_rate: float = 0.0                # live funding rate ("r" field)
    next_funding_time: Optional[int] = None  # ms epoch
    ts: float = 0.0                          # last update unix epoch
