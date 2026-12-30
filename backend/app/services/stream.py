"""Streaming de preços em tempo real.

- Criptomoedas: WebSocket público da Coinbase (24/7, sem chave).
- Ações dos EUA: WebSocket da Finnhub (até 50 símbolos no plano gratuito), durante a sessão.
Cada preço é difundido de imediato aos browsers (services.live) e gravado na base de dados
no máximo a cada WRITE_EVERY_S segundos por símbolo.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select

from ..config import get_settings
from ..db import session_scope
from ..models import Asset, Quote, utcnow
from .live import hub
from .market import is_us_market_open
from .prices import CRYPTO, store_quote, tracked_assets

log = logging.getLogger("stream")
WRITE_EVERY_S = 3.0


class LiveWriter:
    """Publica cada preço e grava-o na base de dados de forma espaçada."""

    def __init__(self) -> None:
        self.meta: dict[str, tuple[str, str, float | None]] = {}  # símbolo -> (tipo, moeda, fecho anterior)
        self.pending: dict[str, dict] = {}
        self.last_write: dict[str, float] = {}

    def load_meta(self, symbols: list[str]) -> None:
        with session_scope() as s:
            for a in s.scalars(select(Asset).where(Asset.symbol.in_(symbols))):
                q = s.get(Quote, a.id)
                self.meta[a.symbol] = (a.asset_type, a.currency, q.prev_close if q else None)

    def tick(self, symbol: str, price: float, ts: datetime, source: str, prev_close: float | None = None,
             extra: dict | None = None) -> None:
        typ, cur, pc = self.meta.get(symbol, ("stock", "USD", None))
        if prev_close is not None:
            pc = prev_close
            self.meta[symbol] = (typ, cur, pc)
        hub.publish(symbol, typ, cur, price, ts, pc, source)
        self.pending[symbol] = {"price": price, "provider_ts": ts, "prev_close": pc, "source": source, **(extra or {})}

    def flush(self, force: bool = False) -> None:
        now = time.monotonic()
        due = [s for s in self.pending if force or now - self.last_write.get(s, 0) >= WRITE_EVERY_S]
        if not due:
            return
        with session_scope() as s:
            for sym in due:
                q = self.pending.pop(sym)
                a = s.scalar(select(Asset).where(Asset.symbol == sym))
                if not a:
                    continue
                prev = s.get(Quote, a.id)
                store_quote(s, a, {
                    "price": q["price"], "prev_close": q.get("prev_close"), "change_pct": None,
                    "day_high": q.get("day_high") or (max(prev.day_high or q["price"], q["price"]) if prev else q["price"]),
                    "day_low": q.get("day_low") or (min(prev.day_low or q["price"], q["price"]) if prev else q["price"]),
                    "volume": q.get("volume") if q.get("volume") is not None else (prev.volume if prev else None),
                    "provider_ts": q["provider_ts"], "source": q["source"],
                })
                self.last_write[sym] = now


def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


async def _flusher(writer: LiveWriter, stop: asyncio.Event) -> None:
    while not stop.is_set():
        await asyncio.sleep(1)
        try:
            writer.flush()
        except Exception:  # noqa: BLE001
            log.exception("falha a gravar preços em direto")


async def run_coinbase(stop: asyncio.Event) -> None:
    import websockets

    writer = LiveWriter()
    products = {v[1]: k for k, v in CRYPTO.items()}
    writer.load_meta(list(CRYPTO))
    flusher = asyncio.create_task(_flusher(writer, stop))
    backoff = 2
    try:
        while not stop.is_set():
            try:
                async with websockets.connect("wss://ws-feed.exchange.coinbase.com", ping_interval=20, max_size=2**20) as ws:
                    await ws.send(json.dumps({"type": "subscribe", "product_ids": list(products), "channels": ["ticker"]}))
                    backoff = 2
                    log.info("stream Coinbase ligado (%s)", ", ".join(products))
                    while not stop.is_set():
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                        if msg.get("type") != "ticker" or msg.get("product_id") not in products:
                            continue
                        writer.tick(products[msg["product_id"]], float(msg["price"]), _iso(msg["time"]), "coinbase-ws",
                                    prev_close=float(msg["open_24h"]) if msg.get("open_24h") else None,
                                    extra={"day_high": float(msg.get("high_24h") or 0) or None,
                                           "day_low": float(msg.get("low_24h") or 0) or None,
                                           "volume": float(msg.get("volume_24h") or 0) or None})
            except Exception as e:  # noqa: BLE001
                log.warning("stream Coinbase desligado: %s — nova tentativa em %ss", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
    finally:
        flusher.cancel()
        writer.flush(force=True)


def _tracked_stock_symbols() -> list[str]:
    with session_scope() as s:
        return [a.symbol for a in tracked_assets(s) if a.asset_type in ("stock", "etf") and a.currency != "EUR"][:50]


def _vigia() -> dict | None:
    from ..v2 import segundo
    from .prices import get_state

    with session_scope() as s:
        st = get_state(s, segundo.CHAVE)
    return st if segundo.vivo(st) else None


async def _do_vigia(st: dict, writer: LiveWriter, stop: asyncio.Event) -> None:
    import websockets

    cab = {"Authorization": f"Bearer {st['chave']}"}
    try:
        cab = {"additional_headers" if int(websockets.__version__.split(".")[0]) >= 14 else "extra_headers": cab}
        async with websockets.connect(st["url"].replace("http", "ws", 1) + "/ao-vivo", ping_interval=20, **cab) as ws:
            writer.load_meta(_tracked_stock_symbols())
            while not stop.is_set() and is_us_market_open(utcnow()):
                for sym, p in json.loads(await asyncio.wait_for(ws.recv(), timeout=30))["a"].items():
                    writer.tick(sym, float(p), utcnow(), "finnhub-ws")
    except Exception as e:  # noqa: BLE001
        log.info("vigia ao segundo: %s", type(e).__name__)


async def run_finnhub(stop: asyncio.Event) -> None:
    st = get_settings()
    if not (st.finnhub_api_key and st.enable_finnhub_ws):
        return
    import websockets

    writer = LiveWriter()
    flusher = asyncio.create_task(_flusher(writer, stop))
    backoff = 5
    try:
        while not stop.is_set():
            if not is_us_market_open(utcnow()):
                await asyncio.sleep(30)
                continue
            seg = await asyncio.to_thread(_vigia)
            if seg:  # a Finnhub só aceita uma ligação por chave, e quem a tem é o vigia ao segundo: os preços vêm de lá
                await _do_vigia(seg, writer, stop)
                await asyncio.sleep(5)
                continue
            try:
                async with websockets.connect(f"wss://ws.finnhub.io?token={st.finnhub_api_key}", ping_interval=20) as ws:
                    backoff = 5
                    subscribed: set[str] = set()
                    last_sync = 0.0
                    while not stop.is_set() and is_us_market_open(utcnow()):
                        if time.monotonic() - last_sync > 120:
                            want = set(_tracked_stock_symbols())
                            writer.load_meta(list(want))
                            for sym in want - subscribed:
                                await ws.send(json.dumps({"type": "subscribe", "symbol": sym}))
                            for sym in subscribed - want:
                                await ws.send(json.dumps({"type": "unsubscribe", "symbol": sym}))
                            subscribed, last_sync = want, time.monotonic()
                        try:
                            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                        except asyncio.TimeoutError:
                            continue
                        if msg.get("type") == "trade":
                            latest: dict[str, tuple[float, int]] = {}
                            for tr in msg.get("data", []):
                                if tr.get("s") in subscribed and tr.get("p"):
                                    latest[tr["s"]] = (float(tr["p"]), int(tr["t"]))
                            for sym, (p, t) in latest.items():
                                writer.tick(sym, p, datetime.fromtimestamp(t / 1000, tz=timezone.utc).replace(tzinfo=None), "finnhub-ws")
            except Exception as e:  # noqa: BLE001
                log.warning("stream Finnhub desligado: %s — nova tentativa em %ss", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)
    finally:
        flusher.cancel()
        writer.flush(force=True)


async def run_stream(stop: asyncio.Event) -> None:
    await asyncio.gather(run_coinbase(stop), run_finnhub(stop))
