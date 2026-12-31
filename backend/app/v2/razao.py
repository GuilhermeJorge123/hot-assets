"""Porque é esta a escolha: a explicação completa, por pontos, em português simples e sem falar em dinheiro.

Só usa o que a app mediu. Cada ponto diz o facto, o que ele quer dizer e se pesa a favor ou contra. O lado mau aparece sempre.
"""
from __future__ import annotations

from . import dados as D
from . import empresa as E
from . import tec as T

# porque é que cada condição importa: é isto que transforma "falta X" numa explicação
IMPORTA = {
    "Bitcoin em subida": "Quando a Bitcoin cai, arrasta quase todas as moedas, mesmo as boas. Por isso é a primeira coisa que vejo.",
    "A própria moeda em subida": "Comprar uma moeda que está a descer é apostar que ela vai parar de cair logo a seguir, e isso raramente se acerta.",
    "Mais forte do que as outras": "O dinheiro costuma ir para as mais fortes. As fracas são as primeiras a cair quando algo corre mal.",
    "Fácil de comprar e vender": "Se há poucos compradores, na hora de vender podes não conseguir o preço que vês no ecrã.",
    "Tendência de fundo a subir": "Uma empresa em queda há meses pode sempre cair mais. Só compro as que estão a subir no longo prazo.",
    "Das mais fortes do último ano": "As ações que lideram costumam continuar à frente. As que ficaram para trás têm normalmente uma razão.",
    "Preço em saldo": "Quem compra logo a seguir a uma subida paga caro. Prefiro esperar uns dias por uma pausa e entrar mais barato.",
    "Sem resultados à porta": "No dia em que uma empresa mostra as contas, o preço pode dar um salto enorme para qualquer lado. Isso é sorte, não é análise.",
    "Sem saltos grandes": "Numa ação que salta muito, uma má semana apaga vários lucros pequenos.",
    "Sem más notícias graves": "Uma má notícia séria muda tudo o que o preço dizia antes dela.",
    "Preços atualizados": "Decidir com preços antigos é decidir às cegas.",
    "Preço confirmado": "Se duas fontes não dizem o mesmo preço, uma delas está errada.",
}
FRACO = {"Força face às outras": "a força, porque há outras a subir mais", "Tendência": "a tendência, porque o preço ainda está pouco acima da média longa", "Momento de entrada": "o momento de entrada, porque o preço já não está no ponto mais barato",
         "Mercado global": "o mercado à volta, que ajuda pouco", "Notícias": "as notícias, que não trazem nada de novo a favor"}


def _grande(x: float) -> str:
    return f"{T.num(x / 1e9, 1)} mil milhões de dólares" if x >= 1e9 else f"{T.num(x / 1e6, 0)} milhões de dólares"


def _frase(t: str) -> str:
    t = t.strip().rstrip(".")
    return t[:1].upper() + t[1:] + "."


def _negocio(a: dict) -> dict | None:
    n, sym = a["nome"], a["sym"]
    if a["tipo"] == "stock":
        k = E.de(sym)
        if not k:
            return None
        bom = k["lucro"] > 0 and (k["cresce"] is None or k["cresce"] > 0)
        t = f"No {k['trimestre']}, {n} " + (f"teve um lucro de {_grande(k['lucro'])}" if k["lucro"] > 0 else f"perdeu {_grande(-k['lucro'])}")
        if k["cresce"] is not None:
            t += f" e vendeu {'mais' if k['cresce'] >= 0 else 'menos'} {T.pc(abs(k['cresce']), sinal=False)} do que um ano antes"
        t += "."
        if k["margem"] is not None and k["margem_antes"] is not None and k["lucro"] > 0:
            m, ma = k["margem"] * 100, k["margem_antes"] * 100
            t += f" Em cada 100 dólares de vendas ficam {T.num(m, 1)} de lucro; há um ano ficavam {T.num(ma, 1)}." if ma > 0 else f" Em cada 100 dólares de vendas ficam {T.num(m, 1)} de lucro; há um ano dava prejuízo."
        t += " É um negócio que está a crescer e a ganhar dinheiro." if bom else " Isto pesa contra: o negócio não está no melhor momento, e por isso a escolha assenta mais no preço do que nas contas." if a["decisao"] == "comprar" else " As contas não ajudam."
        return {"id": "negocio", "t": "A empresa por trás", "x": t, "bom": bom}
    if a["tipo"] == "crypto":
        m = E.ler()["moedas"].get(sym)
        if not m or not m.get("valor"):
            return None
        t = (f"É a {m['lugar']}.ª maior criptomoeda" if m.get("lugar") else f"{n} é uma criptomoeda") + f", com um valor de {_grande(m['valor'])}."
        bom = bool(m.get("lugar") and m["lugar"] <= 20)
        t += " As maiores costumam cair menos quando o mercado se assusta." if bom else " É das mais pequenas que acompanho: pode subir depressa, mas também cai mais do que as grandes."
        if m.get("recorde") is not None:
            t += f" Está {T.pc(abs(m['recorde']), 0, False)} abaixo do preço mais alto de sempre."
        return {"id": "negocio", "t": "A moeda por trás", "x": t, "bom": bom}
    return {"id": "negocio", "t": "O que há lá dentro", "x": f"{n} é um fundo com muitas empresas. Se uma correr mal, as outras amparam: por isso mexe menos do que uma ação sozinha, tanto a subir como a descer.", "bom": True}


def contar(a: dict, noticias: str, mundo: str, tms: list[dict], outros: list[dict]) -> list[dict]:
    """Os pontos da explicação: [{id, t (título), x (texto), bom: True/False/None}]."""
    cr, etf, n, buy, sym = a["tipo"] == "crypto", a["tipo"] == "etf", a["nome"], a["decisao"] == "comprar", a["sym"]
    c = D.serie(sym)
    m, dias_m = T.media(c, 50 if cr else 200), 50 if cr else 200
    dist = a["preco"] / m - 1 if m else 0
    topo = a["preco"] / max(c[-(30 if cr else 21):]) - 1
    sem, falta, bons = a["semana"] or 0, [x for x in a["condicoes"] if not x["ok"]], [x for x in a["condicoes"] if x["ok"]]
    v: list[dict] = []
    por = lambda i, t, x, bom=None: v.append({"id": i, "t": t, "x": x, "bom": bom})  # noqa: E731
    lugar = next((i + 1 for i, o in enumerate(outros) if o["sym"] == sym), None)

    # 1. a ideia, numa frase que se possa repetir a outra pessoa
    if buy and a["panico"]:
        por("ideia", "A ideia", f"Há medo na bolsa e quase tudo caiu ao mesmo tempo, incluindo empresas que continuam bem. {n} é uma delas: caiu com as outras, mas não perdeu a subida de fundo. É nestes dias de susto que se compra bom por menos.", True)
    elif a.get("contra"):
        por("ideia", "A ideia", f"{n} é a melhor cripto do momento: {a['escolha']['porque']}" + (" (é essa a regra que melhor resultou nos últimos dois anos)" if a["escolha"]["id"] != "media20" else "") + (". A Bitcoin está sem força" if not any(z["nome"].startswith("Bitcoin") and z["ok"] for z in a["condicoes"]) else "") + f". O mercado não ajuda, por isso é uma compra arriscada, para um lucro pequeno: {T.pc(a['plano']['alvo_pct'])} e sai-se.", True)
    elif buy and cr:
        por("ideia", "A ideia", (f"A Bitcoin está em subida e isso puxa pelo resto do mercado. Entre as moedas que podes comprar, {n} é das que está a responder com mais força." if sym != "BTC" else "A Bitcoin está em subida em quase todos os prazos, e é ela que puxa pelo resto do mercado.") + " Compro força com o vento a favor.", True)
    elif buy and etf:
        por("ideia", "A ideia", f"{n} está a subir há meses e fez uma pausa nos últimos dias. Compro o conjunto inteiro um pouco mais barato, sem depender de uma só empresa.", True)
    elif buy:
        por("ideia", "A ideia", f"{n} junta duas coisas que raramente aparecem ao mesmo tempo: é das ações mais fortes do último ano e está uns dias mais barata. Não é uma empresa em queda à procura do fundo. É uma empresa em subida que parou para respirar.", True)
    elif a["decisao"] == "esperar":
        por("ideia", "A ideia", (f"{n} é a que está mais perto de ser compra, mas ainda não chegou lá" if lugar == 1 else f"{n} tem coisas boas, mas ainda não é altura de comprar") + f". Já cumpre {len(bons)} de {len(a['condicoes'])} condições. Entrar agora era adivinhar; esperar pelo sinal é seguir o que resultou melhor nos testes.", None)
    else:
        por("ideia", "A ideia", f"{n} está a descer há demasiado tempo para eu a aconselhar. Pode parecer barata, mas uma coisa que cai pode sempre cair mais. Fico de fora até a direção mudar.", False)

    # 2. a força
    if not etf:
        f, per = min(99, round(a["forca"])), a["mes"] if cr else a["ano"]
        forte = a["forca"] >= (50 if cr else 70)
        x = f"{'Em 30 dias' if cr else 'Num ano'}, {'subiu' if (per or 0) >= 0 else 'desceu'} {T.pc(abs(per or 0), sinal=False)}. "
        x += f"Descontando os saltos, porque subir com calma vale mais do que subir aos solavancos, bate {f}% das {'outras moedas' if cr else 'grandes ações americanas'} que comparo."
        x += (" Está no grupo da frente, e quem vai à frente costuma continuar durante algum tempo." if forte else " Há muitas a fazer melhor, e o dinheiro costuma preferir essas.")
        por("forca", "É das mais fortes" if forte else "Não é das mais fortes", x, forte)

    # 3. o momento
    if buy and not cr:
        x = (f"Na última semana desceu {T.pc(-sem, sinal=False)}" if sem < -0.002 else "Recuou nos últimos dias") + (f" e está {T.pc(-topo, sinal=False)} abaixo do ponto mais alto do último mês" if topo < -0.005 else "")
        x += f". Mesmo assim, continua {T.pc(dist, sinal=False)} acima do preço médio dos últimos {dias_m} dias: a descida não estragou a subida de fundo. É aqui que prefiro entrar. Nos testes, comprar em qualquer dia, sem esperar por esta pausa, rendeu menos."
        por("momento", "O preço de entrada é bom", x, True)
    elif a.get("contra"):
        por("momento", "O mercado está contra", "Estas condições falham hoje: " + "; ".join((z["nome"] if z["nome"].startswith("Bitcoin") else z["nome"][:1].lower() + z["nome"][1:]) for z in falta) + ". Numa compra normal, isto chegava para eu dizer não. Aqui escolho a melhor que há, com menos ambição.", False)
    elif buy:
        por("momento", "O momento é este", f"Está {T.pc(dist, sinal=False)} acima do preço médio dos últimos {dias_m} dias, por isso a subida está viva. " + (f"Está a {T.pc(-topo, sinal=False)} do ponto mais alto do último mês." if topo < -0.005 else "Está no ponto mais alto do último mês, sinal de que há quem queira comprar mesmo a este preço.") + " Enquanto se mantiver acima dessa média, a ideia continua de pé.", True)
    else:
        ja = {"Das mais fortes do último ano", "Mais forte do que as outras"} if any(z["id"] == "forca" and not z["bom"] for z in v) else set()  # já ficou dito no ponto da força
        for i, q in enumerate([z for z in falta if z["nome"] not in ja][:2]):
            suj = q["nome"].startswith(("Bitcoin", "Sem más", "Preço"))
            por(f"falta{i}", f"O que falta: {q['nome'][:1].lower() + q['nome'][1:] if not q['nome'].startswith('Bitcoin') else q['nome']}", _frase((f"A Bitcoin tem {q['texto']}" if q["nome"].startswith("Bitcoin") else q["texto"]) if suj else f"{n} {q['texto']}") + " " + IMPORTA.get(q["nome"], ""), False)

    # 4. a empresa ou a moeda
    g = _negocio(a)
    if g:
        v.append(g)

    # 5. o alvo cabe no que ela mexe
    pl = a["plano"]
    if buy:
        k = pl["alvo_pct"] / a["atr"]
        por("calma", "O que lhe peço é pouco" if k <= 2.2 else "O que lhe peço", f"Num dia normal, {n} mexe {T.pc(a['atr'], sinal=False)}, para cima ou para baixo. Para chegar ao preço de venda precisa de subir {T.pc(pl['alvo_pct'], sinal=False)}, "
            + (f"o que equivale a {T.num(k, 0 if abs(k - round(k)) < 0.05 else 1)} dias normais seguidos a favor" if k >= 1.05 else "menos do que mexe num dia normal") + ". Não preciso que aconteça nada de extraordinário: só que continue a fazer o que tem feito.", True)

    # 6 e 7. o mundo e as notícias
    bom, mau = next((t for t in tms if t["efeito"] > 0), None), next((t for t in tms if t["efeito"] < 0), None)
    x = mundo.split(" A ajudar")[0].split(" A atrapalhar")[0]
    if bom:
        x += f" A ajudar: {bom['texto']}."
    if mau:
        x += f" {'Mas atenção' if bom else 'A atrapalhar'}: {mau['texto']}."
    por("mundo", "O que se passa no mundo", x, True if "a favor" in mundo else False if "contra" in mundo else None)
    por("noticias", "O que dizem as notícias", noticias, True if a["tom"] > 0.15 else False if a["tom"] < -0.15 else None)

    # 8. porque esta e não outra
    segs = [o for o in outros if o["sym"] != sym][:2]
    if segs and lugar:
        def diz(o):
            f0 = next((q for q in o["condicoes"] if not q["ok"]), None)
            if o.get("ordem"):
                return f"{o['nome']} tem {o['nota']} e também só lhe falta o preço"
            return f"{o['nome']} tem {o['nota']}" + (f" e falha em “{f0['nome'][:1].lower() + f0['nome'][1:] if not f0['nome'].startswith('Bitcoin') else f0['nome']}”" if f0 and o["decisao"] != "comprar" else " e também é compra")
        if lugar == 1:
            por("outras", "Porque esta e não outra" if buy else "Porque é a mais bem colocada", f"Comparei {len(outros)} {'moedas' if cr else 'ações e fundos'} com as mesmas regras. {n} ficou em primeiro, com nota {a['nota']} em 100. " + ". A seguir, ".join([_frase(diz(segs[0]))[:-1], *[diz(o) for o in segs[1:]]]) + ".", True)
        else:
            por("outras", "Há melhor do que esta?", f"Há. {n} está em {lugar}.º lugar entre {len(outros)}, com nota {a['nota']}. À frente está {outros[0]['nome']}, com {outros[0]['nota']}" + (", que é compra." if outros[0]["decisao"] == "comprar" else ", a que só falta o preço: tem uma ordem de compra pronta a deixar." if outros[0].get("ordem") else ", que também ainda não é compra."), False)

    # 9. o lado mau, sempre
    if buy:
        p = min(a["partes"], key=lambda z: z["valor"])
        por("contra", "O que me deixa de pé atrás", f"O ponto mais fraco é {FRACO.get(p['nome'], p['nome'].lower())}. E nenhuma regra acerta sempre: em 100 compras iguais a esta no passado, " + (f"{a['prova']['ganhou']} chegaram ao preço de venda no primeiro mês e {100 - a['prova']['ganhou']} não. Como só vendes com lucro, nessas ficas à espera, às vezes muitos meses." if cr else f"{a['prova']['ganhou']} deram lucro e {100 - a['prova']['ganhou']} deram prejuízo. Por isso há um preço para sair se a ideia falhar."), False)
        por("conclusao", "A minha conclusão", (f"Entre tudo o que comparei, {n} é a compra que mais me convence hoje{' na cripto' if cr else ' na bolsa'}" if lugar == 1 else f"{n} é uma boa compra, embora haja outra à frente") + ". " +
            ("Só entra quem aceita o risco: usa uma parte pequena do dinheiro e guarda o resto para as compras seguintes." if a.get("contra") else "Tem a Bitcoin a ajudar, está em subida e é das mais fortes." if cr else "Tem o preço em saldo dentro de uma subida e passou em todas as perguntas.") + " Não é uma certeza: é a que tem mais a favor e menos contra.", True)
    elif a.get("ordem"):
        o = a["ordem"]
        por("conclusao", "A minha conclusão", f"Só lhe falta o preço. Em vez de ficares a olhar, deixa uma ordem de compra a {T.num(o['preco'])} dólares: em 100 dias parecidos, o preço chegou lá em {o['chance']}. Se não chegar, não compras e não perdes nada. Se chegar, compras mais barato do que agora, e nos testes essas compras deram tanto lucro como as outras.", None)
    elif a["gatilho"]:
        por("conclusao", "A minha conclusão", f"Ainda não. Passa a compra se {a['gatilho']['texto']}. Até lá, não perdes nada em esperar: perder uma subida custa menos do que entrar mal.", None)
    return v
