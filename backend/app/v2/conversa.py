"""A conversa com a app: percebe a pergunta, faz as análises que ela pede e responde em português simples, com tudo para ver.

`entende` divide a pergunta em pedidos, `mente` faz cada análise com os dados da app e aqui junta-se tudo numa resposta e num relatório.
Funciona sem IA externa; com uma IA ligada, ela ajuda a perceber perguntas difíceis e escreve o texto, presa aos números que a app calculou.
"""
from __future__ import annotations

import logging
import re

from . import cerebro as B
from . import ciclo as K
from . import dados as D
from . import entende as N
from . import ia
from . import mente

log = logging.getLogger(__name__)
achar = N.achar
VAZIO = {"ativos": [], "cartoes": [], "comparar": None, "seguir": [], "ia": None, "pedido": None, "relatorio": None}
IDEIAS = ["O que compro hoje?", "Quais são as ações calmas, com lucro e em subida?", "Se a Bitcoin cair 10%, o que acontece à Solana?"]


def _cartoes(syms: list[str]) -> list[dict]:
    por = {x["sym"]: x for x in K.ESTADO.get("lista") or []}
    return [{**{k: x[k] for k in ("sym", "nome", "tipo", "decisao", "nota", "preco", "dia", "faisca")}, "alvo_pct": x["plano"]["alvo_pct"]} for s in syms if (x := por.get(s))]


async def _resolve(texto: str, procura) -> tuple[str, list[str], list[str]]:
    """Empresas que a app não segue: procura-as nas bolsas americanas e vai buscar a história na hora."""
    fora, falhou = [], []
    for w in N.desconhecidos(texto):
        s = w if w.isupper() and w in D.FECHOS else None
        if not s:
            for q in dict.fromkeys([procura(w) if procura else None, w if re.fullmatch(r"[A-Z]{2,5}", w) else None]):
                try:
                    if q and await D.acao_nova(q[0] if isinstance(q, tuple) else q):
                        s = q[0] if isinstance(q, tuple) else q
                        if isinstance(q, tuple) and s not in D.UNIVERSO:
                            B.CONTEXTO.setdefault("nomes", {})[s] = {"n": q[1]}
                        break
                except Exception as e:  # noqa: BLE001
                    log.info("procura de %s: %s", w, type(e).__name__)
        if s:
            texto = re.sub(rf"\b{re.escape(w)}\b", s, texto)
        else:
            (falhou if procura and procura(w) else fora).append(w)
    return texto, fora, falhou


async def responder(texto: str, historico: list[dict], guarda: dict | None, lugares: dict | None = None, resumo_=None, erros_=None, procura=None, europa=None) -> dict:
    if not K.ESTADO.get("lista"):
        return {**VAZIO, "texto": "Ainda estou a ler o mercado. Dá-me um minuto e volta a perguntar."}
    c = {"guarda": guarda, "lugares": lugares, "resumo": resumo_, "erros": erros_, "europa": europa}
    hist = [{**h, "pedido": N.valida(h.get("pedido")) if h.get("pedido") else None} for h in historico[-8:] if isinstance(h, dict)]
    for h in hist:
        h["ativos"] = [s for s in h.get("ativos") or [] if isinstance(s, str) and s in D.FECHOS]
    novo, fora, falhou = await _resolve(texto, procura)
    pedidos = N.entender(novo, hist)
    if any(p["f"] is None or p.get("duvida") for p in pedidos) or len(texto.split()) >= 14 and len(pedidos) == 1:  # perguntas difíceis: se houver IA, ela ajuda a perceber
        pl = await ia.planear(novo, hist)
        if pl:
            pedidos = pl
    partes = []
    for p in pedidos:
        if p["f"] is None:
            continue
        if p["f"] in N.PEDE_ATIVO and not p["syms"]:
            if len(pedidos) == 1 and not fora and not falhou:
                return {**VAZIO, "texto": "De que ação ou moeda estás a falar? Diz-me o nome e faço a conta.", "seguir": [f"{texto.rstrip(' ?.')} na {x}?"[:120] for x in ("Bitcoin", "Nvidia")]}
            continue
        try:
            r = await mente.fazer(p, c)
        except Exception:  # noqa: BLE001 — uma parte que falhe não pode calar as outras
            log.exception("perguntar: %s", p.get("f"))
            r = mente.resposta("", "Esta parte falhou e não te vou dar um número errado. Tenta perguntar de outra forma.", [])
        if r:
            partes.append({**r, "pedido": p})
    aviso = " ".join(([f"Não encontrei {mente._junta(['“' + w + '”' for w in fora])} nas bolsas americanas, e são essas que sigo, com mais {len(D.CRIPTO)} criptomoedas."] if fora else []) +
                     ([f"Conheço {mente._junta(['“' + w + '”' for w in falhou])}, mas não consegui agora a história dos preços. Volta a perguntar daqui a uns minutos."] if falhou else []))
    if not partes:
        return {**VAZIO, "texto": aviso + (" Se tiveres o símbolo americano, escreve-o em maiúsculas." if fora else "") if aviso else "Não percebi bem o que queres saber, e prefiro dizer isso a inventar. Diz-me o nome da ação ou da moeda, ou o que queres comparar, procurar ou calcular.", "seguir": IDEIAS}
    if aviso and all(p["pedido"]["f"] in ("melhor", "mercado") and not p["pedido"].get("euros") for p in partes):
        return {**VAZIO, "texto": aviso, "seguir": IDEIAS}  # perguntou por uma empresa em concreto: não se responde com outra
    if m := re.search(r"\b(?:em|numa?s?|com) (\d|uma|duas|tr[eê]s|quatro|cinco) (?:frases?|linhas?)\b", texto.lower()):  # pediu curto: dá-se curto
        k = int(m.group(1)) if m.group(1).isdigit() else N.NUMS[N.n(m.group(1))]
        for p in partes:
            p["texto"] = " ".join(re.split(r"(?<=[.!?])\s+", p["texto"])[:max(1, k)])
    base = "\n\n".join(([aviso] if aviso else []) + [p["texto"] for p in partes])
    if aviso:
        partes[0]["texto"] = aviso + " " + partes[0]["texto"]
    ativos = list(dict.fromkeys(s for p in partes for s in p["ativos"]))[:6]
    por = {x["sym"] for x in K.ESTADO["lista"]}
    seguir = list(dict.fromkeys(s for i in range(3) for p in partes for s in p["seguir"][i:i + 1]))
    feitas = {N.n(texto).strip(" ?.!"), *(N.n(str(h.get("texto", ""))).strip(" ?.!") for h in hist if h.get("de") == "eu")}
    ja = {(p["pedido"]["f"], tuple(p["pedido"].get("syms") or [])[:1], p["pedido"].get("foco")) for p in partes}
    seguir = [s for s in seguir if not any((q["f"], tuple(q["syms"])[:1], q.get("foco")) in ja for q in N.entender(s)[:1] if q["syms"])]
    seguir = [s for s in seguir if N.n(s).strip(" ?.!") not in feitas][:3]
    out, quem = await ia.escrever(texto, hist, partes, base)
    ult = partes[-1]["pedido"]
    rel = {"pergunta": texto, "titulo": partes[0]["titulo"] if len(partes) == 1 else mente._junta([p["titulo"] for p in partes if p["titulo"]]), "em": D.agora(), "texto": out, "ia": quem, "ativos": ativos,
           "precos": {x["sym"]: [x["preco"], x["nota"], x["decisao"], x["nome"]] for x in K.ESTADO["lista"] if x["sym"] in ativos}, "precos_em": D.META.get("precos_acoes") or D.META.get("precos_cripto"),
           "partes": [{"titulo": p["titulo"], "texto": p["texto"], "blocos": p["blocos"]} for p in partes]}
    return {"texto": out, "ativos": ativos, "cartoes": _cartoes(ativos[:4]), "seguir": seguir, "ia": quem, "pedido": {k: v for k, v in ult.items() if k != "texto"}, "aviso": aviso or None,
            "comparar": ativos if len(ativos) == 2 and len({x in D.CRIPTO for x in ativos}) == 1 and set(ativos) <= por else None, "relatorio": rel if any(p["blocos"] for p in partes) else None}
