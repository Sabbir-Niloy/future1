"""
test_engine.py — Pytest suite for the DemoBroker execution engine.

Covered:
  * Position sizing with fee & slippage deduction, step rounding
  * Post-only LIMIT rejection when price already crossed (SHORT & LONG)
  * SHORT & LONG LIMIT and STOP_MARKET fills with exact Maker/Taker fees & slippage
  * OCO group instant sibling cancellation on fill
  * TP1 50% partial close + fee-adjusted Auto Breakeven SL update
  * SL close accounting (taker + slippage, mark price)
  * Isolated liquidation price accuracy & liquidation stop-out accounting
  * Daily loss cap locking new entries
  * Funding fee settlement sign (+ / −) for LONG and SHORT
  * Rounding helpers + liquidation formula
"""
from __future__ import annotations

import time

import pytest

import risk_engine as rk
from broker_demo import DemoBroker, OrderRejected, last_funding_boundary
from models import MarketTick, Position, Settings, SymbolSpec

# ================================================================= fakes


class FakeStore:
    """In-memory store implementing the FirestoreStore interface."""

    def __init__(self):
        self._settings: dict = {}
        self.orders: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.trades: list[dict] = []
        self.stats: dict[str, dict] = {}
        self.logs: list[dict] = []

    async def get_settings(self) -> Settings:
        return Settings(**{k: v for k, v in self._settings.items() if k in Settings.model_fields})

    async def save_settings(self, s: Settings) -> None:
        self._settings = s.model_dump()

    async def save_order(self, o) -> None:
        self.orders[o.id] = o.model_dump()

    async def get_order(self, order_id):
        d = self.orders.get(order_id)
        return d and d.copy()

    async def get_active_orders(self):
        return [
            d for d in self.orders.values() if d.get("status") in ("PENDING_CONFIRM", "OPEN")
        ]

    async def save_position(self, p) -> None:
        self.positions[p.symbol] = p.model_dump()

    async def delete_position(self, symbol) -> None:
        self.positions.pop(symbol, None)

    async def get_positions(self):
        return [d for d in self.positions.values()]

    async def save_trade(self, t) -> None:
        self.trades.append(t.model_dump())

    async def get_recent_trades(self, n):
        return self.trades[-n:][::-1]

    async def get_daily_stats(self, date):
        d = self.stats.get(date)
        return d and d.copy()

    async def save_daily_stats(self, s) -> None:
        self.stats[s.date] = s.model_dump()

    async def add_log(self, level, event, message, symbol=None) -> None:
        self.logs.append({"level": level, "event": event, "message": message})


class FakeMD:
    """Minimal MarketData stand-in: specs + injectable ticks."""

    def __init__(self):
        self.symbols = ["ETHUSDT", "BTCUSDT"]
        self.specs = {
            "ETHUSDT": SymbolSpec(symbol="ETHUSDT", tick_size=0.01, step_size=0.001,
                                  min_qty=0.001, min_notional=20.0, mmr=0.004,
                                  price_precision=2, qty_precision=3),
            "BTCUSDT": SymbolSpec(symbol="BTCUSDT", tick_size=0.10, step_size=0.001,
                                  min_qty=0.001, min_notional=100.0, mmr=0.004,
                                  price_precision=1, qty_precision=3),
        }
        self.ticks: dict[str, MarketTick] = {}

    def get_tick(self, symbol):
        return self.ticks.get(rk.normalize_symbol(symbol))


def set_price(md: FakeMD, symbol: str, last: float, mark: float | None = None,
              rate: float = 0.0, ts: float | None = None) -> None:
    symbol = rk.normalize_symbol(symbol)
    md.ticks[symbol] = MarketTick(
        symbol=symbol, last_price=last,
        mark_price=mark if mark is not None else last,
        funding_rate=rate,
        next_funding_time=None,
        ts=ts if ts is not None else time.time(),
    )


async def make_broker(wallet: float = 10.0):
    store = FakeStore()
    md = FakeMD()
    b = DemoBroker(store, md)
    await b.startup()
    b.settings.wallet_balance = wallet
    b._recompute_available()
    return b, md, store


# ================================================================= pure math


def test_rounding_helpers():
    assert rk.round_step(0.008512, 0.001) == pytest.approx(0.008)
    assert rk.round_step(1.95444, 0.001) == pytest.approx(1.954)
    assert rk.round_tick(1451.234, 0.01) == pytest.approx(1451.23)
    assert rk.round_tick(100.1, 0.01) == pytest.approx(100.1)
    assert rk.normalize_symbol("ETH") == "ETHUSDT"
    assert rk.normalize_symbol("btcusdt") == "BTCUSDT"


def test_liquidation_formula():
    # LONG: entry*(1 - 1/lev + mmr) ; SHORT: entry*(1 + 1/lev - mmr)
    assert rk.liquidation_price("LONG", 100.0, 5, 0.004) == pytest.approx(80.4)
    assert rk.liquidation_price("SHORT", 100.0, 5, 0.004) == pytest.approx(119.6)
    assert rk.liquidation_price("LONG", 1450.0, 5, 0.004) == pytest.approx(1450 * 0.804)
    assert rk.sl_beyond_liquidation("LONG", 75.0, 80.4) is True
    assert rk.sl_beyond_liquidation("LONG", 90.0, 80.4) is False


def test_adverse_fill_direction():
    # ENTRY fills: LONG buys higher, SHORT sells lower.
    assert rk.adverse_fill(100.0, "LONG", 2.0) == pytest.approx(100.02)
    assert rk.adverse_fill(100.0, "SHORT", 2.0) == pytest.approx(99.98)
    # EXIT fills: LONG sells lower, SHORT buys back higher.
    assert rk.exit_fill(100.0, "LONG", 2.0) == pytest.approx(99.98)
    assert rk.exit_fill(100.0, "SHORT", 2.0) == pytest.approx(100.02)


# ================================================================= sizing


async def test_position_sizing_with_fees_and_slippage():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1440.0)  # last < entry -> SHORT LIMIT placeable (post-only OK)
    order, warnings = await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")

    # per_unit = |1450-1460| + 1450*0.0005 + 1460*(0.0005+0.0002) = 11.747
    # qty = (10 * 1%) / 11.747 = 0.008512 -> round DOWN to 0.008
    assert order.qty == pytest.approx(0.008)
    assert order.estimated_margin == pytest.approx(0.008 * 1450 / 5)          # 2.32
    assert order.estimated_max_loss == pytest.approx(0.008 * 11.747, rel=1e-4)
    assert order.estimated_max_loss <= 0.1 + 1e-9        # never exceeds risk budget
    assert any("minNotional" in w for w in warnings)     # 11.60 < 20 -> warn only in DEMO
    assert order.status == "PENDING_CONFIRM"


async def test_post_only_rejection_when_price_crossed():
    b, md, _ = await make_broker()
    # SHORT LIMIT rejected if last >= entry
    set_price(md, "ETH", 1455.0)
    with pytest.raises(OrderRejected):
        await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")
    # LONG LIMIT rejected if last <= entry
    set_price(md, "ETH", 1445.0)
    with pytest.raises(OrderRejected):
        await b.draft_order("LONG", "ETH", 1450.0, 1440.0, otype="LIMIT")


# ================================================================= fills


async def test_short_limit_fill_exact_maker_fee():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1440.0)
    order, _ = await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")
    res = await b.confirm_order(order.id)
    assert "✅" in res

    set_price(md, "ETH", 1451.0)  # last >= entry -> SHORT LIMIT fills
    await b.on_tick(md.get_tick("ETHUSDT"))

    pos = b.positions["ETHUSDT"]
    assert pos.entry_price == pytest.approx(1450.0)          # maker: fills at limit price, zero slippage
    fee = 0.008 * 1450.0 * 0.0002                            # 0.00232
    assert b.settings.wallet_balance == pytest.approx(10.0 - fee)
    assert pos.isolated_margin == pytest.approx(2.32)
    assert b.settings.available_balance == pytest.approx(10.0 - fee - 2.32)
    assert order.status == "FILLED"


async def test_long_limit_fill_exact_maker_fee():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1455.0)  # last > entry -> LONG LIMIT placeable
    order, _ = await b.draft_order("LONG", "ETH", 1450.0, 1440.0, otype="LIMIT")
    await b.confirm_order(order.id)

    set_price(md, "ETH", 1449.0)  # last <= entry -> fill at limit price
    await b.on_tick(md.get_tick("ETHUSDT"))

    pos = b.positions["ETHUSDT"]
    assert pos.entry_price == pytest.approx(1450.0)
    assert pos.side == "LONG"
    assert pos.liquidation_price == pytest.approx(1450 * (1 - 0.2 + 0.004))  # 1165.8
    assert b.settings.wallet_balance == pytest.approx(10.0 - 0.008 * 1450.0 * 0.0002)


async def test_stop_market_fill_taker_fee_and_slippage():
    b, md, _ = await make_broker(wallet=10.0)
    # SHORT STOP: trigger 1400 below current 1440; SL 1430 above entry (valid SHORT)
    set_price(md, "ETH", 1440.0)
    order, _ = await b.draft_order("SHORT", "ETH", 1400.0, 1430.0, otype="STOP_MARKET")
    assert order.trigger_price == pytest.approx(1400.0)
    await b.confirm_order(order.id)
    assert order.status == "OPEN"

    set_price(md, "ETH", 1399.0)  # last <= trigger -> fires
    await b.on_tick(md.get_tick("ETHUSDT"))

    pos = b.positions["ETHUSDT"]
    expected_fill = 1399.0 * (1 - 0.0002)                    # adverse slippage for SHORT sell
    assert pos.entry_price == pytest.approx(expected_fill)
    assert b.settings.wallet_balance == pytest.approx(10.0 - pos.qty * expected_fill * 0.0005)
    assert pos.initial_sl == pytest.approx(1430.0)


async def test_long_stop_market_fill():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1440.0)  # trigger 1460 above current; SL 1450 below entry
    order, _ = await b.draft_order("LONG", "ETH", 1460.0, 1450.0, otype="STOP_MARKET")
    await b.confirm_order(order.id)

    set_price(md, "ETH", 1461.0)  # last >= trigger -> fires
    await b.on_tick(md.get_tick("ETHUSDT"))

    pos = b.positions["ETHUSDT"]
    expected_fill = 1461.0 * (1 + 0.0002)                    # adverse slippage for LONG buy
    assert pos.entry_price == pytest.approx(expected_fill)
    assert pos.liquidation_price == pytest.approx(expected_fill * (1 - 0.2 + 0.004))


async def test_market_order_immediate_fill():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1440.0)
    order, _ = await b.draft_order("SHORT", "ETH", 1440.0, 1450.0, otype="MARKET")
    res = await b.confirm_order(order.id)
    assert "✅" in res
    pos = b.positions["ETHUSDT"]
    assert pos.entry_price == pytest.approx(1440.0 * (1 - 0.0002))  # taker + slippage
    assert order.status == "FILLED"


# ================================================================= OCO


async def test_oco_sibling_instant_cancellation_on_fill():
    b, md, _ = await make_broker(wallet=10.0)
    set_price(md, "ETH", 1430.0)
    o1, _ = await b.draft_order("SHORT", "ETH", 1440.0, 1450.0, otype="LIMIT", oco_group="g1")
    o2, _ = await b.draft_order("SHORT", "ETH", 1420.0, 1430.0, otype="STOP_MARKET", oco_group="g1")
    await b.confirm_order(o1.id)
    await b.confirm_order(o2.id)
    assert o1.status == "OPEN" and o2.status == "OPEN"
    reserved_before = b.settings.available_balance

    set_price(md, "ETH", 1419.0)  # triggers the STOP leg
    await b.on_tick(md.get_tick("ETHUSDT"))

    assert o2.status == "FILLED"
    assert o1.status == "CANCELLED"                       # sibling atomically cancelled
    assert b.positions["ETHUSDT"].source_order_id == o2.id
    # Only ONE position's margin stays locked (sibling's reservation was refunded).
    locked = b.positions["ETHUSDT"].isolated_margin
    assert b.settings.available_balance == pytest.approx(b.settings.wallet_balance - locked)
    assert reserved_before != b.settings.available_balance


# ================================================================= TP1 + BE / SL


async def open_long(b, md, entry=100.0, sl=95.0, tp1=None, tp2=None, wallet=1000.0):
    b.settings.wallet_balance = wallet
    b._recompute_available()
    set_price(md, "ETH", entry + 1.0)  # last > entry -> LONG LIMIT placeable
    order, _ = await b.draft_order("LONG", "ETH", entry, sl, tp1=tp1, tp2=tp2, otype="LIMIT")
    await b.confirm_order(order.id)
    set_price(md, "ETH", entry - 0.5)  # last <= entry -> fills at limit price
    await b.on_tick(md.get_tick("ETHUSDT"))
    return order


async def test_tp1_partial_close_and_auto_breakeven():
    b, md, _ = await make_broker(wallet=1000.0)
    order = await open_long(b, md, entry=100.0, sl=95.0, tp1=110.0, tp2=120.0)

    pos = b.positions["ETHUSDT"]
    assert pos.qty == pytest.approx(1.954)                # (1000*1%)/(5+0.05+0.0665) -> 1.954
    assert pos.entry_price == pytest.approx(100.0)
    wallet_after_entry = b.settings.wallet_balance        # 1000 - maker entry fee

    set_price(md, "ETH", 110.0)  # mark >= tp1 -> TP1 partial (50%)
    await b.on_tick(md.get_tick("ETHUSDT"))

    pos = b.positions["ETHUSDT"]
    assert pos.tp1_hit is True
    assert pos.qty == pytest.approx(0.977)                # exactly half, on stepSize
    assert pos.isolated_margin == pytest.approx(39.08 / 2)
    # Auto BE: LONG sl = entry * (1 + 0.0010) = 100.1 (fee-adjusted breakeven)
    assert pos.sl == pytest.approx(100.1)
    # net = (110-100)*0.977 - maker fee(110*0.977*0.0002) = 9.77 - 0.021494
    assert b.settings.wallet_balance == pytest.approx(wallet_after_entry + 9.748506, rel=1e-6)
    trade = b.store.trades[-1]
    assert trade["close_reason"] == "TP1"
    assert trade["net_pnl"] == pytest.approx(9.748506, rel=1e-6)


async def test_tp2_closes_remainder():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0, tp1=110.0, tp2=120.0)

    set_price(md, "ETH", 110.0)
    await b.on_tick(md.get_tick("ETHUSDT"))   # TP1
    set_price(md, "ETH", 120.0)
    await b.on_tick(md.get_tick("ETHUSDT"))   # TP2

    assert "ETHUSDT" not in b.positions       # fully closed
    trade = b.store.trades[-1]
    assert trade["close_reason"] == "TP2"
    assert trade["qty"] == pytest.approx(0.977)
    # margin fully released
    assert b.settings.available_balance == pytest.approx(b.settings.wallet_balance)


async def test_sl_close_accounting_with_taker_and_slippage():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)
    wallet_after_entry = b.settings.wallet_balance
    qty = b.positions["ETHUSDT"].qty

    set_price(md, "ETH", 94.0)  # MARK price <= SL -> stop-out
    await b.on_tick(md.get_tick("ETHUSDT"))

    assert "ETHUSDT" not in b.positions
    exit_fill = 95.0 * (1 - 0.0002)                       # 94.981
    gross = (exit_fill - 100.0) * qty                     # -9.807126
    fee = qty * exit_fill * 0.0005
    slip = qty * exit_fill * 0.0002
    net = gross - fee - slip
    assert b.settings.wallet_balance == pytest.approx(wallet_after_entry + net, rel=1e-6)
    trade = b.store.trades[-1]
    assert trade["close_reason"] == "SL"
    # slippage cost is measured against the clean trigger price (95.0), not the filled price
    assert trade["slippage_cost"] == pytest.approx(qty * 95.0 * 0.0002, rel=1e-6)
    # BE SL flag: SL was never moved -> reason stays "SL"
    assert b.daily_stats.losses == 1


async def test_be_moved_sl_reports_reason_be():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)
    await b.move_to_breakeven("ETH")
    assert b.positions["ETHUSDT"].sl == pytest.approx(100.1)

    set_price(md, "ETH", 100.05)  # mark <= BE SL -> closes as "BE"
    await b.on_tick(md.get_tick("ETHUSDT"))
    assert "ETHUSDT" not in b.positions
    assert b.store.trades[-1]["close_reason"] == "BE"


# ================================================================= liquidation


async def test_liquidation_loses_isolated_margin():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)          # liq = 100*(1-0.2+0.004) = 80.4
    wallet_after_entry = b.settings.wallet_balance
    margin = b.positions["ETHUSDT"].isolated_margin
    assert margin == pytest.approx(39.08)

    set_price(md, "ETH", 80.0)  # mark <= liq -> liquidated (SL 95 would also be <= mark, but liq checked first)
    await b.on_tick(md.get_tick("ETHUSDT"))

    assert "ETHUSDT" not in b.positions
    assert b.settings.wallet_balance == pytest.approx(wallet_after_entry - margin)
    trade = b.store.trades[-1]
    assert trade["close_reason"] == "LIQUIDATION"
    assert trade["net_pnl"] == pytest.approx(-margin)
    # locked margin released but lost -> available == wallet now
    assert b.settings.available_balance == pytest.approx(b.settings.wallet_balance)


# ================================================================= daily governor


async def test_daily_loss_cap_locks_new_entries():
    b, md, _ = await make_broker(wallet=10.0)              # cap = 10 * 2% = 0.20
    assert b.settings.daily_locked is False
    b.daily_stats.realized_pnl = -0.25                     # beyond the cap
    await b._governor()

    assert b.settings.daily_locked is True
    assert b.daily_stats.locked is True

    set_price(md, "ETH", 1440.0)
    with pytest.raises(OrderRejected):
        await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")

    # reset_daily unlocks
    await b.reset_daily()
    assert b.settings.daily_locked is False
    order, _ = await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")
    assert order.status == "PENDING_CONFIRM"


# ================================================================= funding


async def _make_position_at(b, side, qty=2.0, entry=100.0):
    pos = Position(
        symbol="ETHUSDT", side=side, qty=qty, initial_qty=qty,
        entry_price=entry, sl=entry * 0.9 if side == "LONG" else entry * 1.1,
        initial_sl=entry * 0.9 if side == "LONG" else entry * 1.1,
        leverage=5, isolated_margin=qty * entry / 5,
        liquidation_price=rk.liquidation_price(side, entry, 5, 0.004),
        opened_at="2026-01-01T00:00:00+00:00",
        opened_ts=time.time() - 7200,
        last_funding_settled=last_funding_boundary(time.time()) - 3600,
        source_order_id="test",
    )
    b.positions["ETHUSDT"] = pos
    return pos


async def test_funding_long_pays_when_rate_positive():
    b, md, _ = await make_broker(wallet=10.0)
    pos = await _make_position_at(b, "LONG", qty=2.0, entry=100.0)
    boundary = last_funding_boundary(time.time())
    wallet_before = b.settings.wallet_balance

    set_price(md, "ETH", 100.0, rate=0.0001, ts=boundary + 10)
    await b.on_tick(md.get_tick("ETHUSDT"))

    # LONG pays: 2*100*0.0001 = 0.02
    assert b.settings.wallet_balance == pytest.approx(wallet_before - 0.02)
    assert pos.funding_paid == pytest.approx(0.02)
    assert pos.last_funding_settled == pytest.approx(boundary)
    assert b.daily_stats.funding_paid == pytest.approx(0.02)


async def test_funding_short_receives_when_rate_positive():
    b, md, _ = await make_broker(wallet=10.0)
    pos = await _make_position_at(b, "SHORT", qty=2.0, entry=100.0)
    boundary = last_funding_boundary(time.time())
    wallet_before = b.settings.wallet_balance

    set_price(md, "ETH", 100.0, rate=0.0001, ts=boundary + 10)
    await b.on_tick(md.get_tick("ETHUSDT"))

    # SHORT receives when rate > 0
    assert b.settings.wallet_balance == pytest.approx(wallet_before + 0.02)
    assert pos.funding_paid == pytest.approx(-0.02)


async def test_funding_negative_rate_inverts():
    b, md, _ = await make_broker(wallet=10.0)
    pos = await _make_position_at(b, "LONG", qty=2.0, entry=100.0)
    boundary = last_funding_boundary(time.time())
    wallet_before = b.settings.wallet_balance

    set_price(md, "ETH", 100.0, rate=-0.0001, ts=boundary + 10)
    await b.on_tick(md.get_tick("ETHUSDT"))

    # negative rate -> LONG receives
    assert b.settings.wallet_balance == pytest.approx(wallet_before + 0.02)
    assert pos.funding_paid == pytest.approx(-0.02)


async def test_funding_not_settled_twice():
    b, md, _ = await make_broker(wallet=10.0)
    pos = await _make_position_at(b, "LONG", qty=2.0, entry=100.0)
    boundary = last_funding_boundary(time.time())
    set_price(md, "ETH", 100.0, rate=0.0001, ts=boundary + 10)
    await b.on_tick(md.get_tick("ETHUSDT"))
    w1 = b.settings.wallet_balance
    await b.on_tick(md.get_tick("ETHUSDT"))  # same window -> no double settlement
    assert b.settings.wallet_balance == pytest.approx(w1)


# ================================================================= misc guards


async def test_second_position_on_same_symbol_blocked():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)
    set_price(md, "ETH", 99.0)
    with pytest.raises(OrderRejected):
        await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")


async def test_pause_blocks_entries_but_sl_still_protects():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)
    await b.pause()
    set_price(md, "ETH", 99.0)
    with pytest.raises(OrderRejected):
        await b.draft_order("SHORT", "ETH", 1450.0, 1460.0, otype="LIMIT")
    # SL protection still active while paused
    set_price(md, "ETH", 94.0)
    await b.on_tick(md.get_tick("ETHUSDT"))
    assert "ETHUSDT" not in b.positions


async def test_manual_close_50_percent():
    b, md, _ = await make_broker(wallet=1000.0)
    await open_long(b, md, entry=100.0, sl=95.0)
    set_price(md, "ETH", 110.0)
    res = await b.market_close("ETH", 50.0)
    assert "✅" in res or "🔒" in res
    pos = b.positions["ETHUSDT"]
    assert pos.qty == pytest.approx(0.977)
    assert b.store.trades[-1]["close_reason"] == "MANUAL"
    # full close
    await b.market_close("ETH", 100.0)
    assert "ETHUSDT" not in b.positions


async def test_settings_setters_validation():
    b, _, _ = await make_broker()
    with pytest.raises(OrderRejected):
        await b.set_balance(-5)
    with pytest.raises(OrderRejected):
        await b.set_leverage(25)
    assert "✅" in await b.set_leverage(10)
    assert "✅" in await b.set_risk(0.5)
    assert "✅" in await b.set_maxloss(3.0)
