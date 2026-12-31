"""O resumo da manhã: o que fazer hoje, em cerca de um minuto. Só junta o que a app já decidiu; não decide nada de novo.

As frases trazem marcas [[chave|texto]]: a página acende o elemento com essa chave quando a voz diz esse texto.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..services import market
from . import diario
from . import tec as T

LX = ZoneInfo("Europe/Lisbon")
DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _hora(d: datetime) -> str:
    return f"{d.hour}:{d.minute:02d}"


def bolsa(agora: datetime) -> tuple[str, str]:
    """(estado, frase) da bolsa americana, em horas de Lisboa."""
    n = agora.astimezone(timezone.utc).replace(tzinfo=None)
    d = market.to_ny(n).date()
    if not market.is_trading_day(d):
        porque = "é feriado" if d in market.NYSE_HOLIDAYS else "é fim de semana"
        while not market.is_trading_day(d):
            d += timedelta(days=1)
        return "fechada", f"A bolsa americana [[bolsa|está fechada]], porque {porque}. Volta a abrir {DIAS[d.weekday()]}."
    ab, fe = (x(d).replace(tzinfo=timezone.utc) for x in (market.session_open_utc, market.session_close_utc))
    if agora < ab:
        return "abre", f"A bolsa americana [[bolsa|abre às {_hora(ab.astimezone(LX))}]]."
    if agora < fe:
        return "aberta", f"A bolsa americana [[bolsa|está aberta]] até às {_hora(fe.astimezone(LX))}."
    return "fechada", "A bolsa americana [[bolsa|já fechou]] por hoje."


def _compra(x: dict | None, k: str, onde: str) -> str:
    if not x:
        return f"{onde}, ainda não tenho dados."
    if x.get("contra"):
        return f"{onde}, a mais forte do momento é [[{k}|{x['nome']}]], com nota {x['nota']}. É uma compra arriscada. Compras perto de {T.num(x['preco'])} $ e vendes tudo a {T.num(x['plano']['alvo'])} $."
    if x["decisao"] == "comprar":
        return f"{onde}, a melhor compra é [[{k}|{x['nome']}]], com nota {x['nota']}. Compras perto de {T.num(x['preco'])} $ e vendes tudo a {T.num(x['plano']['alvo'])} $."
    if x.get("ordem"):
        return f"{onde}, não compres ao preço de agora. Deixa uma ordem de compra de [[{k}|{x['nome']}]] a {T.num(x['ordem']['preco'])} $. Se comprar, vendes tudo a {T.num(x['ordem']['alvo'])} $."
    f = next((c["nome"] for c in x["condicoes"] if not c["ok"]), None)
    return f"{onde}, hoje é para [[{k}|esperar]]. {x['nome']} está à frente, mas ainda lhe falta: {f[0].lower() + f[1:] if f and not f.startswith('Bitcoin') else f}." if f else f"{onde}, hoje é para [[{k}|esperar]]."


def manha(estado: dict, itens: list[dict], eventos: list[dict] = (), agora: datetime | None = None, velhas: str | None = None) -> dict:
    agora = agora or datetime.now(timezone.utc)
    lx = agora.astimezone(LX)
    ola = "Bom dia" if lx.hour < 13 else "Boa tarde" if lx.hour < 20 else "Boa noite"
    st, fb = bolsa(agora)
    c = [{"id": "ola", "titulo": f"{ola}.", "bolsa": st, "data": f"{DIAS[lx.weekday()]}, {lx.day} de {MESES[lx.month - 1]}",
          "frases": [f"{ola}. Hoje é [[data|{DIAS[lx.weekday()]}, {lx.day} de {MESES[lx.month - 1]}]].", fb]}]

    leve = lambda x: x and {k: x[k] for k in ("sym", "nome", "tipo", "decisao", "nota", "preco", "dia")} | {"alvo": x["plano"]["alvo"], "alvo_pct": x["plano"]["alvo_pct"], "falta": next((z["nome"] for z in x["condicoes"] if not z["ok"]), None), "ordem": x.get("ordem")}  # noqa: E731
    a, cr = estado.get("acao"), estado.get("cripto")
    f = [_compra(a, "acao", "Nas ações") if not velhas else f"Nas ações, [[acao|não confies hoje]]: os preços que tenho são de {velhas[8:10]} do {int(velhas[5:7])}.", _compra(cr, "cripto", "Na cripto")]
    if st != "aberta" and a and a["decisao"] == "comprar" and not velhas:
        f.insert(1, "Espera que a bolsa abra e confirma aqui antes de comprares.")
    c.append({"id": "comprar", "titulo": "O que comprar", "acao": leve(a), "cripto": leve(cr), "frases": f})

    agir = [i for i in itens if i["tom"] in ("neg", "pos")]
    vig = [i for i in itens if i["tom"] == "watch"]
    if not itens:
        f = ["Ainda não tens compras registadas, por isso não há nada para vender."]
    elif agir:
        f = [f"Nas tuas compras, {'há uma' if len(agir) == 1 else f'há {len(agir)}'} para tratar já."] + [f"[[c{k}|{i['nome']}]]: {i['acao'][0].lower() + i['acao'][1:]}. {i['texto'].split('. ')[0].rstrip('.')}." for k, i in enumerate(agir[:3])]
    elif vig:
        f = ["Nas tuas compras, não há nada urgente."] + [f"Vigia [[c{k}|{i['nome']}]]. {i['texto'].split('. ')[0].rstrip('.')}." for k, i in enumerate(vig[:2])]
    else:
        f = [f"Tens {len(itens)} {'compra, e está' if len(itens) == 1 else 'compras, e estão todas'} dentro do plano. [[c0|Não tens de fazer nada]]."]
    c.append({"id": "tuas", "titulo": "As tuas compras", "itens": [{k: i[k] for k in ("sym", "nome", "acao", "tom", "texto", "ganho", "ganho_pct", "origem")} for i in (agir or vig or itens)[:3]], "total": len(itens), "frases": f})

    cl, tm = estado.get("clima") or {}, estado.get("temas") or []
    f = [cl.get("frase") or "Ainda estou a ler o mercado."]
    if tm:
        f.append(f"O assunto mais falado é [[tema0|{tm[0]['tema']}]]: {tm[0]['texto']}.")
    minhas = {i["sym"] for i in itens}
    c.append({"id": "mundo", "titulo": "Lá fora", "clima": {k: {"nota": cl[k]["nota"], "vento": cl[k]["vento"]} for k in ("acoes", "cripto") if k in cl}, "temas": [{k: t[k] for k in ("tema", "texto", "acoes", "cripto")} for t in tm[:3]],
              "eventos": list(eventos)[:2], "frases": f + [f"{e['nome']} [[ev{k}|{e['frase']}]]." for k, e in enumerate(eventos[:2])]})

    lim = (lx.date() + timedelta(days=3)).isoformat()
    ag = [x for x in estado.get("agenda") or [] if lx.date().isoformat() <= x["quando"][:10] <= lim and (x["peso"] >= 2 or x.get("sym") in minhas) and not (x["tipo"] == "feriado" and x["quando"][:10] == lx.date().isoformat())][:3]
    gat = (cr or {}).get("gatilho") or {}
    f = []
    for k, x in enumerate(ag):
        d = datetime.fromisoformat(x["quando"]) if len(x["quando"]) > 10 else None
        dl = d.astimezone(LX).date() if d else datetime.fromisoformat(x["quando"]).date()
        dd = (dl - lx.date()).days
        f.append(f"{'Hoje' if dd == 0 else 'Amanhã' if dd == 1 else DIAS[dl.weekday()].capitalize()}{f', às {_hora(d.astimezone(LX))}' if d else ''}: [[ag{k}|{x['o_que']}]].")
    if cr and cr["decisao"] != "comprar" and gat.get("texto"):
        f.append(f"Na cripto, o sinal que espero é [[gatilho|{gat['texto']}]].")
    if not f:
        f = ["Não há nada de importante marcado para os próximos três dias."]
    c.append({"id": "vigiar", "titulo": "O que vigiar", "agenda": ag, "gatilho": gat.get("texto") if cr and cr["decisao"] != "comprar" else None, "frases": f})

    r = diario.resumo()
    rel = next((x for x in reversed(diario.ler()["relatorios"]) if x["dia"] < lx.date().isoformat()), None)
    e = lambda x: ("mais " if x > 0 else "menos " if x < 0 else "") + f"{T.num(abs(x), 0)} €"  # noqa: E731
    if r["compras"]:
        f = [f"Desde 24 de dezembro, seguir a app a fingir, com mil euros por compra, dá [[total|{e(r['total'])}]]."] + ([f"No último dia, {e(rel['do_dia'])}."] if rel else [])
    else:
        f = ["A app ainda [[total|não fez nenhuma compra]] a fingir desde 24 de dezembro."]
    f.append("É tudo. Confirma sempre o preço antes de comprares.")
    c.append({"id": "contas", "titulo": "Como vai a app", "total": r["total"], "compras": r["compras"], "com_lucro": r["com_lucro"], "fechadas": r["fechadas"], "ontem": rel and rel["do_dia"], "frases": f})
    return {"em": agora.isoformat(), "ola": ola, "cartoes": c}


def curto(m: dict) -> str:
    """O mesmo, em duas linhas, para o aviso no telemóvel. Sem montantes."""
    c = {x["id"]: x for x in m["cartoes"]}
    p = []
    for k, n in (("acao", "Ações"), ("cripto", "Cripto")):
        x = c["comprar"][k]
        if x:
            p.append(f"{n}: {'comprar ' + x['nome'] if x['decisao'] == 'comprar' else f"ordem de compra de {x['nome']} a {T.num(x['ordem']['preco'])} $" if x.get('ordem') else 'esperar'}.")
    q = sum(i["tom"] in ("neg", "pos") for i in c["tuas"]["itens"])
    if q:
        p.append(f"Tens {q} {'compra' if q == 1 else 'compras'} para tratar.")
    return " ".join(p) + " Abre a app para ouvires o resumo."


def texto(m: dict) -> str:
    import re

    return "\n\n".join(re.sub(r"\[\[[^|]*\|(.*?)\]\]", r"\1", " ".join(x["frases"])) for x in m["cartoes"])
