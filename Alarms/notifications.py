"""
notifications.py — All Bengali user-facing texts (alerts, cards, reports).

Pure string builders: no I/O, no Telegram imports — easy to test and reuse.
All monetary figures are USDT. Prices use the symbol's tick precision.
"""
from __future__ import annotations

from datetime import datetime, timezone

import risk_engine as rk
from config import CONFIRM_EXPIRY_SECONDS
from models import DailyStats, Order, Position, Settings, SymbolSpec, Trade

_LINE = "━━━━━━━━━━━━━━━━━━"


def _pnl_str(x: float) -> str:
    sign = "+" if x >= 0 else ""
    return f"{sign}{rk.fmt(x)}"


# ------------------------------------------------------------------ dashboard / help

def start_dashboard(b) -> str:
    s: Settings = b.settings
    st: DailyStats = b.daily_stats
    status = "🟢 চালু" if s.bot_enabled else "⏸ পজ করা"
    lock = " | 🔒 ডেইলি লক" if s.daily_locked else ""
    budget = st.starting_balance * s.daily_max_loss_pct / 100.0 - st.realized_pnl
    return (
        "🤖 ক্রিপ্টো ফিউচার্স পেপার ট্রেডিং বট (Binance USDT-M সিমুলেশন)\n"
        f"{_LINE}\n"
        f"💵 ওয়ালেট: ${rk.fmt(s.wallet_balance)} | এভেইলেবল: ${rk.fmt(s.available_balance)}\n"
        f"⚙️ লিভারেজ: {s.leverage}x (ISOLATED) | রিস্ক: {rk.fmt(s.default_risk_pct)}% | "
        f"ডেইলি ম্যাক্স লস: {rk.fmt(s.daily_max_loss_pct)}%\n"
        f"📈 আজকের realized PnL: {_pnl_str(st.realized_pnl)} | 🛡 অবশিষ্ট বাজেট: ${rk.fmt(max(budget, 0.0))}\n"
        f"⚡ স্ট্যাটাস: {status}{lock}\n"
        f"{_LINE}\n"
        "নিচের বাটন ব্যবহার করুন 👇 অথবা /help দিন।"
    )


def help_text() -> str:
    return (
        "❓ সাহায্য — কমান্ড লিস্ট\n"
        f"{_LINE}\n"
        "📈 লং এন্ট্রি: /long ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1 type limit\n"
        "📉 শর্ট এন্ট্রি: /short ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1 type limit\n"
        "🔁 OCO এন্ট্রি: /oco ETH 1451 sl 1460 tp 1435,1422 | 1470 sl 1480 tp 1485,1495\n"
        "📊 লাইভ স্ট্যাটাস: /status\n"
        "📋 ওপেন অর্ডার: /orders\n"
        "🔒 পজিশন ক্লোজ: /close ETH 50   (50% — 100 দিলে ফুল ক্লোজ)\n"
        "⚖️ ব্রেক-ইভেন SL: /be ETH\n"
        "📜 ট্রেড হিস্ট্রি: /history 10\n"
        "💵 ব্যালেন্স সেট: /balance 20\n"
        "🎯 রিস্ক সেট: /risk 1\n"
        "🛡 ডেইলি ম্যাক্স লস সেট: /maxloss 2\n"
        "⚙️ লিভারেজ সেট: /lev 5\n"
        "⏸ পজ: /pause | ▶️ রিজিউম: /resume\n"
        "🔓 ডেইলি লক রিসেট: /reset_daily\n"
        f"{_LINE}\n"
        "📌 নোট: type limit = Post-Only LIMIT, type stop = STOP_MARKET (ব্রেকআউট/ব্রেকডাউন), "
        "type market = সাথে সাথে এন্ট্রি।\n"
        "📌 SL ও লিকুইডেশন হিসাব হয় Mark Price দিয়ে — বিনান্সের মতোই (ফেক উইক-স্টপ হয় না)।\n"
        "📌 ETH লিখলে অটো ETHUSDT হিসেবে নেবে।"
    )


def error_text(msg: str) -> str:
    return f"⚠️ {msg}"


def unauthorized_text(user_id: int) -> str:
    return f"⛔ অনুমতি নেই (user id: {user_id}) — এই বট শুধু মালিকের জন্য।"


# ------------------------------------------------------------------ order cards

def _order_lines(o: Order, spec: SymbolSpec, s: Settings) -> str:
    px = spec.price_precision
    notional = o.qty * o.entry_price
    liq = rk.liquidation_price(o.side, o.entry_price, s.leverage, spec.mmr)
    wallet_pct = (o.estimated_max_loss / s.wallet_balance * 100.0) if s.wallet_balance > 0 else 0.0
    rr = rk.rr_ratio(o.entry_price, o.sl, o.tp1 or o.tp2)
    lines = [
        f"🔀 সিম্বল: {o.symbol}",
        f"📌 সাইড: {o.side} ({'বিক্রি' if o.side == 'SHORT' else 'ক্রয়'})",
        f"📝 টাইপ: {o.type}" + (" (Post-Only)" if o.type == "LIMIT" else ""),
        f"🎯 এন্ট্রি: {rk.fmt(o.entry_price, px)}",
        f"🛑 স্টপ লস: {rk.fmt(o.sl, px)}",
    ]
    if o.tp1:
        lines.append(f"💰 TP1: {rk.fmt(o.tp1, px)} (ক্লোজ {rk.fmt(o.tp1_close_pct, 0)}%)" + (" → অটো BE" if o.auto_be_after_tp1 else ""))
    if o.tp2:
        lines.append(f"💰 TP2: {rk.fmt(o.tp2, px)} (বাকি ফুল ক্লোজ)")
    lines += [
        f"📦 কোয়ান্টিটি: {rk.fmt(o.qty, spec.qty_precision)}",
        f"💵 নোশনাল: ${rk.fmt(notional)}",
        f"🔒 আইসোলেটেড মার্জিন: ${rk.fmt(o.estimated_margin)} ({s.leverage}x)",
        f"⚠️ সর্বোচ্চ লস (ফি+স্লিপেজ সহ): ${rk.fmt(o.estimated_max_loss)} (ব্যালেন্সের {rk.fmt(wallet_pct)}%)",
        f"⚖️ R:R: {rk.fmt(rr)}" if rr > 0 else "⚖️ R:R: —",
        f"💀 লিকুইডেশন প্রাইস: ≈ {rk.fmt(liq, px)}",
    ]
    return "\n".join(lines)


def order_card(o: Order, warnings: list[str], b) -> str:
    spec = b.spec(o.symbol)
    body = _order_lines(o, spec, b.settings)
    warn = ""
    if warnings:
        warn = "\n" + _LINE + "\n" + "\n".join(warnings) + "\n"
    return (
        "📋 অর্ডার কনফার্মেশন\n"
        f"{_LINE}\n"
        f"{body}\n"
        f"{warn}"
        f"{_LINE}\n"
        f"⏱ {CONFIRM_EXPIRY_SECONDS} সেকেন্ডের মধ্যে কনফার্ম করুন।"
    )


def oco_card(made: list, b, symbol: str, last: float) -> str:
    """made = [(order, warnings), ...] — two legs of an OCO group."""
    spec = b.spec(symbol)
    s = b.settings
    px = spec.price_precision
    total_margin = sum(o.estimated_margin for o, _ in made)
    total_max_loss = sum(o.estimated_max_loss for o, _ in made)
    parts = [
        "📋 OCO কনফার্মেশন (২টি লেগ)",
        f"{_LINE}",
        f"💱 {symbol} | বর্তমান Last: {rk.fmt(last, px)}",
        f"{_LINE}",
    ]
    for i, (o, warns) in enumerate(made, start=1):
        parts.append(
            f"—— লেগ {i}: {o.side} {o.type} —-\n"
            f"🎯 এন্ট্রি: {rk.fmt(o.entry_price, px)} | 🛑 SL: {rk.fmt(o.sl, px)}"
            + (f" | 💰 TP: {rk.fmt(o.tp1, px)}" + (f",{rk.fmt(o.tp2, px)}" if o.tp2 else "")
               if o.tp1 else "")
        )
        parts.append(f"📦 Qty: {rk.fmt(o.qty, spec.qty_precision)} | মার্জিন: ${rk.fmt(o.estimated_margin)} | ম্যাক্স লস: ${rk.fmt(o.estimated_max_loss)}")
        for w in warns:
            parts.append(w)
        parts.append("")
    parts += [
        f"🔒 মোট মার্জিন (উভয় লেগ রিজার্ভ): ${rk.fmt(total_margin)}",
        f"⚠️ সর্বোচ্চ লস (যেকোনো এক লেগ ফিল হলে): ${rk.fmt(total_max_loss)}",
        _LINE,
        "একটি লেগ ফিল হলে অন্যটি অটো-ক্যানসেল হবে (native OCO)।",
        f"⏱ {CONFIRM_EXPIRY_SECONDS} সেকেন্ডের মধ্যে কনফার্ম করুন।",
    ]
    return "\n".join(parts)


def close_confirm_card(symbol: str, pos: Position, pct: float, last: float, spec: SymbolSpec) -> str:
    px = spec.price_precision
    q = pos.qty * pct / 100.0
    mark = pos.unrealized_pnl
    return (
        "🔒 ক্লোজ কনফার্মেশন\n"
        f"{_LINE}\n"
        f"💱 {symbol} {pos.side} {rk.fmt(pos.qty, spec.qty_precision)} @ {rk.fmt(pos.entry_price, px)}\n"
        f"📦 ক্লোজ হবে: {rk.fmt(q, spec.qty_precision)} ({rk.fmt(pct, 0)}%)\n"
        f"💱 মার্কেট প্রাইস (Last): {rk.fmt(last, px)}\n"
        f"📊 লাইভ uPnL: {_pnl_str(mark)}\n"
        f"{_LINE}\n"
        "Taker ফি + স্লিপেজ প্রযোজ্য। নিশ্চিত?"
    )


# ------------------------------------------------------------------ fill alerts

def fill_alert(o: Order, pos: Position, s: Settings, spec: SymbolSpec) -> str:
    px = spec.price_precision
    fee_kind = "Maker" if o.type == "LIMIT" else "Taker+স্লিপেজ"
    tps = []
    if pos.tp1:
        tps.append(f"TP1 {rk.fmt(pos.tp1, px)}")
    if pos.tp2:
        tps.append(f"TP2 {rk.fmt(pos.tp2, px)}")
    return (
        "✅ এন্ট্রি ফিল হয়েছে!\n"
        f"{_LINE}\n"
        f"💱 {o.symbol} {o.side} @ {rk.fmt(pos.entry_price, px)} ({o.type} — {fee_kind})\n"
        f"📦 Qty: {rk.fmt(pos.qty, spec.qty_precision)} | 🔒 মার্জিন: ${rk.fmt(pos.isolated_margin)} ({pos.leverage}x)\n"
        f"🛑 SL: {rk.fmt(pos.sl, px)} | 💀 লিকুইডেশন: ≈ {rk.fmt(pos.liquidation_price, px)}\n"
        + ("💰 " + " | ".join(tps) + "\n" if tps else "")
        + f"▪️ এন্ট্রি ফি: ${rk.fmt(pos.fees_paid, 4)}\n"
        + f"{_LINE}\n"
        f"💵 ওয়ালেট: ${rk.fmt(s.wallet_balance)} | এভেইলেবল: ${rk.fmt(s.available_balance)}"
    )


def oco_cancel_alert(filled: Order, cancelled: list[Order]) -> str:
    lines = [
        "🔁 OCO: একটি লেগ ফিল হয়েছে — বাকি লেগগুলো অটো-ক্যানসেল",
        f"{_LINE}",
        f"✅ ফিল: {filled.symbol} {filled.side} @ {rk.fmt(filled.entry_price)} (ID {filled.id})",
    ]
    for c in cancelled:
        lines.append(f"❌ ক্যানসেল: {c.type} @ {rk.fmt(c.entry_price)} (ID {c.id})")
    return "\n".join(lines)


# ------------------------------------------------------------------ close alerts

def tp1_alert(trade: Trade, spec: SymbolSpec) -> str:
    px = spec.price_precision
    return (
        "🎯 TP1 হিট — আংশিক ক্লোজ!\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty, spec.qty_precision)} @ {rk.fmt(trade.exit_price, px)}\n"
        f"💵 নেট PnL: {_pnl_str(trade.net_pnl)} (ফি ${rk.fmt(trade.total_fees, 4)})\n"
        f"⚖️ R: {rk.fmt(trade.r_multiple)}"
    )


def tp1_be_alert(trade: Trade, pos: Position, new_sl: float, spec: SymbolSpec) -> str:
    px = spec.price_precision
    return (
        "🎯 TP1 হিট — আংশিক ক্লোজ + অটো ব্রেক-ইভেন!\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty, spec.qty_precision)} @ {rk.fmt(trade.exit_price, px)}\n"
        f"💵 নেট PnL: {_pnl_str(trade.net_pnl)} (ফি ${rk.fmt(trade.total_fees, 4)})\n"
        f"⚖️ অটো BE: SL → {rk.fmt(new_sl, px)} (রাউন্ড-ট্রিপ ফি কভার করে)\n"
        f"📦 বাকি পজিশন: {rk.fmt(pos.qty, spec.qty_precision)} — এখন SL হিট হলেও লস হবে না"
    )


def tp_close_alert(trade: Trade, label: str, spec: SymbolSpec) -> str:
    px = spec.price_precision
    return (
        f"🎯 {label} হিট — পজিশন ফুল ক্লোজ!\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty, spec.qty_precision)} @ {rk.fmt(trade.exit_price, px)}\n"
        f"💵 নেট PnL: {_pnl_str(trade.net_pnl)} (ফি ${rk.fmt(trade.total_fees, 4)}, স্লিপেজ ${rk.fmt(trade.slippage_cost, 4)})\n"
        f"⚖️ R: {rk.fmt(trade.r_multiple)}"
    )


def sl_close_alert(trade: Trade, spec: SymbolSpec) -> str:
    px = spec.price_precision
    title = "🛑 ব্রেক-ইভেন SL হিট" if trade.close_reason == "BE" else "🛑 স্টপ লস হিট!"
    return (
        f"{title}\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty, spec.qty_precision)} @ {rk.fmt(trade.exit_price, px)}\n"
        f"💵 নেট PnL: {_pnl_str(trade.net_pnl)} (ফি ${rk.fmt(trade.total_fees, 4)}, স্লিপেজ ${rk.fmt(trade.slippage_cost, 4)})\n"
        f"⚖️ R: {rk.fmt(trade.r_multiple)} | কারণ: {trade.close_reason}"
    )


def liquidation_alert(trade: Trade, spec: SymbolSpec) -> str:
    px = spec.price_precision
    return (
        "💀 লিকুইডেশন হয়েছে!\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty, spec.qty_precision)} @ {rk.fmt(trade.exit_price, px)}\n"
        f"💸 সম্পূর্ণ আইসোলেটেড মার্জিন হারিয়েছেন: {_pnl_str(trade.net_pnl)}\n"
        f"⚖️ R: {rk.fmt(trade.r_multiple)}\n"
        "📌 লেসন: পজিশন সাইজ ছোট রাখুন, SL সবসময় লিকুইডেশনের ভেতরে দিন।"
    )


def manual_close_confirm(trade: Trade, pct: float) -> str:
    return (
        f"🔒 ম্যানুয়াল ক্লোজ সম্পন্ন ({rk.fmt(pct, 0)}%)\n"
        f"{_LINE}\n"
        f"💱 {trade.symbol} {trade.side} {rk.fmt(trade.qty)} @ {rk.fmt(trade.exit_price)}\n"
        f"💵 নেট PnL: {_pnl_str(trade.net_pnl)} (ফি ${rk.fmt(trade.total_fees, 4)}, স্লিপেজ ${rk.fmt(trade.slippage_cost, 4)})"
    )


def be_alert(pos: Position, old_sl: float, new_sl: float, spec: SymbolSpec) -> str:
    px = spec.price_precision
    return (
        f"⚖️ ব্রেক-ইভেন আপডেট — {pos.symbol} {pos.side}\n"
        f"SL: {rk.fmt(old_sl, px)} → {rk.fmt(new_sl, px)} (এন্ট্রি {rk.fmt(pos.entry_price, px)})"
    )


# ------------------------------------------------------------------ funding / governor

def funding_alert(pos: Position, payment: float, rate: float, boundary_ts: float, wallet: float, spec: SymbolSpec) -> str:
    dt = datetime.fromtimestamp(boundary_ts, tz=timezone.utc).strftime("%H:%M UTC")
    if payment >= 0:
        who = "আপনি ফান্ডিং পে করেছেন"
        amount = f"-${rk.fmt(payment, 4)}"
    else:
        who = "আপনি ফান্ডিং রিসিভ করেছেন"
        amount = f"+${rk.fmt(-payment, 4)}"
    direction = "LONG রেট>0 হলে পে করে / রেট<0 হলে রিসিভ করে" if pos.side == "LONG" else "SHORT রেট>0 হলে রিসিভ করে / রেট<0 হলে পে করে"
    return (
        f"⏰ ফান্ডিং সেটেলমেন্ট ({dt})\n"
        f"{_LINE}\n"
        f"💱 {pos.symbol} {pos.side} | রেট: {rate * 100:+.4f}%\n"
        f"💳 {who}: {amount}\n"
        f"📌 নিয়ম: {direction}\n"
        f"💵 ওয়ালেট: ${rk.fmt(wallet)}"
    )


def daily_lock_alert(st: DailyStats, s: Settings) -> str:
    cap = st.starting_balance * s.daily_max_loss_pct / 100.0
    return (
        "🚨🚨 ডেইলি লস লিমিট ছুঁয়েছে! 🚨🚨\n"
        f"{_LINE}\n"
        f"📉 আজকের realized PnL: {_pnl_str(st.realized_pnl)} (লিমিট: -${rk.fmt(cap)})\n"
        "🔒 নতুন এন্ট্রি লক করা হয়েছে — পরের UTC দিনে অটো রিসেট হবে\n"
        "   (অথবা /reset_daily দিয়ে ম্যানুয়াল আনলক — সাবধানে!)\n"
        "🛡 চলমান পজিশনের SL/TP সুরক্ষা চালু আছে।\n"
        "☕ আজ আর ট্রেড না করাই ভালো — টিল্ট থেকে বাঁচায় এই নিয়ম।"
    )


def daily_report(st: DailyStats, wallet: float) -> str:
    total_trades = st.wins + st.losses
    win_rate = (st.wins / total_trades * 100.0) if total_trades > 0 else 0.0
    return (
        f"📈 ডেইলি রিপোর্ট ({st.date} UTC)\n"
        f"{_LINE}\n"
        f"🏦 স্টার্টিং ব্যালেন্স: ${rk.fmt(st.starting_balance)}\n"
        f"💳 এন্ডিং ব্যালেন্স: ${rk.fmt(wallet)}\n"
        f"📊 Net PnL: {_pnl_str(st.realized_pnl)} | ফি: ${rk.fmt(st.fees_paid, 4)} | ফান্ডিং: {_pnl_str(st.funding_paid)}\n"
        f"🔁 ট্রেড: {st.trades_count} | উইন: {st.wins} | লস: {st.losses} (উইনরেট {rk.fmt(win_rate, 1)}%)\n"
        f"{_LINE}\n"
        "🔓 নতুন দিন — ডেইলি লক রিসেট হয়েছে। শুভকামনা! 🍀"
    )


# ------------------------------------------------------------------ status / orders / history

def _funding_countdown(next_ms: int | None) -> str:
    if not next_ms:
        return "—"
    secs = max(0, int(next_ms / 1000 - datetime.now(timezone.utc).timestamp()))
    h, rem = divmod(secs, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def status_text(b) -> str:
    s = b.settings
    st = b.daily_stats
    lines = ["📊 লাইভ স্ট্যাটাস", _LINE]

    for sym in b.md.symbols:
        tick = b.md.get_tick(sym)
        if tick is None or tick.last_price <= 0:
            lines.append(f"💱 {sym}: ⌛ ডেটা আসছে...")
            continue
        spec = b.spec(sym)
        px = spec.price_precision
        src = "Mark" if s.tp_source.upper() == "MARK" else "Last"
        lines.append(
            f"💱 {sym} — Last: {rk.fmt(tick.last_price, px)} | Mark: {rk.fmt(tick.mark_price, px)}"
        )
        lines.append(
            f"🌊 ফান্ডিং: {tick.funding_rate * 100:+.4f}% | পরবর্তী ফান্ডিং: "
            f"{_funding_countdown(tick.next_funding_time)} | TP চেক: {src} প্রাইস"
        )

    lines.append(_LINE)
    if b.positions:
        for sym, pos in b.positions.items():
            tick = b.md.get_tick(sym)
            spec = b.spec(sym)
            px = spec.price_precision
            mark = tick.mark_price if tick and tick.mark_price > 0 else (tick.last_price if tick else pos.entry_price)
            upnl = rk.unrealized_pnl(pos.side, pos.entry_price, mark, pos.qty)
            pos.unrealized_pnl = upnl
            lines.append(
                f"📈 পজিশন: {sym} {pos.side} {rk.fmt(pos.qty, spec.qty_precision)} @ {rk.fmt(pos.entry_price, px)}"
            )
            lines.append(
                f"   • uPnL: {_pnl_str(upnl)} | মার্জিন: ${rk.fmt(pos.isolated_margin)} ({pos.leverage}x) "
                f"| লিকুইডেশন: ≈ {rk.fmt(pos.liquidation_price, px)}"
            )
            sl_tag = " (BE)" if abs(pos.sl - pos.initial_sl) > 1e-12 else ""
            tps = f" | TP1 {rk.fmt(pos.tp1, px)}" if pos.tp1 else ""
            tps += f" | TP2 {rk.fmt(pos.tp2, px)}" if pos.tp2 else ""
            lines.append(f"   • SL: {rk.fmt(pos.sl, px)}{sl_tag}{tps}")
            lines.append(f"   • পজিশন realized: {_pnl_str(pos.realized_pnl)} | ফি: ${rk.fmt(pos.fees_paid, 4)} | ফান্ডিং: {_pnl_str(pos.funding_paid)}")
    else:
        lines.append("📈 পজিশন: কোনো ওপেন পজিশন নেই")

    oo = b.open_orders()
    lines.append(f"📋 ওপেন অর্ডার: {len(oo)}টি (/orders দিন)")
    lines.append(_LINE)
    lines.append(f"💵 ওয়ালেট: ${rk.fmt(s.wallet_balance)} | এভেইলেবল: ${rk.fmt(s.available_balance)}")
    lines.append(
        f"📈 আজ ({st.date}): realized {_pnl_str(st.realized_pnl)} | ফি ${rk.fmt(st.fees_paid, 4)} "
        f"| ট্রেড {st.trades_count}"
    )
    budget = st.starting_balance * s.daily_max_loss_pct / 100.0 - st.realized_pnl
    lines.append(f"🛡 অবশিষ্ট ডেইলি রিস্ক বাজেট: ${rk.fmt(max(budget, 0.0))}")
    status = "🟢 চালু" if s.bot_enabled else "⏸ পজ"
    if s.daily_locked:
        status += " | 🔒 ডেইলি লক"
    lines.append(f"⚡ বট: {status}")
    return "\n".join(lines)


def orders_text(orders: list[Order], b) -> str:
    if not orders:
        return "📋 কোনো ওপেন অর্ডার নেই।"
    lines = [f"📋 ওপেন অর্ডার ({len(orders)}টি)", _LINE]
    for i, o in enumerate(orders, start=1):
        spec = b.spec(o.symbol)
        px = spec.price_precision
        oco = f" | 🔗 OCO {o.oco_group}" if o.oco_group else ""
        lines.append(
            f"#{i} {o.symbol} {o.side} {o.type} @ {rk.fmt(o.entry_price, px)}\n"
            f"   Qty {rk.fmt(o.qty, spec.qty_precision)} | SL {rk.fmt(o.sl, px)}"
            + (f" | TP1 {rk.fmt(o.tp1, px)}" if o.tp1 else "")
            + (f" | TP2 {rk.fmt(o.tp2, px)}" if o.tp2 else "")
            + f" | মার্জিন ${rk.fmt(o.estimated_margin)}{oco}\n"
            f"   ID: {o.id}"
        )
    return "\n".join(lines)


def history_text(trades: list[Trade]) -> str:
    if not trades:
        return "📜 এখনো কোনো ক্লোজড ট্রেড নেই।"
    lines = [f"📜 শেষ {len(trades)}টি ট্রেড", _LINE]
    total_net = 0.0
    total_fees = 0.0
    total_funding = 0.0
    wins = 0
    r_sum = 0.0
    for i, t in enumerate(trades, start=1):
        flag = "🟢" if t.net_pnl >= 0 else "🔴"
        lines.append(
            f"#{i} {flag} {t.symbol} {t.side} {t.close_reason} — {_pnl_str(t.net_pnl)} "
            f"(R {rk.fmt(t.r_multiple)})\n"
            f"   {rk.fmt(t.qty)} @ {rk.fmt(t.entry_price)} → {rk.fmt(t.exit_price)} | "
            f"{t.closed_at[:16].replace('T', ' ')} UTC"
        )
        total_net += t.net_pnl
        total_fees += t.total_fees
        total_funding += t.funding_paid
        r_sum += t.r_multiple
        if t.net_pnl >= 0:
            wins += 1
    n = len(trades)
    lines.append(_LINE)
    lines.append(
        f"📊 সামারি: উইনরেট {rk.fmt(wins / n * 100.0, 1)}% | নেট {_pnl_str(total_net)} "
        f"| ফি ${rk.fmt(total_fees, 4)} | ফান্ডিং {_pnl_str(total_funding)} | গড় R {rk.fmt(r_sum / n)}"
    )
    return "\n".join(lines)
