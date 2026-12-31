"""O guarda das tuas compras: para cada uma, vê se o motivo da compra ainda se mantém e diz o que fazer agora."""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from ..services.prices import get_state
from . import caminho
from . import cerebro as B
from . import compras as C
from . import dados as D
from . import duelo
from . import leitura as L
from . import tec as T


def _sinais(sym: str) -> dict:
    """Como está hoje o ativo por trás da compra."""
    if not sym or sym not in D.FECHOS:
        return {}
    nt = L.ler(sym, (B.CONTEXTO.get("noticias") or {}).get(sym) or [])
    a = B.avaliar(sym, nt)
    if not a:
        return {}
    c = D.serie(sym)
    ontem = c[:-1]
    m = T.media(ontem, 50)
    return {"a": a, "grave": nt.get("grave"), "perdeu50": bool(m and ontem[-1] < m)}


def _diz(o: dict, sg: dict) -> tuple[str, str, str]:
    """(ação, tom, explicação) de uma operação com plano."""
    px, cr = o["price"], o["type"] == "crypto"
    a = sg.get("a")
    if px >= o["target"]:
        return "Vende tudo agora", "pos", f"Chegou ao preço de venda. Ganhas {T.pc(o['ret'] / 100)}: era este o plano."
    if o.get("so_lucro"):
        falta = T.pc(o["target"] / px - 1, sinal=False)
        if o["ret"] >= 0:
            return "Mantém", "neutral", f"Já está com lucro. Faltam {falta} para o preço de venda."
        if o["ret"] > -1:  # os custos põem no vermelho uma compra acabada de fazer: não é motivo para alarme
            return "Mantém", "neutral", f"Está perto do preço a que compraste. Faltam {falta} para o preço de venda."
        q = " A moeda perdeu a tendência de subida, por isso pode demorar meses e cair mais. Não compres mais desta." if sg.get("perdeu50") else ""
        return "Deixa estar", "watch", f"A tua regra é só vender com lucro, por isso esperas. Faltam {falta} para o preço de venda.{q}"
    if px <= o["stop"] and D.salto(o.get("symbol", "")):
        return "Confirma o preço", "watch", "Mudou mais de 35% de um dia para o outro. Pode ser uma divisão de ações ou um erro da fonte: vê o preço na corretora antes de venderes."
    if px <= o["stop"]:
        return "Vende tudo agora", "neg", "Desceu até ao limite do plano. A ideia falhou: sair agora evita uma perda maior."
    if (date.fromisoformat(o["until"]) - date.today()).days < 0:
        return "Vende e segue em frente", "watch", "O prazo acabou sem chegar ao alvo. O dinheiro rende mais numa oportunidade nova."
    if cr and sg.get("perdeu50"):
        return "Vende agora", "neg", f"Fechou ontem abaixo da média de 50 dias: a subida que justificou a compra acabou. No passado, sair aqui evitou as quedas maiores. Estás com {T.pc(o['ret'] / 100)}."
    if sg.get("grave"):
        g = sg["grave"]
        return "Atenção", "watch", f"{a['nome']} {g['frase']} ({g['fontes']} fontes). Lê a notícia e decide se ainda queres ficar."
    falta = o["target"] / px - 1
    if a and a["tipo"] != "crypto" and a["preco"] < (T.media(D.serie(a["sym"]), 200) or 0):
        return "Mantém, com cuidado", "watch", f"Perdeu a tendência de fundo, por isso não compres mais desta. O limite de {T.num(o['stop'])} protege o que já tens. Faltam {T.pc(falta, sinal=False)} para o preço de venda."
    return "Mantém", "neutral", f"O motivo da compra continua de pé. Faltam {T.pc(falta, sinal=False)} para o preço de venda."


def ver(db: Session, user) -> dict:
    from ..api.nostop import _acc, _price
    from ..api.ops import _view
    from ..services.portfolio import summary

    itens = []
    for op in (get_state(db, f"ops:{user.id}") or {}).get("items") or []:
        if op.get("status") == "closed":
            continue
        if op["buy_symbol"] == op["symbol"] and D.preco(op["symbol"]):
            o = _view(db, op)
            o["price"] = D.preco(op["symbol"])
            o["ret"] = round((o["price"] / o["entry"] - 1) * 100 - (B.CUSTO.get(o["type"], 0.35) if o.get("horizon") == "v2" else 0), 2)
            o["pl"] = round(o["amount"] * o["ret"] / 100, 2)
        else:
            o = _view(db, op)
        sg = _sinais(o["symbol"])
        ac, tom, tx = _diz(o, sg)
        itens.append({"id": o["id"], "origem": "plano", "sym": o["symbol"], "compra_em": o["buy_symbol"], "nome": B.nome(o["symbol"]), "tipo": o["type"], "moeda": o["currency"],
                      "entrada": o["entry"], "preco": o["price"], "posto": o["amount"], "ganho": o["pl"], "ganho_pct": o["ret"], "alvo": o["target"], "limite": None if o.get("so_lucro") else o["stop"], "ate": None if o.get("so_lucro") else o["until"], "so_lucro": bool(o.get("so_lucro")),
                      "acao": ac, "tom": tom, "texto": tx, "nota": (sg.get("a") or {}).get("nota"), "acerto": sg["a"]["prova"]["ganhou"] if (sg.get("a") or {}).get("decisao") == "comprar" else None, "desde": o.get("opened_at"), "quantidade": o["amount"] * C.cambio((o.get("opened_at") or date.today().isoformat())[:10]) / o["entry"] if o["currency"] == "USD" else o["amount"] / o["entry"]})
    acc = _acc(db, user.id)
    for p in acc["positions"]:
        px = D.preco(p["symbol"]) or _price(db, p["symbol"]) or p["entry"]
        r = px / p["entry"] - 1
        sg = _sinais(p["symbol"])
        if px >= p["target"]:
            ac, tom, tx = "Vende tudo agora", "pos", "Chegou ao lucro que definiste. Confirma se a ordem limite vendeu e regista a venda."
        elif r < 0:
            ac, tom = "Deixa estar", "watch"
            tx = f"A tua regra é só vender com lucro: a ordem a {T.num(p['target'])} USDC fica à espera." + (" Mas atenção: a moeda está em queda e pode demorar meses. Não compres mais desta." if sg.get("perdeu50") else "")
        else:
            ac, tom, tx = "Mantém", "neutral", f"Já está com lucro. Faltam {T.pc(p['target'] / px - 1, sinal=False)} para a venda."
        itens.append({"id": p["id"], "origem": "usdc", "sym": p["symbol"], "compra_em": p["symbol"], "nome": B.nome(p["symbol"]), "tipo": "crypto", "moeda": "USDC", "entrada": p["entry"], "preco": px,
                      "posto": p["usdc"], "ganho": round(p["qty"] * px - p["usdc"], 2), "ganho_pct": round(r * 100, 2), "alvo": p["target"], "limite": None, "ate": None,
                      "acao": ac, "tom": tom, "texto": tx, "nota": (sg.get("a") or {}).get("nota"), "desde": datetime.fromtimestamp(p["at"], timezone.utc).isoformat(timespec="seconds") if p.get("at") else None, "quantidade": p["qty"]})
    st = user.settings if hasattr(user, "settings") else None
    try:
        pf = summary(db, user.id, getattr(st, "base_currency", None) or "EUR")
    except Exception:  # noqa: BLE001
        pf = {"positions": []}
    ja = {(i["sym"]) for i in itens}
    for p in pf["positions"]:
        if not p["is_open"] or p["symbol"] in ja:
            continue
        us = _base(db, p["symbol"])
        sg = _sinais(us)
        a = sg.get("a")
        if not a:
            ac, tom, tx = "Sem análise", "neutral", "A app ainda não tem histórico suficiente desta."
        elif sg.get("grave"):
            ac, tom, tx = "Atenção", "watch", f"{a['nome']} {sg['grave']['frase']} ({sg['grave']['fontes']} fontes)."
        elif a["decisao"] == "evitar":
            ac, tom, tx = "Pensa em sair", "watch", "Perdeu a tendência de subida. " + ("Enquanto a Bitcoin não virar, a cripto tende a continuar a cair." if a["tipo"] == "crypto" else "Costuma render menos do que as ações em subida.")
        else:
            ac, tom, tx = "Mantém", "neutral", "Continua em tendência de subida."
        ent, posto, ganho, gp, mo, eng, qtd = p["avg_cost"], p["cost_basis_base"], p["unrealized_base"], p["unrealized_pct"], pf.get("base_currency", "EUR"), None, p["quantity"]
        px = p["price"]
        txs = C._txs(db, user.id, p["symbol"])
        if us == p["symbol"] and us in D.FECHOS and txs and all(t.side == "buy" for t in txs):  # preço médio em dólares, como nas outras, e com os totais trocados corrigidos
            r = C.de_registo(txs, us)
            ent, posto, qtd, px, mo, eng = r["entrada"], r["euros"], r["quantidade"], D.preco(us), "USD", r["engano"]
            valor = qtd * px / D.eurusd()
            ganho, gp = round(valor - posto, 2), round((valor / posto - 1) * 100, 2) if posto else 0.0
            if a and a["tipo"] == "crypto" and ganho < 0 and ac == "Pensa em sair":  # na cripto, a regra dele é só vender com lucro
                ac, tx = "Deixa estar", "A tua regra na cripto é só vender com lucro, por isso esperas. A moeda perdeu a tendência de subida: pode demorar meses e cair mais. Não compres mais desta."
            if eng and not eng["total"]:
                ac, tom, tx = "Confirma o preço", "watch", f"Está registada a {T.num(eng['escrito'])} por cada uma, mas nesse dia valia perto de {T.num(eng['preco_dia'])}. Carrega em Mudar para corrigires."
        itens.append({"id": p["symbol"], "origem": "carteira", "sym": us, "compra_em": p["symbol"], "nome": a["nome"] if a else p["name"], "tipo": p["asset_type"], "moeda": mo,
                      "entrada": ent, "preco": px, "posto": posto, "ganho": ganho, "ganho_pct": gp, "alvo": None, "limite": None, "ate": None, "quantidade": qtd, "engano": eng,
                      "acao": ac, "tom": tom, "texto": tx, "nota": a["nota"] if a else None, "desde": p["first_buy"]})
    for i in itens:  # a ficha do investimento: quanto vale, quando se vende e o que costuma acontecer a partir daqui
        if i["alvo"] and i["preco"] and i["entrada"] and i["sym"] in D.FECHOS and i["origem"] == "plano" and i["moeda"] == "USD":
            i["ficha"] = caminho.investimento(i["sym"], i["posto"], i["entrada"], i["alvo"], i["limite"], (i["desde"] or date.today().isoformat())[:10], i["ate"], i["preco"], acerto=i.pop("acerto", None))
            if i["so_lucro"]:  # sem limite nem prazo, a tabela do passado não se aplica: não se mostra uma probabilidade que não foi medida
                i["ficha"] = caminho.so_lucro(i["ficha"])
            elif i["tom"] in ("neg", "pos"):  # o conselho manda: a ficha nunca diz "a correr bem" ao lado de "vende agora"
                i["ficha"]["estado"] = "sair" if i["tom"] == "neg" else "vender"
            elif i["tom"] == "watch" and i["ficha"]["estado"] in ("bem", "novo"):
                i["ficha"]["estado"] = "normal"
    for i in itens:
        i["irs"] = duelo.um_ano(i["desde"]) if i["tipo"] == "crypto" and i["desde"] else None
    ordem = {"neg": 0, "pos": 1, "watch": 2, "neutral": 3}
    itens.sort(key=lambda i: ordem[i["tom"]])
    return {"itens": itens, "agir": sum(i["tom"] in ("neg", "pos") for i in itens), "usdc_livre": acc["usdc"], "conta_usdc": bool(acc["usdc_in"])}


def _base(db: Session, sym: str) -> str:
    if sym in D.FECHOS or "." not in sym:
        return sym
    from ..services.eulistings import parent_of

    return parent_of(db, sym) or sym
