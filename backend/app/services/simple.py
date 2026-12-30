"""A ficha em linguagem simples: veredicto numa frase, semáforo das análises e o que falta para ser compra."""
from __future__ import annotations

from ..models import Signal
from .pipeline import market_verdict

ROWS = [("news", "Notícias"), ("value", "A empresa"), ("potential", "Potencial"), ("forecasts", "Previsões"),
        ("chart", "Gráfico"), ("market", "Mercado em geral"), ("insiders", "Gestores"), ("derivatives", "Futuros"), ("experts", "Os melhores"), ("risk", "Risco")]

# o que teria de mudar, para cada análise que hoje está contra
MISSING = {
    "chart": "o gráfico parar de cair e voltar a subir",
    "market": "o mercado em geral acalmar (hoje está a puxar quase tudo para baixo)",
    "news": "as notícias deixarem de ser negativas",
    "value": "a empresa mostrar melhores números (crescimento, lucros ou dívida)",
    "potential": "os analistas verem mais espaço para subir",
    "forecasts": "as previsões dos analistas deixarem de ser revistas em baixa",
    "risk": "o risco baixar (preço menos instável)",
    "insiders": "os gestores deixarem de vender ações",
    "derivatives": "acalmar o excesso de apostas na subida nos futuros",
    "experts": "os analistas mais certeiros ou os grandes investidores voltarem a estar a favor",
}


def checklist(sig: Signal) -> list[dict]:
    agents = {a.get("id"): a for a in (sig.metrics or {}).get("agents") or []}
    out = []
    for key, title in ROWS:
        a = agents.get(key)
        if not a or a.get("available") is False:
            continue
        if key == "value" and sig.asset_type == "crypto":
            title = "A rede"
        tone = a.get("tone") or "neutral"
        if key == "risk":  # no risco, "alto" é mau mesmo com tom neutro
            tone = "pos" if (a.get("label") or "").lower() == "baixo" else "neg" if (a.get("label") or "").lower() in ("alto", "muito alto") else "neutral"
        out.append({"key": key, "title": title, "tone": tone if tone in ("pos", "neg") else "neutral",
                    "label": a.get("label") or "", "text": a.get("summary") or ""})
    return out


def missing(sig: Signal, rows: list[dict]) -> list[str]:
    return [MISSING[r["key"]] for r in rows if r["tone"] == "neg" and r["key"] in MISSING]


def verdict(sig: Signal) -> dict:
    """Para quem não tem o ativo."""
    v = market_verdict(sig)
    if v["signal"] == "BUY" and v["strength"] == "forte":
        return {"action": "BUY", "title": "Boa altura para comprar", "tone": "pos"}
    if v["signal"] == "BUY":
        return {"action": "WAIT", "title": "Ainda não: o sinal de compra é fraco", "tone": "neutral"}
    return {"action": "AVOID", "title": "Não comprar agora", "tone": "neg"}


def build(sig: Signal) -> dict:
    rows = checklist(sig)
    v = verdict(sig)
    pros = sum(1 for r in rows if r["tone"] == "pos")
    cons = sum(1 for r in rows if r["tone"] == "neg")
    miss = missing(sig, rows) if v["action"] != "BUY" else []
    guard = (sig.components or {}).get("guard")
    if guard == "earnings":
        miss.insert(0, "passarem os resultados trimestrais, que saem daqui a poucos dias")
    return {**v, "rows": rows, "pros": pros, "cons": cons, "guard": guard,
            "missing": miss,
            "one_line": f"{pros} análise{'s' if pros != 1 else ''} a favor, {cons} contra."}
