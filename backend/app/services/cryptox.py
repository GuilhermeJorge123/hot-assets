"""Universo de cripto da Revolut X, com histórico diário fiável.

- Lista de moedas: API pública da Revolut X (pares ativos na região EEA). Guarda também quais têm par direto com USDC:
  essas podem ser compradas e vendidas sem passar por moeda fiduciária (euros ou dólares).
- Histórico: velas diárias da Binance (par XXX/USDT), desde 2020, com volume real. As velas da própria Revolut X
  só começam em 2024 e têm muitas velas sem volume em moedas pouco negociadas, por isso não servem para testar.
  Moedas da Revolut X que não estão na Binance ficam de fora do teste (sem histórico fiável).
- Os ficheiros ficam em data/crypto/<MOEDA>.json; depois do primeiro download só se pedem os últimos dias.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from ..config import BASE_DIR
from .prices import get_state, set_state

log = logging.getLogger("cryptox")
RX = "https://revx.revolut.com/api/1.0/public/configuration/pairs?region=EEA"
BN = ("https://data-api.binance.vision/api/v3", "https://api.binance.com/api/v3")
START_MS = 1577836800000  # 2020-01-01
UNIVERSE = "cryptox_universe"
STABLE = {"USDC", "USDT", "EURC", "DAI", "PYUSD", "FDUSD", "TUSD", "USDE", "RLUSD"}


def folder() -> Path:
    d = BASE_DIR / "data" / "crypto"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get(c: httpx.Client, path: str, params: dict) -> list | dict:
    last = None
    for base in BN:
        try:
            r = c.get(f"{base}{path}", params=params)
            if r.status_code == 451:  # região bloqueada nesse endereço: tenta o outro
                last = RuntimeError("451")
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
    raise last or RuntimeError("binance")


def refresh_universe(s, force: bool = False) -> dict:
    """Moedas negociadas na Revolut X (1x por dia) e quais têm par USDC; cruza com a Binance."""
    st = get_state(s, UNIVERSE) or {}
    if not force and st.get("at", "") > datetime.fromtimestamp(time.time() - 20 * 3600, timezone.utc).isoformat():
        return st
    with httpx.Client(timeout=30, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        pairs = c.get(RX).raise_for_status().json()
        ex = _get(c, "/exchangeInfo", {"permissions": "SPOT"})
    act = [v for v in pairs.values() if v.get("status") == "active"]
    bases = sorted({v["base"] for v in act if v["quote"] in ("USD", "USDC", "EUR")} - STABLE)
    usdc = sorted({v["base"] for v in act if v["quote"] == "USDC"} - STABLE)
    on_bn = {x["baseAsset"] for x in ex.get("symbols", []) if x.get("quoteAsset") == "USDT" and x.get("status") == "TRADING"}
    st = {"at": datetime.now(timezone.utc).isoformat(), "bases": bases, "usdc": usdc,
          "tested": [b for b in bases if b in on_bn], "no_history": [b for b in bases if b not in on_bn]}
    set_state(s, UNIVERSE, st)
    return st


def _file(sym: str) -> Path:
    return folder() / f"{sym}.json"


def sync(s, max_new: int = 400) -> dict:
    """Atualiza as velas diárias de todas as moedas testáveis. Primeira vez: histórico completo; depois: últimos dias."""
    uni = refresh_universe(s)
    done, new, failed = 0, 0, 0
    with httpx.Client(timeout=30, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        for b in uni.get("tested", []):
            f = _file(b)
            rows = json.loads(f.read_text()) if f.exists() else []
            if not rows and new >= max_new:
                continue
            start = rows[-3][0] if len(rows) > 3 else START_MS
            got = []
            try:
                t = start
                for _ in range(6):
                    k = _get(c, "/klines", {"symbol": f"{b}USDT", "interval": "1d", "limit": 1000, "startTime": t})
                    if not k:
                        break
                    got += [[r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for r in k]
                    if len(k) < 1000:
                        break
                    t = k[-1][0] + 86_400_000
            except Exception as e:  # noqa: BLE001
                failed += 1
                log.info("binance %s: %s", b, e)
                continue
            if not rows:
                new += 1
            keep = {r[0]: r for r in rows}
            keep.update({r[0]: r for r in got})
            f.write_text(json.dumps([keep[k] for k in sorted(keep)]))
            done += 1
            time.sleep(0.05)
    return {"synced": done, "new": new, "failed": failed, "coins": len(uni.get("tested", []))}


OLD_MS = 1502928000000  # 2017-08-17: início dos dados diários da Binance (inclui a queda de 2018)


def deepen(max_coins: int = 40) -> dict:
    """Acrescenta o histórico antes de 2020 (desde 2017) às moedas que o têm, para testar também a crise de 2018."""
    mark = folder() / ".deep_done"
    done = set(json.loads(mark.read_text())) if mark.exists() else set()
    n = 0
    with httpx.Client(timeout=30, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        for f in sorted(folder().glob("*.json")):
            b = f.stem
            if b in done or n >= max_coins:
                continue
            try:
                rows = json.loads(f.read_text())
            except Exception:  # noqa: BLE001
                continue
            if not rows or rows[0][0] <= START_MS + 5 * 86_400_000:  # pode haver dados antes de 2020: vai buscá-los
                got, t = [], OLD_MS
                try:
                    for _ in range(3):
                        k = _get(c, "/klines", {"symbol": f"{b}USDT", "interval": "1d", "limit": 1000, "startTime": t,
                                                "endTime": (rows[0][0] if rows else START_MS) - 1})
                        if not k:
                            break
                        got += [[r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for r in k]
                        if len(k) < 1000:
                            break
                        t = k[-1][0] + 86_400_000
                except Exception as e:  # noqa: BLE001
                    log.info("binance %s (antes de 2020): %s", b, e)
                    continue
                if got:
                    keep = {r[0]: r for r in got}
                    keep.update({r[0]: r for r in rows})
                    f.write_text(json.dumps([keep[k] for k in sorted(keep)]))
                time.sleep(0.05)
            done.add(b)
            n += 1
    mark.write_text(json.dumps(sorted(done)))
    return {"deepened": n, "done": len(done)}


def load(min_bars: int = 260) -> dict[str, tuple[str, list[tuple]]]:
    """{moeda: ("crypto", [(data, o, h, l, c, volume_usd)])} para o motor de estratégias."""
    out = {}
    for f in folder().glob("*.json"):
        try:
            rows = json.loads(f.read_text())
        except Exception:  # noqa: BLE001
            continue
        bars = [(datetime.fromtimestamp(r[0] / 1000, timezone.utc).date(), r[1], r[2], r[3], r[4], r[5])
                for r in rows if r[1] > 0 and r[2] > 0 and r[3] > 0 and r[4] > 0]
        if len(bars) >= min_bars:
            out[f.stem] = ("crypto", bars)
    return out


def usdc_set(s) -> set[str]:
    return set((get_state(s, UNIVERSE) or {}).get("usdc") or [])


def today() -> date:
    return datetime.now(timezone.utc).date()


def load_one(sym: str) -> list[tuple] | None:
    f = folder() / f"{sym}.json"
    if not f.exists():
        return None
    rows = json.loads(f.read_text())
    return [(datetime.fromtimestamp(r[0] / 1000, timezone.utc).date(), r[1], r[2], r[3], r[4], r[5])
            for r in rows if r[1] > 0 and r[2] > 0 and r[3] > 0 and r[4] > 0]
