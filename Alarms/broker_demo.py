"""
broker_demo.py — Realistic Binance USDT-M Futures paper-trading execution engine.

Replicates real Binance behaviour:
  * LIMIT (Post-Only)  : fills on LAST price; rejected if price already crossed; maker fee 0.02%, zero slippage.
  * STOP_MARKET        : triggers on LAST price; taker fee 0.05% + adverse slippage.
  * MARKET             : immediate taker fill + adverse slippage.
  * SL & Liquidation   : evaluated on MARK price (anti-wick, like Binance).
  * TP1/TP2            : evaluated on Mark (default, configurable via settings.tp_source); maker fee.
  * Native OCO groups  : one leg fills -> siblings atomically cancelled + persisted + Telegram alert.
  * TP1 partial close  : closes tp1_close_pct%, then auto breakeven SL adjusted to cover round-trip fees.
  * Funding            : settled at 00:00 / 08:00 / 16:00 UTC on the mark-price notional.
  * Risk Governor      : daily loss cap locks new entries (UTC day), SL/TP protection stays active.

Wallet model (all realized figures, unrealized PnL stays in memory):
  wallet_balance    = realized equity (USDT)
  available_balance = wallet - Σ(position.isolated_margin) - Σ(OPEN order estimated_margin)
  On close: wallet += net_pnl, locked margin is released back into available.
  On liquidation: the whole isolated margin is lost (like Binance isolated mode).
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

import notifications as N
import risk_engine as rk
from broker_base import BrokerBase
from config import BE_FEE_ADJUST, FUNDING_INTERVAL_SEC, fallback_spec
from models import DailyStats, MarketTick, Order, Position, Settings, Trade

log = logging.getLogger("broker")


class OrderRejected(Exception):
    """Raised with a Bengali, user-facing message."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso() -> str:
    return _now().isoformat()


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def last_funding_boundary(ts: float) -> float:
    """Latest 8h UTC funding boundary (00:00 / 08:00 / 16:00) at or before ts."""
    return ts - (ts % FUNDING_INTERVAL_SEC)


class DemoBroker(BrokerBase):

    def __init__(self, store, market_data) -> None:
        self.store = store
        self.md = market_data
        self.settings: Settings = Settings()
        self.orders: dict[str, Order] = {}
        self.positions: dict[str, Position] = {}
        self.daily_stats: DailyStats = DailyStats(date=_today(), starting_balance=10.0)
        self._notifier = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ plumbing
    def set_notifier(self, fn) -> None:
        self._notifier = fn

    async def notify(self, text: str, keyboard=None) -> None:
        if self._notifier is None:
            return
        try:
            await self._notifier(text, keyboard)
        except Exception:
            log.exception("notify failed")

    def spec(self, symbol: str):
        symbol = rk.normalize_symbol(symbol)
        return self.md.specs.get(symbol) or fallback_spec(symbol)

    def tick(self, symbol: str) -> Optional[MarketTick]:
        return self.md.get_tick(symbol)

    def open_orders(self) -> list[Order]:
        return [o for o in self.orders.values() if o.status == "OPEN"]

    def _recompute_available(self) -> None:
        locked = sum(p.isolated_margin for p in self.positions.values())
        reserved = sum(o.estimated_margin for o in self.orders.values() if o.status == "OPEN")
        self.settings.available_balance = round(
            self.settings.wallet_balance - locked - reserved, 8
        )

    async def _save_settings(self) -> None:
        await self.store.save_settings(self.settings)

    # ------------------------------------------------------------ startup / recovery
    async def startup(self) -> None:
        self.settings = await self.store.get_settings()
        self.orders = {o.id: o for o in await self.store.get_active_orders()}
        self.positions = {p.symbol: p for p in await self.store.get_positions()}

        # Stale PENDING_CONFIRM orders (crash / restart) -> CANCELLED.
        for o in list(self.orders.values()):
            if o.status == "PENDING_CONFIRM":
                self.orders.pop(o.id, None)
                o.status = "CANCELLED"
                o.note = "startup expiry (crash recovery)"
                await self.store.save_order(o)

        await self._ensure_daily_stats()
        self._recompute_available()
        await self._save_settings()
        await self.store.add_log(
            "INFO", "startup",
            f"recovered positions={len(self.positions)} active_orders={len(self.open_orders())}",
        )
        log.info(
            "Startup complete: mode=%s wallet=%.4f available=%.4f positions=%d active_orders=%d daily_locked=%s",
            self.settings.mode, self.settings.wallet_balance, self.settings.available_balance,
            len(self.positions), len(self.open_orders()), self.settings.daily_locked,
        )

    async def _ensure_daily_stats(self) -> None:
        today = _today()
        stats = await self.store.get_daily_stats(today)
        if stats is None:
            stats = DailyStats(date=today, starting_balance=self.settings.wallet_balance)
            await self.store.save_daily_stats(stats)
        self.daily_stats = stats
        # New UTC day -> unlock (kept in sync with settings.daily_locked).
        if stats.date == today and stats.locked:
            self.settings.daily_locked = True
        else:
            self.settings.daily_locked = False
            stats.locked = False
            await self.store.save_daily_stats(stats)

    # ------------------------------------------------------------ settings setters
    async def set_balance(self, amount: float) -> str:
        if amount <= 0:
            raise OrderRejected("ব্যালেন্স ধনাত্মক সংখ্যা হতে হবে। যেমন: /balance 20")
        self.settings.wallet_balance = float(amount)
        self._recompute_available()
        await self._save_settings()
        return f"✅ ওয়ালেট ব্যালেন্স ${rk.fmt(amount)} সেট হয়েছে (এভেইলেবল ${rk.fmt(self.settings.available_balance)})।"

    async def set_risk(self, pct: float) -> str:
        if not (0.01 <= pct <= 100):
            raise OrderRejected("রিস্ক 0.01–100% এর মধ্যে হতে হবে। যেমন: /risk 1")
        self.settings.default_risk_pct = float(pct)
        await self._save_settings()
        return f"✅ ডিফল্ট রিস্ক {rk.fmt(pct)}% সেট হয়েছে।"

    async def set_maxloss(self, pct: float) -> str:
        if not (0.1 <= pct <= 100):
            raise OrderRejected("ডেইলি ম্যাক্স লস 0.1–100% এর মধ্যে হতে হবে। যেমন: /maxloss 2")
        self.settings.daily_max_loss_pct = float(pct)
        await self._save_settings()
        return f"✅ ডেইলি ম্যাক্স লস {rk.fmt(pct)}% সেট হয়েছে।"

    async def set_leverage(self, lev: int) -> str:
        if not (1 <= int(lev) <= 20):
            raise OrderRejected("লিভারেজ 1–20 এর মধ্যে হতে হবে। যেমন: /lev 5")
        self.settings.leverage = int(lev)
        await self._save_settings()
        return f"✅ লিভারেজ {lev}x সেট হয়েছে (ISOLATED)। নতুন অর্ডারে প্রযোজ্য।"

    async def pause(self) -> str:
        self.settings.bot_enabled = False
        await self._save_settings()
        return "⏸ বট পজ হয়েছে — নতুন এন্ট্রি বন্ধ। চলমান পজিশনের SL/TP সুরক্ষা চালু থাকবে।"

    async def resume(self) -> str:
        self.settings.bot_enabled = True
        await self._save_settings()
        return "▶️ বট আবার চালু — নতুন এন্ট্রি নেওয়া যাবে।"

    async def reset_daily(self) -> str:
        self.settings.daily_locked = False
        self.daily_stats.locked = False
        await self.store.save_daily_stats(self.daily_stats)
        await self._save_settings()
        return "🔓 ডেইলি লক রিসেট হয়েছে — আবার এন্ট্রি নেওয়া যাবে। সাবধানে ট্রেড করুন!"

    # ------------------------------------------------------------ order drafting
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
        async with self._lock:
            return await self._draft_order(
                side, symbol, entry, sl, tp1, tp2, risk_pct, otype,
                note, oco_group, tp1_close_pct, auto_be_after_tp1,
            )

    async def _draft_order(
        self,
        side: str,
        symbol: str,
        entry: float,
        sl: float,
        tp1: Optional[float],
        tp2: Optional[float],
        risk_pct: Optional[float],
        otype: str,
        note: str,
        oco_group: Optional[str],
        tp1_close_pct: float,
        auto_be_after_tp1: bool,
    ):
        s = self.settings
        if not s.bot_enabled:
            raise OrderRejected("⏸ বট এখন পজ করা — নতুন এন্ট্রি নেওয়া যাবে না। /resume দিন।")
        if s.daily_locked:
            raise OrderRejected(
                "🔒 আজকের ডেইলি লস লিমিট ছুঁয়েছে — নতুন এন্ট্রি লক। "
                "/reset_daily দিয়ে আনলক করতে পারেন (সাবধানে!)।"
            )
        symbol = rk.normalize_symbol(symbol)
        spec = self.spec(symbol)
        if symbol in self.positions:
            base = symbol[:-4] if symbol.endswith("USDT") else symbol
            raise OrderRejected(
                f"⚠️ {symbol}-এ ইতিমধ্যে একটি ওপেন পজিশন আছে। "
                f"আগে /close {base} 100 দিয়ে বন্ধ করুন অথবা /be {base} দিয়ে ম্যানেজ করুন।"
            )
        tick = self.md.get_tick(symbol)
        if tick is None or tick.last_price <= 0:
            raise OrderRejected("⌛ লাইভ মার্কেট ডেটা এখনো আসেনি — কয়েক সেকেন্ড পরে আবার চেষ্টা করুন।")

        entry = rk.round_tick(entry, spec.tick_size)
        sl = rk.round_tick(sl, spec.tick_size)
        tp1 = rk.round_tick(tp1, spec.tick_size) if tp1 else None
        tp2 = rk.round_tick(tp2, spec.tick_size) if tp2 else None

        # Level sanity.
        if side == "SHORT" and sl <= entry:
            raise OrderRejected("SHORT-এ SL এন্ট্রির উপরে হতে হবে (SL > entry)।")
        if side == "LONG" and sl >= entry:
            raise OrderRejected("LONG-এ SL এন্ট্রির নিচে হতে হবে (SL < entry)।")
        if tp1 is not None:
            if side == "SHORT" and tp1 >= entry:
                raise OrderRejected("SHORT-এ TP1 এন্ট্রির নিচে হতে হবে (TP1 < entry)।")
            if side == "LONG" and tp1 <= entry:
                raise OrderRejected("LONG-এ TP1 এন্ট্রির উপরে হতে হবে (TP1 > entry)।")
        if tp2 is not None:
            if side == "SHORT" and tp2 >= entry:
                raise OrderRejected("SHORT-এ TP2 এন্ট্রির নিচে হতে হবে (TP2 < entry)।")
            if side == "LONG" and tp2 <= entry:
                raise OrderRejected("LONG-এ TP2 এন্ট্রির উপরে হতে হবে (TP2 > entry)।")

        last = tick.last_price
        px = spec.price_precision

        # Post-only / trigger-side validation (like Binance).
        if otype == "LIMIT":
            if side == "SHORT" and last >= entry:
                raise OrderRejected(
                    f"⛔ Post-Only রিজেক্ট: বর্তমান দাম {rk.fmt(last, px)} আপনার SHORT LIMIT এন্ট্রি "
                    f"{rk.fmt(entry, px)}-এর সমান/উপরে — অর্ডার সাথে সাথে ফিল হয়ে যেত। "
                    "এন্ট্রি আরও উপরে দিন, অথবা type stop/market ব্যবহার করুন।"
                )
            if side == "LONG" and last <= entry:
                raise OrderRejected(
                    f"⛔ Post-Only রিজেক্ট: বর্তমান দাম {rk.fmt(last, px)} আপনার LONG LIMIT এন্ট্রি "
                    f"{rk.fmt(entry, px)}-এর সমান/নিচে — অর্ডার সাথে সাথে ফিল হয়ে যেত। "
                    "এন্ট্রি আরও নিচে দিন, অথবা type stop/market ব্যবহার করুন।"
                )
        elif otype == "STOP_MARKET":
            if side == "SHORT" and last <= entry:
                raise OrderRejected(
                    f"⛔ SHORT STOP ট্রিগার {rk.fmt(entry, px)} বর্তমান দাম {rk.fmt(last, px)}-এর "
                    "নিচে/সমান — সাথে সাথে ট্রিগার হয়ে যেত। ট্রিগার আরও নিচে দিন।"
                )
            if side == "LONG" and last >= entry:
                raise OrderRejected(
                    f"⛔ LONG STOP ট্রিগার {rk.fmt(entry, px)} বর্তমান দাম {rk.fmt(last, px)}-এর "
                    "উপরে/সমান — সাথে সাথে ট্রিগার হয়ে যেত। ট্রিগার আরও উপরে দিন।"
                )

        risk_pct = float(risk_pct if risk_pct else s.default_risk_pct)
        if not (0.01 <= risk_pct <= 100):
            raise OrderRejected("risk 0.01–100% এর মধ্যে দিন। যেমন: risk 1")

        qty_raw = rk.compute_qty_raw(s.wallet_balance, risk_pct, entry, sl, s)
        qty = rk.round_step(qty_raw, spec.step_size)
        if qty <= 0 or qty < spec.min_qty:
            raise OrderRejected(
                "⚠️ হিসাব করা কোয়ান্টিটি খুব ছোট (0) — ব্যালেন্স/রিস্ক কম বা SL খুব কাছে। "
                "ব্যালেন্স বাড়ান, risk% বাড়ান, বা SL আরও ঢিলা করুন।"
            )

        notional = qty * entry
        margin = rk.required_margin(qty, entry, s.leverage)
        max_loss = rk.estimate_max_loss(qty, entry, sl, s)
        liq = rk.liquidation_price(side, entry, s.leverage, spec.mmr)

        warnings: list[str] = []
        if notional < spec.min_notional:
            msg = (
                f"নোশনাল ${rk.fmt(notional)} এক্সচেঞ্জ minNotional (${rk.fmt(spec.min_notional)})-এর নিচে — "
                "লাইভ মোডে বিনান্স এই অর্ডার নিত না।"
            )
            if s.enforce_min_notional:
                raise OrderRejected("⛔ " + msg + " (enforce_min_notional=True — অর্ডার ব্লক হয়েছে।)")
            warnings.append("⚠️ " + msg + " (DEMO-তে অনুমোদিত)")
        if rk.sl_beyond_liquidation(side, sl, liq):
            warnings.append(
                f"🚨 SL ({rk.fmt(sl, px)}) লিকুইডেশন প্রাইসের ({rk.fmt(liq, px)}) বাইরে — "
                "SL হিট হওয়ার আগেই লিকুইডেট হতে পারেন! SL ভেতরে আনুন।"
            )
        if s.leverage >= 10:
            warnings.append(f"⚠️ লিভারেজ {s.leverage}x বেশ উচ্চ — লিকুইডেশন খুব কাছে।")

        order = Order(
            id=_new_id(), symbol=symbol, side=side, type=otype,
            post_only=(otype == "LIMIT"),
            entry_price=entry,
            trigger_price=(entry if otype == "STOP_MARKET" else None),
            sl=sl, tp1=tp1, tp2=tp2,
            tp1_close_pct=float(tp1_close_pct),
            auto_be_after_tp1=auto_be_after_tp1,
            risk_pct=risk_pct, qty=qty,
            estimated_margin=margin, estimated_max_loss=max_loss,
            oco_group=oco_group, status="PENDING_CONFIRM",
            created_at=_iso(), updated_at=_iso(), note=note,
        )
        self.orders[order.id] = order
        await self.store.save_order(order)
        log.info("Draft order %s: %s %s %s qty=%s entry=%s sl=%s", order.id, otype, symbol, side, qty, entry, sl)
        return order, warnings

    # ------------------------------------------------------------ confirmation / placement
    async def confirm_order(self, order_id: str) -> str:
        async with self._lock:
            return await self._confirm_order(order_id)

    async def _confirm_order(self, order_id: str) -> str:
        order = self.orders.get(order_id)
        if order is None:
            return "❌ অর্ডার পাওয়া যায়নি (সম্ভবত সেশন রিস্টার্ট হয়েছে)।"
        if order.status != "PENDING_CONFIRM":
            return f"⏰ এই অর্ডার আর কনফার্ম করা যাবে না (স্ট্যাটাস: {order.status})।"

        tick = self.md.get_tick(order.symbol)
        if tick is None or tick.last_price <= 0:
            order.status = "REJECTED"
            await self.store.save_order(order)
            return "❌ মার্কেট ডেটা পাওয়া যাচ্ছে না — অর্ডার রিজেক্ট হয়েছে।"

        s = self.settings
        spec = self.spec(order.symbol)
        last = tick.last_price
        px = spec.price_precision

        # Re-validate post-only at confirmation time (price may have crossed during 60s).
        if order.type == "LIMIT":
            crossed = (
                (order.side == "SHORT" and last >= order.entry_price)
                or (order.side == "LONG" and last <= order.entry_price)
            )
            if crossed:
                order.status = "REJECTED"
                order.note = "post-only violated at confirm"
                await self.store.save_order(order)
                return (
                    f"⛔ কনফার্ম করার আগেই দাম ({rk.fmt(last, px)}) এন্ট্রি ({rk.fmt(order.entry_price, px)}) "
                    "ক্রস করেছে — Post-Only রিজেক্ট হয়েছে।"
                )

        notional = order.qty * order.entry_price
        margin = rk.required_margin(order.qty, order.entry_price, s.leverage)
        fee_est = notional * s.taker_fee
        if s.available_balance < margin + fee_est:
            order.status = "REJECTED"
            order.note = "insufficient available balance at confirm"
            await self.store.save_order(order)
            return (
                f"❌ পর্যাপ্ত এভেইলেবল ব্যালেন্স নেই (লাগবে ${rk.fmt(margin + fee_est)}, "
                f"আছে ${rk.fmt(s.available_balance)}) — অর্ডার রিজেক্ট হয়েছে।"
            )

        if order.type == "MARKET":
            fill = rk.adverse_fill(last, order.side, s.slippage_bps)
            await self._fill_entry(order, fill_price=fill, maker=False)
            return (
                f"✅ MARKET অর্ডার এক্সিকিউট হয়েছে — {order.symbol} {order.side} "
                f"@ {rk.fmt(fill, px)} | SL {rk.fmt(order.sl, px)}"
            )

        order.status = "OPEN"
        await self.store.save_order(order)
        self._recompute_available()
        await self._save_settings()
        log.info("Order %s placed OPEN (%s %s @ %s)", order.id, order.side, order.symbol, order.entry_price)
        tps = []
        if order.tp1:
            tps.append(f"TP1 {rk.fmt(order.tp1, px)}")
        if order.tp2:
            tps.append(f"TP2 {rk.fmt(order.tp2, px)}")
        return (
            f"✅ অর্ডার প্লেস হয়েছে ({order.type}) — {order.symbol} {order.side} "
            f"@ {rk.fmt(order.entry_price, px)} | SL {rk.fmt(order.sl, px)}"
            + (" | " + " ".join(tps) if tps else "")
        )

    async def cancel_order(self, order_id: str) -> str:
        async with self._lock:
            order = self.orders.get(order_id)
            if order is None:
                return "❌ অর্ডার পাওয়া যায়নি।"
            if order.status not in ("OPEN", "PENDING_CONFIRM"):
                return "⚠️ এই অর্ডার আর বাতিলযোগ্য নয় (স্ট্যাটাস: " + order.status + ")।"
            order.status = "CANCELLED"
            order.note = "manual cancel"
            await self.store.save_order(order)
            self._recompute_available()
            await self._save_settings()
            spec = self.spec(order.symbol)
            return (
                f"❌ অর্ডার বাতিল হয়েছে — {order.symbol} {order.side} {order.type} "
                f"@ {rk.fmt(order.entry_price, spec.price_precision)}"
            )

    async def cancel_all_orders(self) -> str:
        async with self._lock:
            n = 0
            for o in list(self.orders.values()):
                if o.status == "OPEN":
                    o.status = "CANCELLED"
                    o.note = "cancel all"
                    await self.store.save_order(o)
                    n += 1
            self._recompute_available()
            await self._save_settings()
            return f"🛑 {n}টি ওপেন অর্ডার বাতিল হয়েছে।"

    async def cancel_group(self, group: str) -> str:
        """Cancel every pending/open order of an OCO group."""
        async with self._lock:
            n = 0
            for o in list(self.orders.values()):
                if o.oco_group == group and o.status in ("OPEN", "PENDING_CONFIRM"):
                    o.status = "CANCELLED"
                    o.note = "OCO group cancel"
                    await self.store.save_order(o)
                    n += 1
            self._recompute_available()
            await self._save_settings()
            return f"❌ OCO গ্রুপের {n}টি অর্ডার বাতিল হয়েছে।"

    # ------------------------------------------------------------ entry fill
    async def _fill_entry(self, order: Order, fill_price: float, maker: bool) -> None:
        s = self.settings
        spec = self.spec(order.symbol)
        fee_rate = s.maker_fee if maker else s.taker_fee

        notional = order.qty * fill_price
        fee = notional * fee_rate
        margin = rk.required_margin(order.qty, fill_price, s.leverage)
        liq = rk.liquidation_price(order.side, fill_price, s.leverage, spec.mmr)
        ts = time.time()

        pos = Position(
            symbol=order.symbol, side=order.side,
            qty=order.qty, initial_qty=order.qty,
            entry_price=fill_price, sl=order.sl, initial_sl=order.sl,
            tp1=order.tp1, tp2=order.tp2,
            tp1_close_pct=order.tp1_close_pct,
            auto_be_after_tp1=order.auto_be_after_tp1,
            leverage=s.leverage, isolated_margin=margin,
            liquidation_price=liq,
            fees_paid=fee, funding_paid=0.0,
            opened_at=_iso(), opened_ts=ts, last_funding_settled=ts,
            source_order_id=order.id,
        )
        self.positions[order.symbol] = pos

        s.wallet_balance -= fee
        self.daily_stats.fees_paid += fee
        order.status = "FILLED"
        order.entry_price = fill_price
        self._recompute_available()

        await self.store.save_order(order)
        await self.store.save_position(pos)
        await self.store.save_daily_stats(self.daily_stats)
        await self._save_settings()
        log.info(
            "FILL %s: %s %s %s qty=%s @ %s fee=%.5f margin=%.4f liq=%s",
            order.id, order.type, order.symbol, order.side, order.qty, fill_price, fee, margin, liq,
        )

        if order.oco_group:
            await self._cancel_oco_siblings(order)

        await self.notify(N.fill_alert(order, pos, s, spec))

    async def _cancel_oco_siblings(self, filled: Order) -> None:
        cancelled: list[Order] = []
        for o in list(self.orders.values()):
            if o.id != filled.id and o.oco_group == filled.oco_group and o.status == "OPEN":
                o.status = "CANCELLED"
                o.note = f"OCO: sibling {filled.id} ফিল হয়েছে"
                await self.store.save_order(o)
                cancelled.append(o)
        if cancelled:
            self._recompute_available()
            await self._save_settings()
            await self.store.add_log(
                "INFO", "oco_cancel",
                f"siblings cancelled: {[c.id for c in cancelled]} after fill {filled.id}",
                symbol=filled.symbol,
            )
            await self.notify(N.oco_cancel_alert(filled, cancelled))

    # ------------------------------------------------------------ tick processing
    async def on_tick(self, tick: MarketTick) -> None:
        if tick.symbol not in self.md.specs:
            return
        if not self.orders and not self.positions:
            return
        async with self._lock:
            try:
                for order in [
                    o for o in list(self.orders.values())
                    if o.symbol == tick.symbol and o.status == "OPEN"
                ]:
                    await self._check_order_fill(order, tick)
                pos = self.positions.get(tick.symbol)
                if pos is not None:
                    await self._manage_position(pos, tick)
            except Exception:
                log.exception("on_tick processing failed for %s", tick.symbol)

    async def _check_order_fill(self, order: Order, tick: MarketTick) -> None:
        last = tick.last_price
        if order.type == "LIMIT":
            hit = last >= order.entry_price if order.side == "SHORT" else last <= order.entry_price
            if hit:
                await self._fill_entry(order, fill_price=order.entry_price, maker=True)
        elif order.type == "STOP_MARKET":
            trig = order.trigger_price or order.entry_price
            hit = last <= trig if order.side == "SHORT" else last >= trig
            if hit:
                fill = rk.adverse_fill(last, order.side, self.settings.slippage_bps)
                await self._fill_entry(order, fill_price=fill, maker=False)

    async def _manage_position(self, pos: Position, tick: MarketTick) -> None:
        s = self.settings
        spec = self.spec(pos.symbol)
        mark = tick.mark_price if tick.mark_price > 0 else tick.last_price
        last = tick.last_price

        # 1) Liquidation — MARK price (Binance rule).
        if (pos.side == "LONG" and mark <= pos.liquidation_price) or (
            pos.side == "SHORT" and mark >= pos.liquidation_price
        ):
            await self._liquidate(pos, mark)
            return

        # 2) SL — MARK price (prevents fake 1-second wick stops).
        if (pos.side == "LONG" and mark <= pos.sl) or (pos.side == "SHORT" and mark >= pos.sl):
            reason = "BE" if abs(pos.sl - pos.initial_sl) > 1e-12 else "SL"
            exit = rk.exit_fill(pos.sl, pos.side, s.slippage_bps)
            trade = await self._close_position(pos, pos.qty, exit, reason=reason, maker=False, ref_price=pos.sl)
            await self.notify(N.sl_close_alert(trade, spec))
            return

        # 3) TP1 partial close (price source configurable, default MARK).
        tp_px = mark if s.tp_source.upper() == "MARK" else last
        if not pos.tp1_hit and pos.tp1 and (
            (pos.side == "LONG" and tp_px >= pos.tp1) or (pos.side == "SHORT" and tp_px <= pos.tp1)
        ):
            close_q = rk.round_step(pos.qty * pos.tp1_close_pct / 100.0, spec.step_size)
            if close_q <= 0 or close_q >= pos.qty:
                close_q = pos.qty
            trade = await self._close_position(pos, close_q, pos.tp1, reason="TP1", maker=True, ref_price=pos.tp1)
            pos = self.positions.get(pos.symbol)
            if pos is not None:
                pos.tp1_hit = True
                if pos.auto_be_after_tp1:
                    new_sl = rk.round_tick(self._be_price(pos), spec.tick_size)
                    pos.sl = new_sl
                await self.store.save_position(pos)
                if pos.auto_be_after_tp1:
                    await self.notify(N.tp1_be_alert(trade, pos, new_sl, spec))
                else:
                    await self.notify(N.tp1_alert(trade, spec))
            return

        # 4) TP2 — close the remainder.
        if pos.tp2 and (
            (pos.side == "LONG" and tp_px >= pos.tp2) or (pos.side == "SHORT" and tp_px <= pos.tp2)
        ):
            trade = await self._close_position(pos, pos.qty, pos.tp2, reason="TP2", maker=True, ref_price=pos.tp2)
            await self.notify(N.tp_close_alert(trade, "TP2", spec))
            return

        # 5) Funding settlement (00:00 / 08:00 / 16:00 UTC).
        await self._maybe_settle_funding(pos, tick)

    # ------------------------------------------------------------ closing
    def _be_price(self, pos: Position) -> float:
        """Fee-adjusted breakeven: SHORT entry*(1-0.0010), LONG entry*(1+0.0010)."""
        if pos.side == "SHORT":
            return pos.entry_price * (1.0 - BE_FEE_ADJUST)
        return pos.entry_price * (1.0 + BE_FEE_ADJUST)

    async def _close_position(
        self,
        pos: Position,
        close_qty: float,
        exit_price: float,
        reason: str,
        maker: bool,
        ref_price: Optional[float] = None,
    ) -> Trade:
        s = self.settings
        spec = self.spec(pos.symbol)
        fee_rate = s.maker_fee if maker else s.taker_fee
        slip_rate = 0.0 if maker else s.slippage_bps / 10_000.0

        q = rk.round_step(close_qty, spec.step_size)
        if q <= 0 or q > pos.qty:
            q = pos.qty
        remaining = rk.round_step(pos.qty - q, spec.step_size)
        if 0 < remaining < spec.step_size:
            q = pos.qty  # avoid dust remainder — close everything
        full = q >= pos.qty - 1e-12

        gross = (
            (exit_price - pos.entry_price) * q
            if pos.side == "LONG"
            else (pos.entry_price - exit_price) * q
        )
        fee = q * exit_price * fee_rate
        slip_cost = q * (ref_price if ref_price else exit_price) * slip_rate
        net = gross - fee - slip_cost

        share = q / pos.qty if pos.qty > 0 else 0.0
        margin_released = pos.isolated_margin if full else pos.isolated_margin * share

        risk_amt = pos.initial_qty * abs(pos.entry_price - pos.initial_sl)
        trade = Trade(
            id=_new_id(), symbol=pos.symbol, side=pos.side,
            entry_price=pos.entry_price, exit_price=exit_price, qty=q,
            gross_pnl=gross, total_fees=fee, slippage_cost=slip_cost,
            funding_paid=pos.funding_paid * share,
            net_pnl=net,
            r_multiple=(net / risk_amt) if risk_amt > 0 else 0.0,
            close_reason=reason, opened_at=pos.opened_at, closed_at=_iso(),
        )

        s.wallet_balance += net
        pos.qty = rk.round_step(pos.qty - q, spec.step_size)
        pos.isolated_margin = 0.0 if full else pos.isolated_margin - margin_released
        pos.realized_pnl += net
        pos.fees_paid += fee

        st = self.daily_stats
        st.realized_pnl += net
        st.fees_paid += fee
        st.trades_count += 1
        if net >= 0:
            st.wins += 1
        else:
            st.losses += 1

        if full:
            self.positions.pop(pos.symbol, None)
            await self.store.delete_position(pos.symbol)
        else:
            await self.store.save_position(pos)
        await self.store.save_trade(trade)
        await self.store.save_daily_stats(st)
        self._recompute_available()
        await self._save_settings()
        await self._governor()

        log.info(
            "CLOSE %s %s %s qty=%s exit=%s net=%.5f r=%.2f",
            reason, pos.symbol, pos.side, q, exit_price, net, trade.r_multiple,
        )
        return trade

    async def _liquidate(self, pos: Position, mark: float) -> None:
        """Binance isolated liquidation: the entire remaining isolated margin is lost."""
        s = self.settings
        net = -pos.isolated_margin
        risk_amt = pos.initial_qty * abs(pos.entry_price - pos.initial_sl)
        trade = Trade(
            id=_new_id(), symbol=pos.symbol, side=pos.side,
            entry_price=pos.entry_price, exit_price=mark, qty=pos.qty,
            gross_pnl=net, total_fees=0.0, slippage_cost=0.0,
            funding_paid=pos.funding_paid, net_pnl=net,
            r_multiple=(net / risk_amt) if risk_amt > 0 else 0.0,
            close_reason="LIQUIDATION", opened_at=pos.opened_at, closed_at=_iso(),
        )
        s.wallet_balance += net
        st = self.daily_stats
        st.realized_pnl += net
        st.trades_count += 1
        st.losses += 1

        self.positions.pop(pos.symbol, None)
        await self.store.delete_position(pos.symbol)
        await self.store.save_trade(trade)
        await self.store.save_daily_stats(st)
        self._recompute_available()
        await self._save_settings()
        await self._governor()
        await self.store.add_log("CRITICAL", "liquidation", f"{pos.symbol} {pos.side} net={net:.4f}", symbol=pos.symbol)
        await self.notify(N.liquidation_alert(trade, self.spec(pos.symbol)))

    async def market_close(self, symbol: str, pct: float = 50.0) -> str:
        async with self._lock:
            symbol = rk.normalize_symbol(symbol)
            pos = self.positions.get(symbol)
            if pos is None:
                return f"⚠️ {symbol}-এ কোনো ওপেন পজিশন নেই।"
            tick = self.md.get_tick(symbol)
            if tick is None or tick.last_price <= 0:
                return "❌ মার্কেট ডেটা পাওয়া যাচ্ছে না — একটু পরে চেষ্টা করুন।"
            spec = self.spec(symbol)
            s = self.settings
            pct = max(1.0, min(100.0, float(pct)))
            q = rk.round_step(pos.qty * pct / 100.0, spec.step_size)
            if q <= 0 or q >= pos.qty:
                q = pos.qty
            exit = rk.exit_fill(tick.last_price, pos.side, s.slippage_bps)
            trade = await self._close_position(pos, q, exit, reason="MANUAL", maker=False, ref_price=tick.last_price)
            return N.manual_close_confirm(trade, pct if q >= pos.qty - 1e-12 else 100.0)

    async def move_to_breakeven(self, symbol: str) -> str:
        async with self._lock:
            symbol = rk.normalize_symbol(symbol)
            pos = self.positions.get(symbol)
            if pos is None:
                return f"⚠️ {symbol}-এ কোনো ওপেন পজিশন নেই।"
            spec = self.spec(symbol)
            old_sl = pos.sl
            pos.sl = rk.round_tick(self._be_price(pos), spec.tick_size)
            await self.store.save_position(pos)
            await self.notify(N.be_alert(pos, old_sl, pos.sl, spec))
            return (
                f"⚖️ {symbol} SL → ফি-অ্যাডজাস্টেড ব্রেক-ইভেন {rk.fmt(pos.sl, spec.price_precision)} "
                f"(আগে {rk.fmt(old_sl, spec.price_precision)})।"
            )

    # ------------------------------------------------------------ funding settlement
    async def _maybe_settle_funding(self, pos: Position, tick: MarketTick) -> None:
        boundary = last_funding_boundary(tick.ts)
        if boundary <= pos.last_funding_settled:
            return  # already settled for this 8h window (or opened after it)
        rate = tick.funding_rate
        mark = tick.mark_price if tick.mark_price > 0 else tick.last_price
        notional = pos.qty * mark
        amount = notional * abs(rate)
        # payment > 0 => position PAYS; payment < 0 => position RECEIVES.
        if rate >= 0:
            payment = amount if pos.side == "LONG" else -amount
        else:
            payment = -amount if pos.side == "LONG" else amount

        self.settings.wallet_balance -= payment
        pos.funding_paid += payment
        self.daily_stats.funding_paid += payment
        pos.last_funding_settled = boundary

        await self.store.save_position(pos)
        await self.store.save_daily_stats(self.daily_stats)
        await self._save_settings()
        await self.notify(N.funding_alert(pos, payment, rate, boundary, self.settings.wallet_balance, self.spec(pos.symbol)))

    # ------------------------------------------------------------ risk governor
    async def _governor(self) -> None:
        s = self.settings
        st = self.daily_stats
        cap = st.starting_balance * s.daily_max_loss_pct / 100.0
        if cap > 0 and not s.daily_locked and st.realized_pnl <= -cap:
            s.daily_locked = True
            st.locked = True
            await self.store.save_daily_stats(st)
            await self._save_settings()
            await self.store.add_log(
                "WARNING", "daily_lock",
                f"realized_pnl={st.realized_pnl:.4f} <= -cap={cap:.4f} — entries locked",
            )
            await self.notify(N.daily_lock_alert(st, s))

    # ------------------------------------------------------------ daily roll
    async def daily_roll(self) -> str:
        async with self._lock:
            st = self.daily_stats
            text = N.daily_report(st, self.settings.wallet_balance)
            new_stats = DailyStats(date=_today(), starting_balance=self.settings.wallet_balance)
            self.daily_stats = new_stats
            self.settings.daily_locked = False
            await self.store.save_daily_stats(new_stats)
            await self._save_settings()
            return text

    # ------------------------------------------------------------ history
    async def get_history(self, n: int = 10) -> list[Trade]:
        n = max(1, min(int(n), 100))
        return await self.store.get_recent_trades(n)
