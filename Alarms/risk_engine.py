"""
risk_engine.py — Pure math helpers: symbol normalization, tick/step rounding,
fee/slippage-aware position sizing, isolated-margin liquidation math, R:R.
No I/O here so everything is trivially unit-testable.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

from models import Settings

# ---------------- Symbol helpers ----------------

def normalize_symbol(sym: str) -> str:
    """ETH -> ETHUSDT, btc -> BTCUSDT, ETHUSDT -> ETHUSDT."""
    s = sym.strip().upper().replace("/", "").replace(":", "")
    if s.endswith("USDT"):
        return s
    return s + "USDT"


# ---------------- Rounding ----------------

def _dec(x) -> Decimal:
    return Decimal(str(x))


def round_step(value: float, step: float) -> float:
    """Round qty DOWN to the exchange stepSize."""
    if step <= 0:
        return float(value)
    q = (_dec(value) / _dec(step)).to_integral_value(rounding=ROUND_DOWN) * _dec(step)
    return float(q)


def round_tick(price: float, tick: float) -> float:
    """Round price to the nearest tickSize."""
    if tick <= 0:
        return float(price)
    p = (_dec(price) / _dec(tick)).to_integral_value(rounding=ROUND_HALF_UP) * _dec(tick)
    return float(p)


# ---------------- Position sizing (fee + slippage aware) ----------------

def per_unit_risk_cost(entry: float, sl: float, settings: Settings) -> float:
    """
    Cost per 1 unit of qty if the SL is hit:
      |entry - sl|  +  entry taker fee/unit  +  exit (taker fee + slippage)/unit at SL price.
    Conservative: assumes the worst-case (taker + slippage) exit at the stop.
    """
    exit_rate = settings.taker_fee + settings.slippage_bps / 10_000.0
    return abs(entry - sl) + entry * settings.taker_fee + sl * exit_rate


def compute_qty_raw(wallet_balance: float, risk_pct: float, entry: float, sl: float, settings: Settings) -> float:
    """Raw (unrounded) qty = (wallet * risk%) / per-unit risk cost."""
    risk_amount = wallet_balance * (risk_pct / 100.0)
    per_unit = per_unit_risk_cost(entry, sl, settings)
    if per_unit <= 0:
        return 0.0
    return risk_amount / per_unit


def estimate_max_loss(qty: float, entry: float, sl: float, settings: Settings) -> float:
    """Estimated max loss in USDT if the SL is hit (fees + slippage included)."""
    return qty * per_unit_risk_cost(entry, sl, settings)


def required_margin(qty: float, price: float, leverage: int) -> float:
    if leverage <= 0:
        return 0.0
    return qty * price / leverage


# ---------------- Liquidation (isolated margin) ----------------

def liquidation_price(side: str, entry: float, leverage: int, mmr: float = 0.004) -> float:
    """
    Isolated-margin approximate liquidation price (Binance USDT-M tier-1):
      LONG : entry * (1 - 1/leverage + MMR)
      SHORT: entry * (1 + 1/leverage - MMR)
    """
    if leverage <= 0:
        return 0.0
    if side == "LONG":
        return entry * (1.0 - 1.0 / leverage + mmr)
    return entry * (1.0 + 1.0 / leverage - mmr)


def sl_beyond_liquidation(side: str, sl: float, liq: float) -> bool:
    """True if the SL sits on the wrong (unsafe) side of the liquidation price."""
    if side == "LONG":
        return sl <= liq
    return sl >= liq


# ---------------- Misc math ----------------

def rr_ratio(entry: float, sl: float, tp: float | None) -> float:
    risk = abs(entry - sl)
    if risk <= 0 or tp is None:
        return 0.0
    return abs(tp - entry) / risk


def adverse_fill(price: float, side: str, slippage_bps: float) -> float:
    """Worse-than-market ENTRY fill for taker orders (MARKET / STOP_MARKET entry).
    LONG buys higher, SHORT sells lower."""
    f = slippage_bps / 10_000.0
    return price * (1.0 + f) if side == "LONG" else price * (1.0 - f)


def exit_fill(price: float, side: str, slippage_bps: float) -> float:
    """Worse-than-market EXIT fill for taker exits (SL / MARKET close).
    LONG closes by selling -> fills lower; SHORT closes by buying back -> fills higher."""
    f = slippage_bps / 10_000.0
    return price * (1.0 - f) if side == "LONG" else price * (1.0 + f)


def unrealized_pnl(side: str, entry: float, mark: float, qty: float) -> float:
    return (mark - entry) * qty if side == "LONG" else (entry - mark) * qty


def fmt(x: float, n: int = 2) -> str:
    try:
        return f"{float(x):.{n}f}"
    except (TypeError, ValueError):
        return str(x)
