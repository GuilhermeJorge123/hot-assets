"""Resumo da empresa em português (como no relatório da Clareza), com fontes livres e sem inventar nada.

1. Encontra a empresa no Wikidata pelo símbolo de bolsa (não pelo nome: a pesquisa por nome confunde empresas).
2. Se houver artigo na Wikipédia em português, usa o início do artigo (Fonte: Wikipédia, licença CC BY-SA).
3. Se não houver, escreve frases só com factos do Wikidata (setor, sede, fundação, produtos) e dos dados da app.
Guardado 30 dias.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from ..db import session_scope
from .prices import get_state, set_state

log = logging.getLogger(__name__)
UA = {"User-Agent": "HotAssets/1.0 (app pessoal de investimento)"}
API = "https://www.wikidata.org/w/api.php"
_PAUSE = {"until": 0.0}  # depois de um "demasiados pedidos", espera 10 minutos


class Busy(Exception):
    pass


def _ok(r) -> bool:
    if r.status_code == 429 or r.status_code >= 500:
        raise Busy(str(r.status_code))
    return r.status_code == 200


def _claim_ids(ent: dict, prop: str) -> list[str]:
    out = []
    for c in (ent.get("claims") or {}).get(prop, []):
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.append(v["id"])
    return out


def _has_ticker(ent: dict, ticker: str) -> bool:
    """A empresa certa é a que tem este símbolo numa bolsa (P414 com o qualificador P249)."""
    for c in (ent.get("claims") or {}).get("P414", []):
        for q in (c.get("qualifiers") or {}).get("P249", []):
            if str(((q.get("datavalue") or {}).get("value")) or "").upper() == ticker.upper():
                return True
    return False


def _sentences(text: str, n: int = 3, max_chars: int = 620) -> str:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])", (text or "").strip())
    out = ""
    for p in parts[:n]:
        if out and len(out) + len(p) > max_chars:
            break
        out = (out + " " + p).strip()
    return out


def compose(name: str, facts: dict, fund: dict | None) -> str | None:
    """Resumo só com factos (sem Wikipédia em português)."""
    from .profiles import sector_pt

    f = fund or {}
    s1 = name
    sec = sector_pt(f.get("sector"))
    what = facts.get("desc") or (f"empresa de {sec.lower()}" if sec else None) or (", ".join(facts.get("industries", [])[:2]) and f"empresa de {', '.join(facts['industries'][:2])}")
    s1 += f" é {'uma ' if what and not what.startswith(('a ', 'o ', 'uma ', 'um ')) else ''}{what}" if what else " é uma empresa cotada em bolsa"
    if facts.get("hq"):
        s1 += f", com sede em {facts['hq']}"
    if facts.get("year"):
        s1 += f", fundada em {facts['year']}"
    out = [s1 + "."]
    if facts.get("products"):
        out.append("Principais produtos: " + ", ".join(facts["products"][:4]) + ".")
    extra = []
    if f.get("employees"):
        extra.append(f"tem cerca de {int(f['employees']):,} trabalhadores".replace(",", " "))
    if f.get("ceo"):
        extra.append(f"é liderada por {f['ceo']}")
    if extra:
        t = " e ".join(extra)
        out.append(t[:1].upper() + t[1:] + ".")
    return " ".join(out) if (what or facts.get("hq") or facts.get("products")) else None


async def fetch(symbol: str, name: str, fund: dict | None) -> dict | None:
    ticker = symbol.replace("-", ".")
    clean = re.sub(r"\s*\(.*?\)", "", name or symbol).strip()
    async with httpx.AsyncClient(timeout=20, headers=UA, follow_redirects=True) as c:
        r = await c.get(API, params={"action": "wbsearchentities", "search": clean, "language": "en", "type": "item", "limit": 7, "format": "json"})
        ids = [x["id"] for x in (r.json().get("search") or [])] if _ok(r) else []
        if not ids:
            return None
        r = await c.get(API, params={"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|sitelinks|descriptions",
                                     "languages": "pt", "sitefilter": "ptwiki", "format": "json"})
        ents = (r.json().get("entities") or {}) if _ok(r) else {}
        ent = next((ents[i] for i in ids if i in ents and _has_ticker(ents[i], ticker)), None)
        if not ent:  # nenhuma com este símbolo: melhor não mostrar do que mostrar a empresa errada
            return None
        hq, inds, prods = _claim_ids(ent, "P159")[:1], _claim_ids(ent, "P452")[:2], _claim_ids(ent, "P1056")[:4]
        labels = {}
        need = hq + inds + prods
        if need:
            r = await c.get(API, params={"action": "wbgetentities", "ids": "|".join(need), "props": "labels", "languages": "pt", "format": "json"})
            for k, v in ((r.json().get("entities") or {}) if _ok(r) else {}).items():
                lab = ((v.get("labels") or {}).get("pt") or {}).get("value")
                if lab:
                    labels[k] = lab
        inc = next((((c_.get("mainsnak") or {}).get("datavalue") or {}).get("value", {}).get("time") for c_ in (ent.get("claims") or {}).get("P571", [])), None)
        facts = {
            "desc": ((ent.get("descriptions") or {}).get("pt") or {}).get("value"),
            "hq": labels.get(hq[0]) if hq else None, "year": inc[1:5] if inc else None,
            "industries": [labels[i] for i in inds if i in labels], "products": [labels[i] for i in prods if i in labels],
        }
        pt = ((ent.get("sitelinks") or {}).get("ptwiki") or {}).get("title")
        if pt:
            w = await c.get("https://pt.wikipedia.org/api/rest_v1/page/summary/" + pt.replace(" ", "_"), headers={"Accept": "application/json"})
            if w.status_code == 200 and w.json().get("type") == "standard" and w.json().get("extract"):
                d = w.json()
                return {"text": _sentences(d["extract"]), "source": "Wikipédia", "url": (d.get("content_urls") or {}).get("desktop", {}).get("page"), "facts": facts}
        text = compose(name, facts, fund)
        return {"text": text, "source": "Wikidata e dados da app", "url": f"https://www.wikidata.org/wiki/{ent['id']}", "facts": facts} if text else None


async def get(symbol: str, name: str, fund: dict | None) -> dict | None:
    import time

    key = f"about:{symbol}"
    with session_scope() as s:
        st = get_state(s, key)
    fresh_days = 30 if st.get("data") else 7  # "não encontrado" volta a tentar ao fim de 7 dias
    if st.get("at", "") > (datetime.now(timezone.utc) - timedelta(days=fresh_days)).isoformat():
        return st.get("data")
    if time.time() < _PAUSE["until"]:
        return st.get("data")
    try:
        data = await fetch(symbol, name, fund)
    except Busy:
        _PAUSE["until"] = time.time() + 600
        return st.get("data")
    except Exception as e:  # noqa: BLE001 — sem resumo não é grave: a ficha continua
        log.info("resumo da empresa %s: %s", symbol, e)
        return st.get("data")
    with session_scope() as s:
        set_state(s, key, {"at": datetime.now(timezone.utc).isoformat(), "data": data})
    return data
