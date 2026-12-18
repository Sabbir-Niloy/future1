"""
main.py — Orchestrator: Firestore store, market data feeds, DemoBroker,
Telegram bot, 00:02 UTC daily scheduler, graceful shutdown (SIGINT/SIGTERM).

Run:  python main.py
"""
from __future__ import annotations

import logging
import signal
import sys
from datetime import time as dtime, timezone

from config import DAILY_REPORT_UTC_HOUR, DAILY_REPORT_UTC_MINUTE, EnvSettings
from firebase_store import FirestoreStore
from market_data import MarketData

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
log = logging.getLogger("main")


def main() -> None:
    env = EnvSettings()

    # --- config sanity -------------------------------------------------
    if not env.telegram_bot_token or env.telegram_bot_token == "your_bot_token_here":
        print("❌ .env-এ TELEGRAM_BOT_TOKEN সেট করুন (BotFather থেকে) — README_BN.md দেখুন।")
        sys.exit(1)
    if not env.allowed_telegram_user_id:
        print("❌ .env-এ ALLOWED_TELEGRAM_USER_ID সেট করুন (@userinfobot থেকে) — README_BN.md দেখুন।")
        sys.exit(1)
    if env.mode.upper() != "DEMO":
        print("⚠️ MODE=LIVE এখনো সাপোর্ট করা হয়নি (broker_binance_stub.py দেখুন)। MODE=DEMO রাখুন।")
        sys.exit(1)

    # --- Firebase -------------------------------------------------------
    try:
        store = FirestoreStore(env.firebase_credentials_path)
    except FileNotFoundError:
        print(
            "❌ serviceAccountKey.json পাওয়া যায়নি — FIREBASE_CREDENTIALS_PATH ঠিক করুন।\n"
            "   Firebase Spark সেটআপ: README_BN.md-এর 'ফায়ারবেজ সেটআপ' সেকশন দেখুন।"
        )
        sys.exit(1)
    except Exception as e:
        print(f"❌ Firestore init ব্যর্থ: {e}")
        sys.exit(1)

    # --- Engine + market data -------------------------------------------
    md = MarketData(env.symbols)

    # Import here so the DEMO broker can be swapped for the LIVE one later:
    if env.mode.upper() == "DEMO":
        from broker_demo import DemoBroker
        broker = DemoBroker(store, md)
    else:  # pragma: no cover — future LIVE path
        from broker_binance_stub import BinanceLiveBroker
        broker = BinanceLiveBroker(store, md)

    # --- Telegram app -----------------------------------------------------
    import telegram_bot as tg

    async def post_init(application) -> None:
        # Recover state from Firestore, bootstrap exchange info + initial prices.
        await broker.startup()
        await md.bootstrap()
        md.set_tick_handler(broker.on_tick)

        notifier = tg.make_notifier(application, env.allowed_telegram_user_id)
        broker.set_notifier(notifier)
        md.set_disconnect_notifier(notifier)

        application.create_task(md.run())

        if application.job_queue is not None:
            application.job_queue.run_daily(
                tg.daily_report_job,
                time=dtime(hour=DAILY_REPORT_UTC_HOUR, minute=DAILY_REPORT_UTC_MINUTE, tzinfo=timezone.utc),
                name="daily_report",
            )
            log.info("Daily report scheduled at %02d:%02d UTC (06:02 AM BDT)",
                     DAILY_REPORT_UTC_HOUR, DAILY_REPORT_UTC_MINUTE)
        else:
            log.warning("JobQueue unavailable — daily report disabled "
                        "(pip install 'python-telegram-bot[job-queue]')")

        await notifier(
            "🟢 বট চালু হয়েছে!\n"
            f"💱 সিম্বল: {', '.join(env.symbols)}\n"
            f"💵 ওয়ালেট: ${broker.settings.wallet_balance:.2f} | লিভারেজ: {broker.settings.leverage}x\n"
            "/start দিয়ে ড্যাশবোর্ড দেখুন।"
        )
        log.info("Bot is live (MODE=%s, symbols=%s)", env.mode, ",".join(env.symbols))

    async def post_shutdown(application) -> None:
        log.info("Shutting down market data ...")
        await md.stop()
        try:
            await broker.store.add_log("INFO", "shutdown", "graceful shutdown complete")
        except Exception:
            pass
        log.info("Goodbye — state was persisted to Firestore on every change.")

    application = tg.build_application(env, broker, post_init, post_shutdown)

    log.info("Starting polling — press Ctrl+C to stop gracefully.")
    # run_polling installs SIGINT/SIGTERM handlers: clean shutdown, no orphan tasks.
    application.run_polling(
        poll_interval=1.0,
        timeout=20,
        stop_signals=(signal.SIGINT, signal.SIGTERM),
    )


if __name__ == "__main__":
    main()
