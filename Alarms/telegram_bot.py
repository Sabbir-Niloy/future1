"""
telegram_bot.py — Private Telegram control plane (Bengali UX, inline buttons).

Security: every update/callback is ignored unless
update.effective_user.id == ALLOWED_TELEGRAM_USER_ID. Unauthorized attempts
are logged to Firestore (logs collection).

Flow: /short /long /oco  ->  confirmation card (60s expiry)  ->  ✅ confirm / ❌ cancel
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional
from uuid import uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

import notifications as N
import risk_engine as rk
from broker_demo import OrderRejected
from config import CONFIRM_EXPIRY_SECONDS, HISTORY_LIMIT_MAX

log = logging.getLogger("tg")


# ================================================================= helpers

def _cb(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _broker(context: ContextTypes.DEFAULT_TYPE):
    return context.application.bot_data["broker"]


def _env(context: ContextTypes.DEFAULT_TYPE):
    return context.application.bot_data["env"]


class UsageError(Exception):
    """Bad command syntax — message is already Bengali/user-facing."""


def _authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    env = _env(context)
    user = update.effective_user
    if user is None or user.id != env.allowed_telegram_user_id:
        log.warning("Unauthorized attempt: user_id=%s", getattr(user, "id", "?"))
        broker = _broker(context)
        asyncio.ensure_future(
            broker.store.add_log(
                "WARNING", "unauthorized",
                f"telegram user_id={getattr(user, 'id', '?')} username={getattr(user, 'username', '?')}",
            )
        )
        return False
    return True


def _tofloat(token: str, name: str) -> float:
    try:
        v = float(token)
    except ValueError:
        raise UsageError(f"'{name}' সংখ্যা হতে হবে (পেয়েছি: {token})। যেমন: {name} 1451.5")
    return v


# ================================================================= parsers

_TYPE_MAP = {
    "limit": "LIMIT", "l": "LIMIT",
    "stop": "STOP_MARKET", "stopmarket": "STOP_MARKET", "stop_market": "STOP_MARKET", "s": "STOP_MARKET",
    "market": "MARKET", "mkt": "MARKET", "m": "MARKET",
}


def parse_signal(args: list[str]) -> dict:
    """Parse: ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1 type limit"""
    if len(args) < 3:
        raise UsageError(
            "ব্যবহার: /short ETH 1451 sl 1460 tp1 1435 tp2 1422 risk 1 type limit\n"
            "(type = limit|stop|market — না দিলে limit ধরা হবে)"
        )
    symbol = rk.normalize_symbol(args[0])
    entry = _tofloat(args[1], "entry")
    kv: dict[str, str] = {}
    i = 2
    while i < len(args):
        k = args[i].lower().strip("-")
        if k in ("sl", "tp1", "tp2", "risk", "type"):
            if i + 1 >= len(args):
                raise UsageError(f"'{k}'-এর মান নেই। যেমন: {k} 1460")
            kv[k] = args[i + 1]
            i += 2
        else:
            raise UsageError(f"অজানা প্যারামিটার: {args[i]}")
    if "sl" not in kv:
        raise UsageError("SL আবশ্যক! যেমন: sl 1460")
    sl = _tofloat(kv["sl"], "sl")
    tp1 = _tofloat(kv["tp1"], "tp1") if "tp1" in kv else None
    tp2 = _tofloat(kv["tp2"], "tp2") if "tp2" in kv else None
    risk = _tofloat(kv["risk"], "risk") if "risk" in kv else None
    otype = _TYPE_MAP.get(kv.get("type", "limit").lower())
    if otype is None:
        raise UsageError("type হতে হবে limit|stop|market।")
    return dict(symbol=symbol, entry=entry, sl=sl, tp1=tp1, tp2=tp2, risk_pct=risk, otype=otype)


def parse_oco(args: list[str]):
    """Parse: ETH 1451 sl 1460 tp 1435,1422 | 1470 sl 1480 tp 1485,1495"""
    text = " ".join(args)
    if "|" not in text:
        raise UsageError(
            "OCO ফরম্যাট: /oco ETH 1451 sl 1460 tp 1435,1422 | 1470 sl 1480 tp 1485,1495\n"
            "(দুই লেগ | দিয়ে আলাদা করুন; TP কমা দিয়ে TP1,TP2)"
        )
    parts = [p.strip() for p in text.split("|") if p.strip()]
    if len(parts) != 2:
        raise UsageError("ঠিক ২টি লেগ দিন — | দিয়ে আলাদা করুন।")

    def parse_leg(part: str) -> dict:
        toks = part.split()
        if not toks:
            raise UsageError("খালি লেগ।")
        try:
            float(toks[0])
        except ValueError:
            toks = toks[1:]  # first token is the symbol — skip it
        if len(toks) < 3:
            raise UsageError("লেগ ফরম্যাট: 1451 sl 1460 tp 1435,1422")
        entry = _tofloat(toks[0], "entry")
        kv: dict[str, str] = {}
        i = 1
        while i < len(toks):
            k = toks[i].lower().strip("-")
            if k in ("sl", "tp", "risk"):
                if i + 1 >= len(toks):
                    raise UsageError(f"'{k}'-এর মান নেই।")
                kv[k] = toks[i + 1]
                i += 2
            else:
                raise UsageError(f"অজানা প্যারামিটার লেগে: {toks[i]}")
        if "sl" not in kv:
            raise UsageError("প্রতিটি লেগে sl আবশ্যক।")
        leg = {"entry": entry, "sl": _tofloat(kv["sl"], "sl"), "tp1": None, "tp2": None,
               "risk": _tofloat(kv["risk"], "risk") if "risk" in kv else None}
        if "tp" in kv:
            tps = [t.strip() for t in kv["tp"].split(",") if t.strip()]
            leg["tp1"] = _tofloat(tps[0], "tp1") if tps else None
            leg["tp2"] = _tofloat(tps[1], "tp2") if len(tps) > 1 else None
        return leg

    symbol = rk.normalize_symbol(parts[0].split()[0])
    return symbol, [parse_leg(parts[0]), parse_leg(parts[1])]


# ================================================================= cards & expiry

async def _send_order_card(update: Update, context: ContextTypes.DEFAULT_TYPE, order, warnings: list[str]) -> None:
    broker = _broker(context)
    kb = InlineKeyboardMarkup([[
        _cb("✅ কনফার্ম", f"cfm:{order.id}"),
        _cb("❌ বাতিল", f"cxlo:{order.id}"),
    ]])
    msg = await update.message.reply_text(N.order_card(order, warnings, broker), reply_markup=kb)
    _schedule_expiry(context, msg.chat_id, msg.message_id, group=None, order_id=order.id)


async def _send_oco_card(update: Update, context: ContextTypes.DEFAULT_TYPE, made: list, symbol: str, last: float, group: str) -> None:
    broker = _broker(context)
    kb = InlineKeyboardMarkup([[
        _cb("✅ উভয় লেগ কনফার্ম", f"cfmoco:{group}"),
        _cb("❌ বাতিল", f"cxloco:{group}"),
    ]])
    msg = await update.message.reply_text(N.oco_card(made, broker, symbol, last), reply_markup=kb)
    _schedule_expiry(context, msg.chat_id, msg.message_id, group=group, order_id=None)


def _schedule_expiry(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int,
                     group: Optional[str], order_id: Optional[str]) -> None:
    if context.job_queue is None:
        return
    context.job_queue.run_once(
        _expire_confirmation, when=CONFIRM_EXPIRY_SECONDS,
        data={"chat_id": chat_id, "message_id": message_id, "group": group, "order_id": order_id},
        name=f"expiry-{order_id or group}",
    )


async def _expire_confirmation(context: ContextTypes.DEFAULT_TYPE) -> None:
    data = context.job.data
    broker = _broker(context)
    try:
        if data.get("order_id"):
            order = broker.orders.get(data["order_id"])
            if order is not None and order.status == "PENDING_CONFIRM":
                await broker.cancel_order(order.id)
        elif data.get("group"):
            for o in list(broker.orders.values()):
                if o.oco_group == data["group"] and o.status == "PENDING_CONFIRM":
                    await broker.cancel_order(o.id)
        await context.bot.edit_message_text(
            chat_id=data["chat_id"], message_id=data["message_id"],
            text="⏰ সময় শেষ (৬০ সেকেন্ড) — অর্ডার অটো-ক্যানসেল হয়েছে।",
        )
    except Exception:
        log.debug("expiry cleanup skipped", exc_info=True)


# ================================================================= commands

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    s = broker.settings
    pause_btn = _cb("▶️ চালু", "resume") if not s.bot_enabled else _cb("⏸ পজ", "pause")
    kb = InlineKeyboardMarkup([
        [_cb("📊 স্ট্যাটাস", "m_status"), _cb("📋 ওপেন অর্ডার", "m_orders")],
        [_cb("📈 আজকের রিপোর্ট", "m_today"), _cb("📜 হিস্ট্রি", "m_history")],
        [pause_btn, _cb("❓ সাহায্য", "m_help")],
    ])
    await update.message.reply_text(N.start_dashboard(broker), reply_markup=kb)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await update.message.reply_text(N.help_text())


async def cmd_short(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await _signal_entry(update, context, side="SHORT")


async def cmd_long(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await _signal_entry(update, context, side="LONG")


async def _signal_entry(update: Update, context: ContextTypes.DEFAULT_TYPE, side: str) -> None:
    broker = _broker(context)
    try:
        p = parse_signal(context.args)
    except UsageError as e:
        await update.message.reply_text(N.error_text(str(e)))
        return
    try:
        order, warnings = await broker.draft_order(side=side, **p)
    except OrderRejected as e:
        await update.message.reply_text(N.error_text(str(e)))
        return
    await _send_order_card(update, context, order, warnings)


async def cmd_oco(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    try:
        symbol, legs = parse_oco(context.args)
    except UsageError as e:
        await update.message.reply_text(N.error_text(str(e)))
        return
    tick = broker.md.get_tick(symbol)
    if tick is None or tick.last_price <= 0:
        await update.message.reply_text(N.error_text("⌛ লাইভ মার্কেট ডেটা আসছে না — কয়েক সেকেন্ড পরে চেষ্টা করুন।"))
        return
    last = tick.last_price
    group = f"oco-{uuid4().hex[:8]}"
    made: list = []
    try:
        for leg in legs:
            side = "SHORT" if leg["sl"] > leg["entry"] else "LONG"
            if side == "SHORT":
                otype = "LIMIT" if leg["entry"] > last else "STOP_MARKET"
            else:
                otype = "LIMIT" if leg["entry"] < last else "STOP_MARKET"
            order, warnings = await broker.draft_order(
                side=side, symbol=symbol, entry=leg["entry"], sl=leg["sl"],
                tp1=leg["tp1"], tp2=leg["tp2"], risk_pct=leg["risk"],
                otype=otype, oco_group=group, note="OCO leg",
            )
            made.append((order, warnings))
    except OrderRejected as e:
        for o, _ in made:
            await broker.cancel_order(o.id)
        await update.message.reply_text(N.error_text(f"{e}\n(আগের লেগটিও বাতিল করা হয়েছে।)"))
        return
    await _send_oco_card(update, context, made, symbol, last, group)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await update.message.reply_text(N.status_text(_broker(context)))


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    orders = broker.open_orders()
    kb_rows = []
    for o in orders:
        spec = broker.spec(o.symbol)
        kb_rows.append([_cb(
            f"❌ {o.symbol} {o.side} {o.type} @ {rk.fmt(o.entry_price, spec.price_precision)}",
            f"cxl:{o.id}",
        )])
    if orders:
        kb_rows.append([_cb("🛑 সব ক্যানসেল", "cxlall")])
    kb = InlineKeyboardMarkup(kb_rows) if kb_rows else None
    await update.message.reply_text(N.orders_text(orders, broker), reply_markup=kb)


async def cmd_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /close ETH 50   (২য় সংখ্যা = %; 100 = ফুল ক্লোজ)"))
        return
    symbol = rk.normalize_symbol(context.args[0])
    pos = broker.positions.get(symbol)
    if pos is None:
        await update.message.reply_text(N.error_text(f"⚠️ {symbol}-এ কোনো ওপেন পজিশন নেই।"))
        return
    try:
        pct = _tofloat(context.args[1], "pct") if len(context.args) > 1 else 50.0
    except UsageError as e:
        await update.message.reply_text(N.error_text(str(e)))
        return
    pct = max(1.0, min(100.0, pct))
    tick = broker.md.get_tick(symbol)
    spec = broker.spec(symbol)
    last = tick.last_price if tick else pos.entry_price
    text = N.close_confirm_card(symbol, pos, pct, last, spec)
    kb = InlineKeyboardMarkup([[
        _cb(f"🔒 ক্লোজ {rk.fmt(pct, 0)}%", f"cls:{symbol}:{rk.fmt(pct, 0)}"),
        _cb("❌ থাক", "noop"),
    ]])
    await update.message.reply_text(text, reply_markup=kb)


async def cmd_be(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /be ETH"))
        return
    try:
        await update.message.reply_text(await broker.move_to_breakeven(context.args[0]))
    except OrderRejected as e:
        await update.message.reply_text(N.error_text(str(e)))


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    n = 10
    if context.args:
        try:
            n = max(1, min(int(context.args[0]), HISTORY_LIMIT_MAX))
        except ValueError:
            await update.message.reply_text(N.error_text("ব্যবহার: /history 10"))
            return
    trades = await broker.get_history(n)
    await update.message.reply_text(N.history_text(trades))


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /balance 20"))
        return
    try:
        await update.message.reply_text(await broker.set_balance(_tofloat(context.args[0], "amount")))
    except OrderRejected as e:
        await update.message.reply_text(N.error_text(str(e)))


async def cmd_risk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /risk 1"))
        return
    try:
        await update.message.reply_text(await broker.set_risk(_tofloat(context.args[0], "risk")))
    except OrderRejected as e:
        await update.message.reply_text(N.error_text(str(e)))


async def cmd_maxloss(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /maxloss 2"))
        return
    try:
        await update.message.reply_text(await broker.set_maxloss(_tofloat(context.args[0], "maxloss")))
    except OrderRejected as e:
        await update.message.reply_text(N.error_text(str(e)))


async def cmd_lev(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not context.args:
        await update.message.reply_text(N.error_text("ব্যবহার: /lev 5"))
        return
    try:
        await update.message.reply_text(await broker.set_leverage(int(context.args[0])))
    except (OrderRejected, ValueError) as e:
        await update.message.reply_text(N.error_text(str(e)))


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await update.message.reply_text(await _broker(context).pause())


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    await update.message.reply_text(await _broker(context).resume())


async def cmd_reset_daily(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update, context):
        return
    broker = _broker(context)
    if not broker.settings.daily_locked:
        await update.message.reply_text("ℹ️ আজ লক করা হয়নি — রিসেট করার দরকার নেই।")
        return
    kb = InlineKeyboardMarkup([[
        _cb("🔓 হ্যাঁ, আনলক করুন", "rdyes"),
        _cb("❌ থাক", "noop"),
    ]])
    await update.message.reply_text(
        "⚠️ আজকের ডেইলি লস লিমিট ছোঁয়া ছিল। আনলক করলে আবার এন্ট্রি নেওয়া যাবে।\nনিশ্চিত?",
        reply_markup=kb,
    )


# ================================================================= callback router

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not _authorized(update, context):
        await query.answer(N.unauthorized_text(update.effective_user.id if update.effective_user else 0))
        return
    await query.answer()
    broker = _broker(context)
    data = query.data or ""

    try:
        if data == "noop":
            await query.edit_message_reply_markup(reply_markup=None)
            return

        if data.startswith("cfm:"):
            res = await broker.confirm_order(data[4:])
            await query.edit_message_text(res)

        elif data.startswith("cxlo:"):
            res = await broker.cancel_order(data[5:])
            await query.edit_message_text(res)

        elif data.startswith("cfmoco:"):
            group = data[7:]
            results = []
            for o in list(broker.orders.values()):
                if o.oco_group == group and o.status == "PENDING_CONFIRM":
                    results.append(await broker.confirm_order(o.id))
            await query.edit_message_text("\n".join(results) if results else "⏰ কিছু কনফার্ম করার নেই।")

        elif data.startswith("cxloco:"):
            await query.edit_message_text(await broker.cancel_group(data[7:]))

        elif data.startswith("cxl:"):
            res = await broker.cancel_order(data[4:])
            await query.edit_message_text(res)

        elif data == "cxlall":
            await query.edit_message_text(await broker.cancel_all_orders())

        elif data.startswith("cls:"):
            _, symbol, pct = data.split(":")
            res = await broker.market_close(symbol, float(pct))
            await query.edit_message_text(res)

        elif data == "pause":
            await query.edit_message_text(await broker.pause())

        elif data == "resume":
            await query.edit_message_text(await broker.resume())

        elif data == "rdyes":
            await query.edit_message_text(await broker.reset_daily())

        elif data == "m_status":
            await query.edit_message_text(N.status_text(broker))

        elif data == "m_orders":
            orders = broker.open_orders()
            await query.edit_message_text(N.orders_text(orders, broker))

        elif data == "m_today":
            st = broker.daily_stats
            await query.edit_message_text(N.daily_report(st, broker.settings.wallet_balance).replace(
                "🔓 নতুন দিন — ডেইলি লক রিসেট হয়েছে। শুভকামনা! 🍀",
                "🛡 অবশিষ্ট ডেইলি রিস্ক বাজেট: $" + rk.fmt(max(
                    st.starting_balance * broker.settings.daily_max_loss_pct / 100.0 - st.realized_pnl, 0.0)),
            ))

        elif data == "m_history":
            trades = await broker.get_history(10)
            await query.edit_message_text(N.history_text(trades))

        elif data == "m_help":
            await query.edit_message_text(N.help_text())

        else:
            await query.edit_message_text("⚠️ অজানা বাটন।")
    except OrderRejected as e:
        await query.edit_message_text(N.error_text(str(e)))
    except Exception:
        log.exception("callback failed: %s", data)
        await query.edit_message_text(N.error_text("ভেতরের সমস্যা হয়েছে — আবার চেষ্টা করুন।"))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled telegram error", exc_info=context.error)
    try:
        if isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(N.error_text("ভেতরের সমস্যা হয়েছে — আবার চেষ্টা করুন।"))
    except Exception:
        pass


# ================================================================= wiring

async def daily_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """00:02 UTC (06:02 BDT) — send yesterday's report and reset the daily lock."""
    broker = _broker(context)
    env = _env(context)
    try:
        text = await broker.daily_roll()
        await context.bot.send_message(chat_id=env.allowed_telegram_user_id, text=text)
    except Exception:
        log.exception("daily report job failed")


def make_notifier(app: Application, chat_id: int):
    """Returns async fn(text, keyboard=None) that pushes alerts to the owner's chat."""

    async def notify(text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
        try:
            await app.bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard)
        except Exception:
            log.exception("notify send failed")

    return notify


def build_application(env, broker, post_init, post_shutdown) -> Application:
    app = (
        Application.builder()
        .token(env.telegram_bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["broker"] = broker
    app.bot_data["env"] = env

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("short", cmd_short))
    app.add_handler(CommandHandler("long", cmd_long))
    app.add_handler(CommandHandler("oco", cmd_oco))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("orders", cmd_orders))
    app.add_handler(CommandHandler("close", cmd_close))
    app.add_handler(CommandHandler("be", cmd_be))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("risk", cmd_risk))
    app.add_handler(CommandHandler("maxloss", cmd_maxloss))
    app.add_handler(CommandHandler("lev", cmd_lev))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("reset_daily", cmd_reset_daily))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    return app
