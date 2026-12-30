"""Modo "Claude agendado" (LLM_PROVIDER=agent).

Em vez de chamar uma API de IA, a app escreve os pedidos de análise num ficheiro
(data/agent/requests.json). Uma tarefa agendada do Claude lê esse ficheiro, analisa cada ativo
seguindo as mesmas regras e escreve as respostas em data/agent/inbox/*.json. A app importa-as,
valida-as exatamente como faria com uma API (IDs de evidência inventados são removidos) e gera os sinais
com o mesmo scoring determinístico.
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path

from ..config import BASE_DIR, get_settings
from ..db import session_scope
from ..models import Analysis, Asset, utcnow
from ..providers.base import ProviderError
from .analysis import SYSTEM_PROMPT, build_user_prompt, validate_output
from .prices import get_asset, get_state, set_state

log = logging.getLogger("agent")
MODEL_ID = "claude-agendado"
STATE_KEY = "agent_requests"
MAX_AGE = timedelta(hours=24)

RESPONSE_FORMAT = {
    "file": "data/agent/inbox/responses-<AAAAMMDDTHHMMSSZ>.json",
    "content": {"analyses": [{"input_hash": "<copiar do pedido>", "symbol": "<ticker>", "analysis": "<objeto JSON descrito em instructions>"}]},
}


def enabled() -> bool:
    return get_settings().llm_provider.lower() == "agent"


def agent_dir() -> Path:
    d = BASE_DIR / "data" / "agent"
    (d / "inbox").mkdir(parents=True, exist_ok=True)
    (d / "processed").mkdir(parents=True, exist_ok=True)
    return d


def queue_request(info: dict, feats: dict, quote: dict | None, articles: list[dict], input_hash: str) -> None:
    with session_scope() as s:
        st = get_state(s, STATE_KEY)
        reqs = st.get("pending", {})
        if input_hash in reqs:
            return
        reqs[input_hash] = {
            "input_hash": input_hash, "symbol": info["symbol"], "asset_type": info["asset_type"],
            "created_at": utcnow().isoformat() + "Z", "allowed_evidence_ids": [a["id"] for a in articles],
            "data": build_user_prompt(info, feats, quote, articles),
        }
        # um pedido por ativo: o mais recente substitui os anteriores
        for h in [h for h, r in reqs.items() if r["symbol"] == info["symbol"] and h != input_hash]:
            reqs.pop(h)
        set_state(s, STATE_KEY, {"pending": reqs})


def export_requests() -> int:
    """Escreve requests.json com todos os pedidos pendentes (atómico)."""
    cutoff = utcnow() - MAX_AGE
    with session_scope() as s:
        reqs = get_state(s, STATE_KEY).get("pending", {})
        reqs = {h: r for h, r in reqs.items() if r["created_at"].rstrip("Z") >= cutoff.isoformat()}
        set_state(s, STATE_KEY, {"pending": reqs})
    payload = {
        "generated_at": utcnow().isoformat() + "Z",
        "instructions": SYSTEM_PROMPT,
        "response_format": RESPONSE_FORMAT,
        "requests": sorted(reqs.values(), key=lambda r: r["created_at"]),
    }
    d = agent_dir()
    tmp = d / "requests.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    tmp.replace(d / "requests.json")
    return len(reqs)


async def import_responses() -> dict:
    """Importa respostas da tarefa agendada e gera os sinais correspondentes."""
    from .pipeline import analyse_asset  # import local evita ciclo

    if not enabled():
        return {"skipped": "modo agente desativado"}
    d = agent_dir()
    done = rejected = signals = 0
    for f in sorted((d / "inbox").glob("*.json")):
        try:
            items = json.loads(f.read_text()).get("analyses", [])
        except (ValueError, OSError) as e:
            log.warning("resposta ilegível %s: %s", f.name, e)
            items = []
        with session_scope() as s:
            pending = get_state(s, STATE_KEY).get("pending", {})
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            req = pending.get(str(it.get("input_hash", "")))
            if not req or req["symbol"] != str(it.get("symbol", "")).upper():
                rejected += 1
                continue
            try:
                out, ratio = validate_output(it.get("analysis") or {}, set(req["allowed_evidence_ids"]))
            except ProviderError as e:
                log.warning("análise inválida %s: %s", req["symbol"], e)
                rejected += 1
                continue
            with session_scope() as s:
                a = get_asset(s, req["symbol"])
                if a is None:
                    continue
                row = Analysis(asset_id=a.id, input_hash=req["input_hash"], model=MODEL_ID, output=out | {"_valid_ratio": ratio})
                s.add(row)
                s.flush()
                aid = row.id
                st = get_state(s, STATE_KEY)
                st.get("pending", {}).pop(req["input_hash"], None)
                set_state(s, STATE_KEY, st)
            sig = await analyse_asset(req["symbol"], req["asset_type"], agent_result=(out, ratio, aid, set(req["allowed_evidence_ids"])))
            done += 1
            signals += 1 if sig else 0
        try:
            f.replace(d / "processed" / f.name)
        except OSError:
            log.warning("não foi possível mover %s", f.name)
    export_requests()
    with session_scope() as s:
        if done:
            set_state(s, "last_analysis", {"at": utcnow().isoformat(), "analysed": done, "new_signals": signals,
                                           "source": MODEL_ID})
    return {"imported": done, "rejected": rejected, "new_signals": signals}
