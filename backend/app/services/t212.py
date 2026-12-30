"""Trading 212 (opcional): a lista exata de ações da corretora e quais se compram em euros (sem câmbio).

- Usa a API pública da Trading 212 só para LER a lista de instrumentos (nunca dá ordens).
- A chave fica só no computador (.env) e nunca vai para o navegador.
- Uma ação americana "compra-se em euros" se a Trading 212 tiver um instrumento em EUR com o mesmo ISIN.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from pathlib import Path

import httpx

from ..config import BASE_DIR, get_settings

log = logging.getLogger(__name__)

URL = "https://live.trading212.com/api/v0/equity/metadata/instruments"
MAX_AGE = 24 * 3600
_IDX: dict = {"at": 0.0, "idx": None}


def _file() -> Path:
    d = BASE_DIR / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d / "t212_instruments.json"


def configured() -> bool:
    return bool(get_settings().t212_api_key)


def _headers() -> dict:
    st = get_settings()
    if st.t212_api_secret:
        tok = base64.b64encode(f"{st.t212_api_key}:{st.t212_api_secret}".encode()).decode()
        return {"Authorization": f"Basic {tok}"}
    return {"Authorization": st.t212_api_key}  # chave antiga (só uma chave)


def refresh(force: bool = False) -> int:
    """Descarrega a lista (no máximo 1 vez por dia; a Trading 212 só deixa 1 pedido a cada 50 s)."""
    if not configured():
        return 0
    f = _file()
    if not force and f.exists() and time.time() - f.stat().st_mtime < MAX_AGE:
        return len(json.loads(f.read_text()).get("items", []))
    with httpx.Client(timeout=60, headers={**_headers(), "User-Agent": "HotAssetsAI/1.0"}) as c:
        r = c.get(URL)
    if r.status_code in (401, 403):
        raise RuntimeError("A Trading 212 recusou a chave. Confirma a chave e o segredo, e que a permissão 'Metadata' está ligada.")
    r.raise_for_status()
    items = r.json()
    if not isinstance(items, list) or not items:
        return 0
    keep = [{k: x.get(k) for k in ("ticker", "type", "isin", "currencyCode", "name", "shortName")} for x in items]
    f.write_text(json.dumps({"at": time.time(), "items": keep}))
    _IDX["at"] = 0.0
    return len(keep)


def index() -> dict | None:
    """{símbolo americano: {"name", "us": ticker em USD ou None, "eur": ticker em EUR ou None}}. None se não houver lista."""
    f = _file()
    if not f.exists():
        return None
    mt = f.stat().st_mtime
    if _IDX["idx"] is not None and _IDX["at"] == mt:
        return _IDX["idx"]
    try:
        items = json.loads(f.read_text()).get("items", [])
    except Exception:  # noqa: BLE001
        return None
    by_isin: dict[str, list[dict]] = {}
    for x in items:
        if x.get("type") in ("STOCK", "ETF") and x.get("isin"):
            by_isin.setdefault(x["isin"], []).append(x)
    out: dict = {}
    for x in items:
        t = x.get("ticker") or ""
        if not t.endswith("_US_EQ") or x.get("currencyCode") != "USD":
            continue
        sym = (x.get("shortName") or t[: -len("_US_EQ")]).upper().replace("_", ".")
        eur = next((y for y in by_isin.get(x.get("isin") or "", []) if y.get("currencyCode") == "EUR"), None)
        out[sym] = {"name": x.get("name"), "us": t, "isin": x.get("isin"),
                    "eur": eur.get("ticker") if eur else None, "eur_name": (eur.get("shortName") if eur else None)}
    _IDX.update(at=mt, idx=out)
    return out


def status() -> dict:
    f = _file()
    idx = index()
    return {"configured": configured(), "loaded": idx is not None,
            "stocks": len(idx or {}), "eur": sum(1 for v in (idx or {}).values() if v["eur"]),
            "at": f.stat().st_mtime if f.exists() else None}
