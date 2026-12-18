"""
market_data.py — Binance USDT-M Futures live public market data.

- REST bootstrap: /fapi/v1/exchangeInfo (tickSize, stepSize, minQty, minNotional)
  with safe fallback specs if rate-limited, plus initial prices from
  /fapi/v1/premiumIndex (mark price, funding rate, next funding time) and
  /fapi/v1/ticker/price (last price).
- WebSocket: combined stream <symbol>@aggTrade + <symbol>@markPrice@1s.
  * Last price  (aggTrade)        -> LIMIT & STOP_MARKET entry fills
  * Mark price  (markPrice@1s)    -> SL, Liquidation, Unrealized PnL (like Binance)
- Auto-reconnect with exponential backoff (1s -> 2s -> 4s ... max 30s) and a
  Telegram alert if disconnected for more than 60s.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import aiohttp
import websockets

import risk_engine as rk
from config import (
    DISCONNECT_ALERT_AFTER_SEC,
    FAPI_REST_BASE,
    FAPI_WS_COMBINED,
    RECONNECT_BASE_DELAY,
    RECONNECT_MAX_DELAY,
    WS_STALE_TIMEOUT,
    fallback_spec,
)
from models import MarketTick, SymbolSpec

log = logging.getLogger("mktdata")


class MarketData:
    def __init__(self, symbols: list[str]) -> None:
        self.symbols: list[str] = [rk.normalize_symbol(s) for s in symbols]
        self.specs: dict[str, SymbolSpec] = {}
        self.ticks: dict[str, MarketTick] = {}
        self.connected: bool = False
        self._on_tick = None                 # async fn(tick)
        self._on_disconnect = None           # async fn(text)
        self._stop_evt = asyncio.Event()
        self._disconnect_since: float | None = None
        self._disconnect_alerted = False

    # ------------------------------------------------------------- wiring
    def set_tick_handler(self, fn) -> None:
        self._on_tick = fn

    def set_disconnect_notifier(self, fn) -> None:
        self._on_disconnect = fn

    def get_tick(self, symbol: str) -> MarketTick | None:
        return self.ticks.get(rk.normalize_symbol(symbol))

    def ensure_spec(self, symbol: str) -> SymbolSpec:
        symbol = rk.normalize_symbol(symbol)
        if symbol not in self.specs:
            self.specs[symbol] = fallback_spec(symbol)
        return self.specs[symbol]

    # ------------------------------------------------------------- REST bootstrap
    async def bootstrap(self) -> None:
        fetched = await self._fetch_exchange_info()
        self.specs.update(fetched)
        for s in self.symbols:
            self.ensure_spec(s)
        await self._fetch_initial_prices()
        log.info(
            "Bootstrap complete: specs=%s, initial prices fetched for %s",
            ",".join(self.specs), ",".join(self.symbols),
        )

    async def _fetch_exchange_info(self) -> dict[str, SymbolSpec]:
        out: dict[str, SymbolSpec] = {}
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.get(f"{FAPI_REST_BASE}/fapi/v1/exchangeInfo") as r:
                    r.raise_for_status()
                    data = await r.json()
            for si in data.get("symbols", []):
                sym = (si.get("symbol") or "").upper()
                if sym not in self.symbols or si.get("status") not in (None, "TRADING"):
                    continue
                spec = fallback_spec(sym)
                for f in si.get("filters", []):
                    ft = f.get("filterType")
                    if ft == "PRICE_FILTER":
                        spec.tick_size = float(f.get("tickSize") or spec.tick_size)
                    elif ft == "LOT_SIZE":
                        spec.step_size = float(f.get("stepSize") or spec.step_size)
                        spec.min_qty = float(f.get("minQty") or spec.min_qty)
                    elif ft == "MIN_NOTIONAL":
                        spec.min_notional = float(f.get("notional") or spec.min_notional)
                out[sym] = spec
        except Exception as e:
            log.warning("exchangeInfo fetch failed (%s) — fallback specs ব্যবহার হচ্ছে", e)
        return out

    async def _fetch_initial_prices(self) -> None:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            for sym in self.symbols:
                tick = self.ticks.get(sym) or MarketTick(symbol=sym)
                try:
                    async with sess.get(
                        f"{FAPI_REST_BASE}/fapi/v1/premiumIndex", params={"symbol": sym}
                    ) as r:
                        r.raise_for_status()
                        d = await r.json()
                    tick.mark_price = float(d.get("markPrice") or 0)
                    tick.funding_rate = float(d.get("lastFundingRate") or 0)
                    nf = d.get("nextFundingTime")
                    tick.next_funding_time = int(nf) if nf else None

                    async with sess.get(
                        f"{FAPI_REST_BASE}/fapi/v1/ticker/price", params={"symbol": sym}
                    ) as r2:
                        r2.raise_for_status()
                        d2 = await r2.json()
                    tick.last_price = float(d2.get("price") or 0)
                except Exception as e:
                    log.warning("initial price fetch failed for %s: %s", sym, e)
                tick.ts = time.time()
                self.ticks[sym] = tick

    # ------------------------------------------------------------- websocket loop
    async def run(self) -> None:
        """Reconnect loop — exponential backoff, 60s+ downtime alerts."""
        backoff = RECONNECT_BASE_DELAY
        while not self._stop_evt.is_set():
            try:
                await self._listen()
                backoff = RECONNECT_BASE_DELAY
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("WS error: %s", e)

            if self._stop_evt.is_set():
                break
            self.connected = False
            if self._disconnect_since is None:
                self._disconnect_since = time.time()

            downtime = time.time() - self._disconnect_since
            if (
                downtime > DISCONNECT_ALERT_AFTER_SEC
                and not self._disconnect_alerted
                and self._on_disconnect
            ):
                self._disconnect_alerted = True
                try:
                    await self._on_disconnect(
                        f"⚠️ মার্কেট ডেটা {int(downtime)} সেকেন্ড ডিসকানেক্ট — "
                        "পুনঃসংযোগের চেষ্টা চলছে... (চলমান SL/TP শেষ দামে কাজ করছে)"
                    )
                except Exception:
                    log.exception("disconnect notify failed")

            log.info("Reconnecting in %.1fs ...", backoff)
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(backoff * 2, RECONNECT_MAX_DELAY)

    async def _listen(self) -> None:
        agg = "/".join(f"{s.lower()}@aggTrade" for s in self.symbols)
        mkp = "/".join(f"{s.lower()}@markPrice@1s" for s in self.symbols)
        url = FAPI_WS_COMBINED + agg + "/" + mkp
        log.info("Connecting WS: %s", url)

        async with websockets.connect(
            url, ping_interval=20, ping_timeout=10, close_timeout=5, max_queue=4096,
        ) as ws:
            self.connected = True
            self._disconnect_since = None
            self._disconnect_alerted = False
            log.info("WS connected: %s", ",".join(self.symbols))

            while not self._stop_evt.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=WS_STALE_TIMEOUT)
                except asyncio.TimeoutError:
                    log.warning("WS stale (%.0fs without messages) — reconnecting", WS_STALE_TIMEOUT)
                    break
                await self._handle_raw(raw)

        self.connected = False
        if self._disconnect_since is None:
            self._disconnect_since = time.time()

    async def _handle_raw(self, raw) -> None:
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            return
        data = msg.get("data") or msg
        stream = msg.get("stream", "")
        sym = (data.get("s") or "").upper()
        if sym not in self.symbols:
            return

        tick = self.ticks.get(sym)
        if tick is None:
            tick = MarketTick(symbol=sym)
            self.ticks[sym] = tick

        changed = False
        if "@aggTrade" in stream or data.get("e") == "aggTrade":
            try:
                tick.last_price = float(data["p"])
                changed = True
            except (KeyError, TypeError, ValueError):
                pass
        elif "markPrice" in stream or data.get("e") == "markPriceUpdate":
            try:
                tick.mark_price = float(data["p"])
                tick.funding_rate = float(data.get("r") or 0)
                nf = data.get("T")
                tick.next_funding_time = int(nf) if nf else None
                changed = True
            except (TypeError, ValueError):
                pass

        if changed:
            tick.ts = time.time()
            if self._on_tick is not None:
                try:
                    await self._on_tick(tick)
                except Exception:
                    log.exception("tick handler failed for %s", sym)

    # ------------------------------------------------------------- shutdown
    async def stop(self) -> None:
        self._stop_evt.set()
