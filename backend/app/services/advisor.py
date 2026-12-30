"""O que fazer com cada posição da carteira: COMPRAR MAIS, VENDER ou MANTER.

Regras transparentes e por esta ordem (a primeira que se aplicar decide):
1. Proteção: o preço caiu abaixo do nível de proteção → VENDER (limitar a perda).
2. Notícias negativas confirmadas (sinal SELL recente) → VENDER.
3. Notícias positivas confirmadas (sinal BUY recente) → COMPRAR MAIS, exceto se a posição já pesar demasiado
   na carteira ou se o preço já estiver muito acima do sinal → MANTER.
4. Lucro grande sem notícias a favor → MANTER, com aviso para proteger parte do lucro.
5. Caso contrário → MANTER.

O nível de proteção é o mais alto entre: o preço que invalida o último sinal BUY, e o custo médio menos
10% (ações) ou 15% (cripto). Não é uma ordem: a app não executa operações.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from ..models import Signal, utcnow

STOP_PCT = {"crypto": 15.0}
DEFAULT_STOP_PCT = 10.0
MAX_WEIGHT = 25.0  # % da carteira a partir do qual não se sugere reforçar
FRESH = timedelta(hours=48)
def _n(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


_NUM = re.compile(r"([\d.]+,\d+|\d+)")


def _invalidation_price(sig: Signal | None) -> float | None:
    """Preço em 'Fecho abaixo de 337,46 USD' (só para sinais BUY)."""
    if not sig or sig.signal != "BUY":
        return None
    for line in sig.invalidation or []:
        if "abaixo" in line:
            m = _NUM.search(line.replace(" ", ""))
            if m:
                try:
                    return float(m.group(1).replace(".", "").replace(",", "."))
                except ValueError:
                    return None
    return None


def stop_price(avg_cost: float | None, asset_type: str, sig: Signal | None, same_currency: bool = True) -> float | None:
    if not avg_cost:
        return None
    base = avg_cost * (1 - STOP_PCT.get(asset_type, DEFAULT_STOP_PCT) / 100)
    inv = _invalidation_price(sig) if same_currency else None  # o preço do sinal (US$) não serve para uma compra em €
    return round(max(base, inv) if inv and inv < avg_cost * 1.5 else base, 6)


def advise(pos: dict, sig: Signal | None, now: datetime | None = None, sig_price: float | None = None,
           exit_plan: dict | None = None) -> dict:
    """pos: posição de portfolio.summary (aberta). Devolve {action, label, reason, stop_price, signal}."""
    now = now or utcnow()
    price, avg = pos.get("price"), pos.get("avg_cost")
    fresh = sig is not None and now - sig.created_at <= FRESH
    s = sig.signal if fresh else None
    same_ccy = not sig or not pos.get("currency") or (sig.currency or pos.get("currency")) == pos.get("currency")
    stop = stop_price(avg, pos["asset_type"], sig if fresh else None, same_ccy)
    if exit_plan:  # níveis dinâmicos (gráfico + análise do momento)
        stop = exit_plan["stop"]
    gain = pos.get("unrealized_pct")
    weight = pos.get("weight_pct") or 0.0
    why = (sig.main_reason or "") if sig else ""
    if ": " in why[:60]:  # "Bitcoin: vendas por grandes investidores…" → "vendas por grandes investidores…"
        why = why.split(": ", 1)[1]

    def out(action: str, reason: str) -> dict:
        label = {"BUY_MORE": "Comprar mais", "SELL": "Vender", "HOLD": "Manter"}[action]
        return {"action": action, "label": label, "reason": reason, "stop_price": stop,
                "target_price": (exit_plan or {}).get("target"),
                "signal": s, "signal_at": sig.created_at if sig else None}

    if price is not None and stop is not None and price <= stop:
        return out("SELL", f"O preço ({_n(price)}) caiu abaixo do nível de proteção ({_n(stop)}). Vender limita a perda.")
    if exit_plan and exit_plan.get("target_hit"):
        return out("SELL", f"O preço ({_n(price)}) chegou ao alvo ({_n(exit_plan['target'])}) e a análise já não está forte. "
                           "Vender agora garante o lucro.")
    if s == "SELL":
        return out("SELL", f"A maioria das análises aponta para descida: {(sig.metrics or {}).get('agents', [{}])[-1].get('summary') if (sig.metrics or {}).get('agents') else why}")
    if s == "BUY":
        if weight >= MAX_WEIGHT:
            return out("HOLD", f"As notícias são positivas, mas esta posição já pesa {weight:.0f}% da carteira. Não reforçar mais.")
        now_px = price if same_ccy else sig_price  # compara na moeda do sinal
        if sig.ref_price and now_px and now_px > sig.ref_price * 1.08:
            return out("HOLD", "As notícias são positivas, mas o preço já subiu mais de 8% desde o sinal. Esperar por melhor entrada.")
        return out("BUY_MORE", "A maioria das análises aponta para subida: "
                   + ((sig.metrics or {}).get("agents", [{}])[-1].get("summary") if (sig.metrics or {}).get("agents") else why))
    if gain is not None and gain >= 20:
        return out("HOLD", f"Ganho de {gain:.0f}% sem um sinal forte de compra. Pondera vender parte para garantir lucro.")
    if not fresh:
        return out("HOLD", "Sem análise recente. A ficha é atualizada no próximo ciclo de notícias.")
    comp = (sig.components or {}).get("composite")
    names = {"news": "notícias", "value": "valor da empresa", "potential": "potencial", "forecasts": "previsões", "chart": "gráfico"}
    if comp is not None:
        pro = [names.get(k, k) for k in (sig.components or {}).get("pillars_for") or []]
        if comp >= 10:
            return out("HOLD", "Manter: a análise completa continua positiva"
                       + (f" ({', '.join(pro)} a favor)" if pro else "") + ", mas sem maioria para reforçar já.")
        if comp <= -10:
            return out("HOLD", "Manter com atenção: a análise inclina-se para vender (sinal fraco)"
                       + (f", com {', '.join(pro)} contra" if pro else "")
                       + (f". Vende se o preço cair abaixo de {_n(stop)}." if stop else "."))
        return out("HOLD", "Manter: as análises estão equilibradas, sem razão para comprar mais nem vender.")
    if s == "WATCH":
        return out("HOLD", f"Há notícias relevantes, mas ainda sem confirmação: {why}")
    return out("HOLD", "Sem notícias que justifiquem mudar a posição.")
