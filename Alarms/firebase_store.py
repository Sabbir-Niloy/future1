"""
firebase_store.py — Async wrapper around Cloud Firestore (Spark Free Tier).

Every blocking firebase-admin call runs inside a thread pool via
asyncio.to_thread, so the asyncio event loop is never blocked.

Firestore cost control (Spark free tier = 20k writes/day, 50k reads/day):
  - live ticks stay IN MEMORY; Firestore is written only on state changes
    (order create/fill/cancel, TP1, SL, close, funding settlement, config change).
  - unrealized PnL is never persisted.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

import firebase_admin
from firebase_admin import credentials, firestore

from models import DailyStats, Order, Position, Settings, Trade

log = logging.getLogger("store")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pick(model_cls, doc: dict):
    """Build a model instance from a Firestore dict, ignoring unknown keys."""
    if not doc:
        return model_cls()
    clean = {k: v for k, v in doc.items() if k in model_cls.model_fields}
    return model_cls(**clean)


class FirestoreStore:
    """Async facade over the synchronous firebase-admin Firestore client."""

    def __init__(self, credentials_path: str) -> None:
        if not firebase_admin._apps:
            cred = credentials.Certificate(credentials_path)
            firebase_admin.initialize_app(cred)
        self.db = firestore.client()
        log.info("Firestore client ready (project=%s)", getattr(self.db, "project", "?"))

    # ------------------------------------------------------------------ utils
    async def _run(self, fn, *args):
        return await asyncio.to_thread(fn, *args)

    # ---------------------------------------------------------------- settings
    async def get_settings(self) -> Settings:
        def work() -> dict:
            snap = self.db.collection("config").document("settings").get()
            return snap.to_dict() or {}

        doc = await self._run(work)
        s = _pick(Settings, doc)
        if not doc:
            s.updated_at = _now_iso()
            await self.save_settings(s)
        return s

    async def save_settings(self, s: Settings) -> None:
        s.updated_at = _now_iso()
        data = s.model_dump()
        await self._run(lambda: self.db.collection("config").document("settings").set(data))

    # ---------------------------------------------------------------- orders
    async def save_order(self, o: Order) -> None:
        o.updated_at = _now_iso()
        data = o.model_dump()
        await self._run(lambda: self.db.collection("orders").document(o.id).set(data))

    async def get_order(self, order_id: str) -> Optional[Order]:
        def work() -> Optional[dict]:
            snap = self.db.collection("orders").document(order_id).get()
            return snap.to_dict() if snap.exists else None

        doc = await self._run(work)
        return _pick(Order, doc) if doc else None

    async def get_active_orders(self) -> list[Order]:
        def work() -> list[dict]:
            snaps = (
                self.db.collection("orders")
                .where("status", "in", ["PENDING_CONFIRM", "OPEN"])
                .stream()
            )
            return [s.to_dict() for s in snaps]

        docs = await self._run(work)
        return [_pick(Order, d) for d in docs if d]

    # ---------------------------------------------------------------- positions
    async def save_position(self, p: Position) -> None:
        data = p.model_dump()
        await self._run(lambda: self.db.collection("positions").document(p.symbol).set(data))

    async def delete_position(self, symbol: str) -> None:
        await self._run(lambda: self.db.collection("positions").document(symbol).delete())

    async def get_positions(self) -> list[Position]:
        def work() -> list[dict]:
            return [s.to_dict() for s in self.db.collection("positions").stream()]

        docs = await self._run(work)
        return [_pick(Position, d) for d in docs if d]

    # ---------------------------------------------------------------- trades
    async def save_trade(self, t: Trade) -> None:
        data = t.model_dump()
        await self._run(lambda: self.db.collection("trades").document(t.id).set(data))

    async def get_recent_trades(self, n: int) -> list[Trade]:
        def work() -> list[dict]:
            snaps = (
                self.db.collection("trades")
                .order_by("closed_at", direction=firestore.Query.DESCENDING)
                .limit(int(n))
                .stream()
            )
            return [s.to_dict() for s in snaps]

        docs = await self._run(work)
        return [_pick(Trade, d) for d in docs if d]

    # ---------------------------------------------------------------- daily stats
    async def get_daily_stats(self, date: str) -> Optional[DailyStats]:
        def work() -> Optional[dict]:
            snap = self.db.collection("daily_stats").document(date).get()
            return snap.to_dict() if snap.exists else None

        doc = await self._run(work)
        return _pick(DailyStats, doc) if doc else None

    async def save_daily_stats(self, s: DailyStats) -> None:
        data = s.model_dump()
        await self._run(lambda: self.db.collection("daily_stats").document(s.date).set(data))

    # ---------------------------------------------------------------- logs
    async def add_log(self, level: str, event: str, message: str, symbol: Optional[str] = None) -> None:
        data = {
            "level": level,
            "event": event,
            "message": message,
            "symbol": symbol,
            "timestamp": _now_iso(),
        }
        try:
            await self._run(lambda: self.db.collection("logs").document().set(data))
        except Exception:
            log.exception("add_log failed (event=%s)", event)
