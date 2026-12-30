"""Uma só decisão por ativo, igual em toda a app (Hot Assets, ficha, resumo, Explorar, assistente).

A regra: só se diz "Comprar" a um ativo que está agora nos Hot Assets do prazo escolhido, e com o mesmo plano
(entrada, alvo, stop, prazo) e a mesma nota. Tudo o resto é "Esperar" ou "Não comprar agora".
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import edge
from .prices import get_state

HZ_PT = {"short": "curto", "medium": "médio", "long": "longo"}


def hot_index(s: Session, horizon: str) -> dict:
    """{símbolo: {"rank", "item"}} dos Hot Assets do prazo (o n.º conta dentro de ações e dentro de cripto)."""
    st = get_state(s, edge.key_for(edge.NOW, horizon)) or {}
    out: dict = {}
    seen = {"stock": 0, "crypto": 0, "etf": 0}
    for o in st.get("items") or []:
        if o["type"] == "crypto" and not o.get("usdc"):
            continue
        seen[o["type"]] = seen.get(o["type"], 0) + 1
        out[o["symbol"]] = {"rank": seen[o["type"]], "item": o}
        if (o.get("eu") or {}).get("symbol"):
            out[o["eu"]["symbol"]] = out[o["symbol"]]
    for h in st.get("held_back") or []:
        out.setdefault(h["symbol"], {"held_back": h})
    return out


def quick_score(s: Session | None, symbol: str) -> int | None:
    """Nota de quem NÃO é Hot Asset: a da avaliação rápida de todos os ativos (fica abaixo de 35 se não passa no teste)."""
    if s is None:
        return None
    return ((get_state(s, "quick_all") or {}).get("scores") or {}).get(symbol)


def decide(s: Session, symbol: str, horizon: str, idx: dict | None = None) -> dict:
    d = _decide(s, symbol, horizon, idx)
    if d.get("score") is None:
        d["score"] = quick_score(s, symbol)
    return d


def _decide(s: Session, symbol: str, horizon: str, idx: dict | None = None) -> dict:
    idx = hot_index(s, horizon) if idx is None else idx
    x = idx.get(symbol)
    if x and x.get("item"):
        o = x["item"]
        kind = {"crypto": "cripto", "etf": "ETFs"}.get(o["type"], "ações")
        hit = (o.get("proof") or {}).get("hit")
        return {"state": "hot", "word": "Comprar", "tone": "buy", "rank": x["rank"], "score": o.get("score"), "hit": hit,
                "levels": o.get("levels"), "horizon": horizon, "setup": o.get("setup"),
                "text": f"É o Hot Asset n.º {x['rank']} em {kind} no prazo {HZ_PT[horizon]} (nota {o.get('score')}). "
                        f"Segue o plano: vende tudo no alvo ou no stop, ou no fim do prazo."}
    if x and x.get("held_back"):
        return {"state": "held_back", "word": "Esperar", "tone": "watch", "horizon": horizon,
                "text": "Até daria sinal de compra, mas apresenta resultados trimestrais antes do fim do prazo. "
                        "Nesse dia o preço pode saltar muito, e isso não está no teste: melhor esperar."}
    others = []
    for h in edge.HORIZONS:
        if h == horizon:
            continue
        y = hot_index(s, h).get(symbol)
        if y and y.get("item"):
            others.append((h, y))
    if others:
        h, y = others[0]
        return {"state": "other_horizon", "word": "Esperar", "tone": "watch", "horizon": horizon, "other": h, "score": y["item"].get("score"),
                "text": f"No prazo {HZ_PT[horizon]} não é Hot Asset. No prazo {HZ_PT[h]} é o n.º {y['rank']} (nota {y['item'].get('score')}): "
                        f"se esse prazo te servir, muda o prazo nos Hot Assets para ver o plano."}
    return {"state": "none", "word": "Não comprar agora", "tone": "watch", "horizon": horizon,
            "text": "Não está nos Hot Assets: agora nenhuma estratégia testada dá sinal de compra neste ativo. "
                    "A app volta a verificar de 30 em 30 minutos."}
