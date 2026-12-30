"""Histórico longo (até 20 anos) das ações, para testar as estratégias também em crises (2008, 2011, 2015, 2018, 2020, 2022).

- Vem do Yahoo (grátis, barras diárias por datas). Guardado comprimido em data/deep/<SÍMBOLO>.json.gz,
  fora da base de dados, para não a tornar pesada.
- Cada símbolo só é descarregado uma vez (depois só é renovado de 90 em 90 dias); os dias recentes vêm da base de dados.
- Vai sendo preenchido aos poucos (por omissão 60 ações por execução) para respeitar os limites do Yahoo.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import time
from datetime import date, datetime
from pathlib import Path

from ..config import BASE_DIR

log = logging.getLogger(__name__)

YEARS = 20
REFRESH_DAYS = 90


def folder() -> Path:
    d = BASE_DIR / "data" / "deep"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(sym: str) -> Path:
    return folder() / f"{sym.replace('/', '_')}.json.gz"


def load_one(sym: str) -> list[tuple] | None:
    f = _file(sym)
    if not f.exists():
        return None
    try:
        rows = json.loads(gzip.decompress(f.read_bytes()))
    except Exception:  # noqa: BLE001
        return None
    return [(date.fromisoformat(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in rows.get("bars", [])]


def merge(deep: list[tuple] | None, recent: list[tuple]) -> list[tuple]:
    """Junta o histórico longo (antes) com as barras da base de dados (que mandam nos dias em comum)."""
    if not deep:
        return recent
    if not recent:
        return deep
    first = recent[0][0]
    old = [b for b in deep if b[0] < first]
    if old and recent:  # se houver um desdobramento de ações não ajustado entre as duas fontes, não junta
        a, b = old[-1][4], recent[0][4]
        if a > 0 and not (0.6 < b / a < 1.6):
            return recent
    return old + recent


def status() -> dict:
    files = list(folder().glob("*.json.gz"))
    return {"symbols": len(files)}


def _needs(sym: str) -> bool:
    f = _file(sym)
    return not f.exists() or time.time() - f.stat().st_mtime > REFRESH_DAYS * 86400


async def fill(symbols: list[str], max_new: int = 60) -> dict:
    """Descarrega o histórico longo dos símbolos que ainda não o têm (no máximo `max_new` por chamada)."""
    from . import registry

    y = registry.yahoo()
    todo = [s for s in symbols if _needs(s)][:max_new]
    ok = fail = 0
    for sym in todo:
        try:
            bars = await y.bars(sym, "1day", int(YEARS * 365.25) + 10)
        except Exception as e:  # noqa: BLE001
            fail += 1
            log.info("histórico longo %s: %s", sym, e)
            await asyncio.sleep(2)
            continue
        rows = [[b["ts"].date().isoformat(), round(b["open"], 6), round(b["high"], 6), round(b["low"], 6), round(b["close"], 6), b["volume"]]
                for b in bars if b["open"] > 0 and b["high"] > 0 and b["low"] > 0 and b["close"] > 0]
        if rows:
            _file(sym).write_bytes(gzip.compress(json.dumps({"at": datetime.utcnow().isoformat(), "bars": rows}).encode()))
            ok += 1
        await asyncio.sleep(0.3)
    left = sum(1 for s in symbols if _needs(s))
    return {"downloaded": ok, "failed": fail, "left": left}
