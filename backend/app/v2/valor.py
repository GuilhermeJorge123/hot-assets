"""Quanto se paga por cada empresa: preço face ao lucro (P/E), dívida, previsões dos analistas e o que o setor costuma pagar.

Vem do Yahoo Finance e, com chave, do Finnhub. Informa e explica, mas não mexe na nota: nos testes ao passado, as contas das empresas não
melhoraram as escolhas para lucros pequenos em poucos dias.
"""
from __future__ import annotations

import asyncio
import logging
import time
from statistics import median

from . import cerebro as B
from . import dados as D
from . import tec as T

log = logging.getLogger(__name__)
FICHEIRO = "valor.json"
_mem: dict = {}
CAMPOS = {"trailing_pe": "pe", "forward_pe": "pe_futuro", "debt_to_equity": "divida", "total_debt": "divida_total", "total_cash": "caixa", "free_cashflow": "sobra", "market_cap": "tamanho", "revenue_growth": "cresce", "profit_margin": "margem", "target_mean": "alvo",
          "target_low": "alvo_min", "target_high": "alvo_max", "n_analysts": "analistas", "eps_growth_next_year": "lucro_ano", "upgrades_90d": "subiram", "downgrades_90d": "desceram", "dividend_yield": "dividendo", "rec_counts": "votos", "surprises": "surpresas"}


def ler() -> dict:
    if not _mem:
        _mem.update(D.ler(FICHEIRO) or {})
    return _mem


def de(sym: str) -> dict | None:
    return ler().get(sym)


async def buscar(sym: str, idade: float = 5 * 86400) -> dict | None:
    """Dados da empresa, com até 5 dias. Se a fonte falhar, serve a última versão."""
    if D.tipo(sym) != "stock":
        return None
    v = de(sym)
    if v and time.time() - v["t"] < idade:
        return v
    from ..services import fundamentals

    try:
        f = await asyncio.wait_for(fundamentals.get(sym, "stock"), 12)
    except Exception as e:  # noqa: BLE001
        log.info("valor %s: %s", sym, type(e).__name__)
        f = None
    if not f:
        return v
    x = {b: f[a] for a, b in CAMPOS.items() if f.get(a) is not None}
    if f.get("quote_currency") not in (None, "USD"):
        x = {k: y for k, y in x.items() if k not in ("alvo", "alvo_min", "alvo_max")}
    ler()[sym] = {**x, "t": time.time(), "fontes": f.get("sources") or []}
    return ler()[sym]


async def passo(primeiro: list[str], quantos: int = 3) -> int:
    """Aos poucos, para nunca pedir demais: uns quantos por ciclo, a começar pelos que interessam mais."""
    fila = [s for s in dict.fromkeys([*primeiro, *D.UNIVERSO]) if D.tipo(s) == "stock" and (not (v := de(s)) or time.time() - v["t"] > 5 * 86400)]
    n = 0
    for s in fila[:quantos]:
        if D.travado():
            break
        n += bool(await buscar(s))
        await asyncio.sleep(0.4)
    if n:
        await asyncio.to_thread(D.gravar, FICHEIRO, ler())
    return n


def setor_pe(sym: str) -> tuple[float, int] | None:
    """O P/E do meio do setor e quantas empresas entraram na conta."""
    s = (D.UNIVERSO.get(sym) or {}).get("s")
    v = [x["pe"] for k, x in ler().items() if k != sym and (D.UNIVERSO.get(k) or {}).get("s") == s and 0 < (x.get("pe") or 0) < 300]
    return (median(v), len(v)) if s and len(v) >= 4 else None


def ler_empresa(sym: str) -> dict | None:
    """Em português simples: três leituras (preço, dívida, previsões), cada uma com um sinal a favor, contra ou neutro."""
    v = de(sym)
    if not v:
        return None
    out, p = [], D.preco(sym)
    pe, sp = v.get("pe"), setor_pe(sym)
    if pe and pe > 0:
        t = f"Pagas {T.num(pe, 0)} vezes o lucro de um ano (P/E)."
        bom = None
        if sp:
            r = pe / sp[0] - 1
            t += f" No setor de {B.setor_pt((D.UNIVERSO.get(sym) or {}).get('s'))}, o normal é {T.num(sp[0], 0)}: está {'mais cara' if r > 0.15 else 'mais barata' if r < -0.15 else 'ao nível das outras'}."
            bom = False if r > 0.5 else True if r < -0.15 else None
        if v.get("pe_futuro") and v["pe_futuro"] > 0:
            t += f" Com o lucro previsto para o próximo ano, seriam {T.num(v['pe_futuro'], 0)}."
        out.append({"id": "preco", "t": "Está cara?", "v": f"P/E {T.num(pe, 0)}", "x": t, "bom": bom})
    elif pe is None and (v.get("margem") or 0) < 0:
        out.append({"id": "preco", "t": "Está cara?", "v": "sem lucro", "x": "A empresa não dá lucro, por isso não há P/E. O preço assenta no que se espera do futuro.", "bom": False})
    d, cx, dt = v.get("divida"), v.get("caixa"), v.get("divida_total")
    if dt is not None and cx is not None:
        liq = dt - cx
        if liq <= 0:
            out.append({"id": "divida", "t": "Tem dívida?", "v": "mais dinheiro do que dívida", "x": f"Deve {_g(dt)} e tem {_g(cx)} em caixa: pagava tudo e ainda sobrava.", "bom": True})
        else:
            anos = liq / v["sobra"] if (v.get("sobra") or 0) > 0 else None
            out.append({"id": "divida", "t": "Tem dívida?", "v": _g(liq), "x": f"Deve {_g(dt)} e tem {_g(cx)} em caixa. " + (f"Com o dinheiro que lhe sobra por ano, demorava {T.num(anos, 1)} anos a pagar o resto." if anos else "Neste momento não lhe sobra dinheiro ao fim do ano para a pagar."), "bom": None if anos and anos < 5 else False})
    elif d is not None:
        out.append({"id": "divida", "t": "Tem dívida?", "v": f"{T.num(d * 100, 0)}% do que vale por dentro", "x": f"Por cada 100 dólares que são dos donos, deve {T.num(d * 100, 0)}.", "bom": False if d > 2 else True if d < 0.5 else None})
    if v.get("alvo") and p and (v.get("analistas") or 0) >= 3:
        r = v["alvo"] / p - 1
        t = f"{v['analistas']} analistas apontam, em média, para {T.num(v['alvo'])} dólares daqui a um ano, {T.pc(r)} face a hoje" + (f" (entre {T.num(v['alvo_min'])} e {T.num(v['alvo_max'])})" if v.get("alvo_min") and v.get("alvo_max") else "") + "."
        s, q = v.get("subiram") or 0, v.get("desceram") or 0
        if s + q:
            t += f" Em três meses, {s} {'melhorou' if s == 1 else 'melhoraram'} a opinião e {q} {'piorou' if q == 1 else 'pioraram'}."
        out.append({"id": "analistas", "t": "O que preveem os analistas?", "v": T.pc(r, 0) + " num ano", "x": t + " Costumam ser otimistas: serve de orientação.", "bom": True if r > 0.1 and s >= q else False if r < 0 else None})
    elif v.get("votos") and sum(v["votos"].values()) >= 5:
        k = v["votos"]
        s, t = k.get("strongBuy", 0) + k.get("buy", 0), sum(k.values())
        out.append({"id": "analistas", "t": "O que dizem os analistas?", "v": f"{s} em {t} dizem comprar", "x": f"{k.get('hold', 0)} dizem para manter e {k.get('sell', 0) + k.get('strongSell', 0)} para vender. Costumam ser otimistas: serve de orientação.", "bom": True if s / t > 0.65 else False if s / t < 0.3 else None})
    if v.get("lucro_ano") is not None:
        g = v["lucro_ano"] / 100
        out.append({"id": "futuro", "t": "O lucro vai crescer?", "v": f"{T.pc(g, 0)} previsto", "x": f"Para o próximo ano, os analistas contam com o lucro por ação a {'subir' if g >= 0 else 'cair'} {T.pc(abs(g), 0, False)}.", "bom": True if g > 0.08 else False if g < 0 else None})
    return {"itens": out, "fontes": v.get("fontes") or [], "tem": time.time() - v["t"]} if out else None


def _g(x: float) -> str:
    return f"{T.num(x / 1e9, 1)} mil M$" if abs(x) >= 1e9 else f"{T.num(x / 1e6, 0)} M$"
