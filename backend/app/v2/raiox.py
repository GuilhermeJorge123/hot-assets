"""Tudo o que foi visto antes de uma decisão, ponto por ponto: o que é, quanto deu, se ajuda ou trava, de onde vem e de quando é."""
from __future__ import annotations

import time
from datetime import date

from . import cerebro as B
from . import dados as D
from . import empresa as E
from . import noticias as Q
from . import tec as T

FONTE = {"btc": "Binance", "amplitude_c": "Binance", "fng": "alternative.me", "digitais": "DefiLlama"}
_hist: dict = {}


def _i(nome: str, valor: str, ok: bool | None, texto: str, fonte: str = "", em: str | None = None) -> dict:
    return {"nome": nome, "valor": valor, "ok": ok, "texto": texto, "fonte": fonte, "em": em}


def _grande(x: float) -> str:
    return f"{T.num(x / 1e9, 1)} mil milhões $" if x >= 1e9 else f"{T.num(x / 1e6, 0)} milhões $"


def historia(sym: str, longa: list | None = None) -> dict | None:
    """As outras vezes em que ESTE ativo deu o mesmo sinal de preço, e o que aconteceu a seguir com o mesmo plano."""
    rows = D.FECHOS.get(sym) or []
    if longa and len(longa) > len(rows):
        rows = longa
    if len(rows) < 320:
        return None
    ch = (sym, rows[-1][0], len(rows), B.modo())
    if _hist.get(sym, (None,))[0] == ch:
        return _hist[sym][1]
    c, tp = [r[1] for r in rows], D.tipo(sym)
    cr, pl, custo = tp == "crypto", B.plano(tp), B.CUSTO[tp] / 100
    btc = {r[0]: i for i, r in enumerate(D.FECHOS.get("BTC") or [])} if cr else {}
    cb = D.serie("BTC") if cr else []
    vezes, i = [], 205
    while i < len(c) - 2:
        s = c[:i + 1]
        if cr:
            j = btc.get(rows[i][0])
            sinal = j is not None and j >= 200 and T.voto(cb[:j + 1])["favor"] and s[-1] > T.media(s, 50) and not (s[-2] > T.media(s[:-1], 50) and vezes and vezes[-1]["fim_i"] == i)
        else:
            sinal = s[-1] > T.media(s, 200) and T.rsi2(s) < 10
        if not sinal:
            i += 1
            continue
        a = T.atr_fechos(s) or 0.03
        if pl.get("agita") and a > pl["agita"]:  # nessa altura mexia demais: hoje a app não a comprava
            i += 1
            continue
        alvo, lim = s[-1] * (1 + B.lucro_alvo(pl, a)), s[-1] * (1 - pl["limite"] * a) if pl["limite"] else None
        k, como = i, None
        while k < len(c) - 1 and como is None:
            k += 1
            if c[k] >= alvo:
                como = "alvo"
            elif lim and c[k] <= lim:
                como = "saida"
            elif k - i >= pl["dias"]:
                como = "prazo"
        if como is None:
            break  # ainda não acabou: não conta
        px = alvo if como == "alvo" else c[k]  # a ordem de venda executa ao preço marcado, não ao fecho desse dia
        vezes.append({"de": rows[i][0], "ate": rows[k][0], "entrada": c[i], "saida": px, "ret": px / c[i] - 1 - custo, "como": como, "dias": k - i, "fim_i": k})
        i = k + 1
    r = None
    if vezes:
        g = sum(v["ret"] > 0 for v in vezes)
        r = {"desde": rows[205][0], "n": len(vezes), "lucro": g, "media": sum(v["ret"] for v in vezes) / len(vezes), "pior": min(v["ret"] for v in vezes), "melhor": max(v["ret"] for v in vezes),
             "poucas": len(vezes) < 10, "vezes": [{k: v[k] for k in ("de", "ate", "entrada", "saida", "ret", "como", "dias")} for v in vezes][-24:]}
    _hist[sym] = (ch, r)
    return r


def _negocio(a: dict, ex: dict) -> list[dict]:
    """A empresa ou a moeda por dentro. Informa, mas não mexe na nota: testado no passado, não melhorou as escolhas."""
    sym, out = a["sym"], []
    if a["tipo"] == "stock":
        k = E.de(sym)
        if k:
            em = E.ler().get("em_contas")
            f = f"SEC, contas oficiais do {k['trimestre']}"
            out.append(_i("Dá lucro?", ("+" if k["lucro"] > 0 else "−") + _grande(abs(k["lucro"])), k["lucro"] > 0, f"Lucro do {k['trimestre']}." if k["lucro"] > 0 else f"Teve prejuízo no {k['trimestre']}.", f, em))
            if k["cresce"] is not None:
                out.append(_i("Vendas", f"{T.pc(k['cresce'])} num ano", k["cresce"] > 0, f"Vendeu {_grande(k['vendas'])} no trimestre, comparado com o mesmo trimestre do ano anterior.", f, em))
            if k["margem"] is not None and k["margem_antes"] is not None:
                s = k["margem"] > k["margem_antes"]
                out.append(_i("Lucro em cada 100 $ de vendas", f"{T.num(k['margem'] * 100, 1)} $", s, f"Há um ano eram {T.num(k['margem_antes'] * 100, 1)} $: está a {'melhorar' if s else 'piorar'}.", f, em))
        g = ex.get("gestores") or {}
        if g.get("available"):
            n, v = g["buyers"], g["sellers"]
            out.append(_i("Quem manda está a comprar?", f"{n} {'comprou' if n == 1 else 'compraram'}" if n else "ninguém", True if n else None,
                          f"Compras de {_grande(g['buy_value'])} com o próprio dinheiro nos últimos {g['days']} dias." if n else f"{v} {'gestor vendeu' if v == 1 else 'gestores venderam'} nos últimos {g['days']} dias, o que é normal e pesa pouco." if v else f"Sem compras nem vendas nos últimos {g['days']} dias.", "SEC, formulário 4"))
    elif a["tipo"] == "crypto":
        m = E.ler()["moedas"].get(sym)
        if m:
            if m["valor"]:
                out.append(_i("Tamanho", _grande(m["valor"]), None, f"É a {m['lugar']}.ª maior criptomoeda. As maiores costumam cair menos." if m["lugar"] else "Valor de todas as moedas em circulação.", "CoinGecko"))
            if m["total"] and m["circulam"]:
                p = min(1, m["circulam"] / m["total"])
                out.append(_i("Moedas já emitidas", T.pc(p, 0, False), p > 0.75, "Quase todas já circulam: há pouco risco de aparecerem muitas novas à venda." if p > 0.75 else "Ainda faltam emitir muitas. Quando entram no mercado, empurram o preço para baixo.", "CoinGecko"))
            out.append(_i("Distância do recorde", T.pc(m["recorde"], 0), None, "Comparado com o preço mais alto de sempre. Estar longe não quer dizer que lá volte.", "CoinGecko"))
        f = ex.get("futuros") or {}
        if f.get("available"):
            x = f["funding_3d"]
            out.append(_i("Apostas com dinheiro emprestado", "muita gente a apostar na subida" if x > 0.0003 else "muita gente a apostar na queda" if x < -0.0001 else "equilibradas", None if -0.0001 <= x <= 0.0003 else x < 0,
                          "Quando quase todos apostam na subida, uma queda pequena obriga muitos a vender ao mesmo tempo." if x > 0.0003 else "Com tanta gente a apostar na queda, uma subida apanha-os de surpresa e acelera." if x < 0 and x < -0.0001 else "Não há excessos para nenhum dos lados.", f"futuros da {f['source']}"))
    return out


def ver(a: dict, agenda: list, setores: list | None = None, ex: dict | None = None) -> dict:
    """Lista completa das verificações de um ativo já analisado."""
    sym, cr = a["sym"], a["tipo"] == "crypto"
    c = D.serie(sym)
    px_em = D.META.get("precos_cripto" if cr else "precos_acoes")
    fp = "Binance" if cr else "Yahoo Finance"
    cd = {x["nome"]: x for x in a["condicoes"]}
    m = lambda t: t[:1].upper() + t[1:]  # noqa: E731
    p: list[dict] = []
    cf = (B.CONTEXTO.get("confere") or {}).get(sym)
    if cf and cf.get("ok") is not None:
        p.append(_i("Preço em duas fontes", f"{T.num(a['preco'])} e {T.num(cf['preco'])}", cf["ok"], "As duas dizem o mesmo." if cf["ok"] else "Não batem certo: por segurança, não aconselho a compra.", f"{fp} e {cf['fonte']}", cf["em"]))
    else:
        p.append(_i("Preço em duas fontes", "só uma", None, "Só confirmo na segunda fonte as que estão à frente na lista." if not cf else "A segunda fonte não respondeu agora. Confirma o preço na corretora antes de comprares.", fp, px_em))
    vd = D.velho(sym)
    p.append(_i("Idade do preço", "atual" if not vd else f"de {vd[8:10]}/{vd[5:7]}", not vd, "É o último preço que o mercado fez." if not vd else "Está atrasado: enquanto não chegar um novo, não aconselho a compra.", fp, px_em))
    mm = T.media(c, 50 if cr else 200)
    d1 = a["preco"] / mm - 1
    p.append(_i("Tendência", f"{T.pc(abs(d1), sinal=False)} {'acima' if d1 > 0 else 'abaixo'}", d1 > 0, f"Comparada com o preço médio dos últimos {50 if cr else 200} dias. Acima quer dizer que está a subir.", fp, px_em))
    if a["tipo"] != "etf":
        p.append(_i("Força face às outras", f"bate {round(a['forca'])}%", a["forca"] >= (50 if cr else 70), f"Quanto subiu {'em 30 dias' if cr else 'num ano'}, descontando a agitação, comparada com {'as outras moedas' if cr else 'as 400 ações mais negociadas'}.", fp, px_em))
    if not cr:
        x = next((v for k, v in cd.items() if k == "Preço em saldo"), None)
        if x:
            p.append(_i("Momento de entrada", "em saldo" if x["ok"] else "ainda caro", x["ok"], m(x["texto"]) + ".", fp, px_em))
    n = 365 if cr else 251
    mx = max(c[-n:])
    p.append(_i("Distância do máximo do ano", T.pc(a["preco"] / mx - 1) if a["preco"] < mx else "está no máximo", None, "Só para saberes onde está. Estar perto do máximo não é mau sinal nas mais fortes.", fp, px_em))
    p.append(_i("Oscilação normal", f"±{T.pc(a['atr'], sinal=False)} por dia", a["atr"] <= (0.07 if cr else 0.045), "É o que costuma mexer num dia. Os preços de venda e de saída são medidos com isto.", fp, px_em))
    rows = (D.VELAS.get(sym) or {}).get("rows") or []
    if len(rows) >= 20:
        v = sum(r[5] * (1 if cr else r[4]) for r in rows[-20:]) / 20
        p.append(_i("Facilidade em vender", _grande(v) + " por dia", v > 2e7, "Quanto dinheiro troca de mãos num dia normal. Muito quer dizer que vendes na hora e ao preço que vês.", fp, px_em))

    mu = []
    for x in (B.CONTEXTO.get("clima") or {}).get("motores") or []:
        e = x["cripto" if cr else "acoes"]
        if not e and x["id"] in (("amplitude", "mundo", "credito") if cr else ("btc", "amplitude_c", "fng", "digitais")):
            continue  # não diz respeito a este tipo de ativo
        mu.append(_i(x["nome"], x["valor"], None if not e else e > 0, x["texto"], FONTE.get(x["id"], "Yahoo Finance"), px_em))
    for t in a["temas"]:
        mu.append(_i(t["tema"], f"{t['fontes']} fontes", t["efeito"] > 0, m(t["texto"]) + ".", "notícias de 24 horas", Q.ESTADO.get("em")))
    if setores and a.get("setor"):
        k = next((i for i, s in enumerate(setores) if s["setor"] == a["setor"]), None)
        if k is not None:
            mu.append(_i("O setor dela", f"{T.pc(setores[k]['mes'])} num mês", setores[k]["mes"] > 0, f"{m(a['setor'])}: {k + 1}.º melhor de {len(setores)} setores este mês.", "Yahoo Finance", px_em))

    arts, fora = Q.do_ativo(sym)
    nt = a["noticias"]
    ev = nt["eventos"]
    no = [_i("Lidas sobre este ativo", str(len(arts) + sum(fora.values())), None, "Dos últimos 4 dias." + (f" As que contam vêm de {k} fontes diferentes." if (k := len({z.publisher for z in arts})) > 1 else ""), "Google Notícias, Bing e 22 fontes diretas", Q.ESTADO.get("em"))]
    if fora:
        no.append(_i("Postas de parte", str(sum(fora.values())), None, "Não contam: " + ", ".join(f"{k} ({v})" for k, v in sorted(fora.items(), key=lambda z: -z[1])[:4]) + "."))
    for e in ev:
        no.append(_i(m(e["frase"]), f"{e['fontes']} fonte{'s' if e['fontes'] != 1 else ''}", e["bom"], e["titulo"], e["fonte"], e["quando"]))
    no.append(_i("Más notícias graves", "sim" if a["noticias"].get("grave") else "nenhuma", not a["noticias"].get("grave"), "Processos, fraudes, falências, falhas de segurança ou previsões cortadas, confirmados por mais de uma fonte. Se houver, travam a compra."))

    da = []
    dr = B._dias_ate((B.CONTEXTO.get("resultados") or {}).get(sym))
    if a["tipo"] == "stock":
        da.append(_i("Próximos resultados", "sem data marcada" if dr is None or dr < 0 else "hoje" if dr == 0 else f"daqui a {dr} dias", None if dr is None or dr < 0 else dr > 7, "Nesse dia o preço pode saltar para qualquer lado. A menos de 8 dias, não aconselho comprar.", "Finnhub e Yahoo Finance"))
    for x in [z for z in agenda if z.get("peso", 0) >= 3 and not z.get("sym")][:2]:
        try:
            q = (date.fromisoformat(x["quando"][:10]) - date.today()).days
        except ValueError:
            continue
        da.append(_i(x["o_que"], "hoje" if q == 0 else "amanhã" if q == 1 else f"daqui a {q} dias", None, "Mexe com o mercado inteiro, para um lado ou para o outro.", "calendário económico"))
    g = [{"id": "preco", "nome": "Preço", "itens": p}, {"id": "mundo", "nome": "Mundo", "itens": mu}, {"id": "noticias", "nome": "Notícias", "itens": no}, {"id": "negocio", "nome": "Moeda" if cr else "Empresa", "itens": _negocio(a, ex or {})}, {"id": "datas", "nome": "Datas", "itens": da}]
    todos = [x for z in g for x in z["itens"]]
    return {"grupos": [z for z in g if z["itens"]], "n": len(todos), "ajudam": sum(x["ok"] is True for x in todos), "travam": sum(x["ok"] is False for x in todos), "lidas": len(arts) + sum(fora.values())}


def sistema(estado: dict, ia_: dict) -> dict:
    """A app a verificar-se a si própria: cada peça, se está bem e o que acontece se não estiver."""
    from datetime import datetime, timezone

    agora = datetime.now(timezone.utc)

    def idade(x: str | None) -> float | None:
        return (agora - datetime.fromisoformat(x)).total_seconds() / 60 if x else None
    aberta = estado.get("bolsa_aberta")
    pc_, pa, no = D.META.get("precos_cripto"), D.META.get("precos_acoes"), Q.ESTADO.get("em")
    ct = estado.get("contas") or Q.contas()
    vel = [s for s in D.UNIVERSO if s in D.FECHOS and D.velho(s)]
    falt = [s for s in D.UNIVERSO if len(D.FECHOS.get(s) or []) < 210]
    cf = {s: v for s, v in (B.CONTEXTO.get("confere") or {}).items() if time.time() - v["at"] < 3600}
    mal = [s for s, v in cf.items() if v["ok"] is False]
    conf = [s for s, v in cf.items() if v["ok"]]
    out = []

    def x(nome: str, ok: bool | None, texto: str, em: str | None = None):
        out.append({"nome": nome, "ok": ok, "texto": texto, "em": em})
    i = idade(pc_)
    x("Preços da cripto", i is not None and i < 10, f"{len(D.CRIPTO)} moedas, atualizadas a cada minuto.", pc_)
    i = idade(pa)
    x("Preços das ações", bool(pa) and len(vel) < 20 and (not aberta or i < 15), f"{len(D.UNIVERSO) - len(vel)} de {len(D.UNIVERSO)} ações com o último preço." + (" Atualizadas de 2 em 2 minutos." if aberta else " A bolsa está fechada.") + (" As atrasadas não podem ser compra." if vel else ""), pa)
    x("Histórico", len(falt) < 20, f"{len(D.UNIVERSO) - len(falt)} ações e {sum(len(D.FECHOS.get(s) or []) > 210 for s in D.CRIPTO)} moedas com história suficiente para analisar.", D.META.get("historico"))
    i = idade(no)
    x("Notícias", i is not None and i < 10 and ct["dia"] > 200, f"{T.num(ct['dia'], 0)} notícias de {T.num(ct['fontes'], 0)} fontes nas últimas 24 horas, sobre {ct['ativos']} ativos.", no)
    if conf or mal:
        x("Preço em duas fontes", not mal, f"Confirmado em {len(conf)} dos que estão à frente." + (f" Não bate certo em {', '.join(mal)}: não aconselho a compra." if mal else ""), max(v["em"] for v in cf.values()))
    else:
        x("Preço em duas fontes", None, "A segunda fonte ainda não respondeu. Confirma o preço na corretora antes de comprares.")
    x("Calendário económico", True if D.META.get("agenda") else None, f"{len(D.META.get('agenda') or [])} datas desta semana." if D.META.get("agenda") else "Sem resposta agora. Volto a tentar daqui a meia hora.")
    x("Decisão", (idade(estado.get("em")) or 99) < 10, f"{len(estado.get('lista') or [])} ativos comparados na última passagem.", estado.get("em"))
    x("Segunda opinião (IA)", True if ia_.get("ligada") else None, f"Ligada: {ia_.get('nome')}." if ia_.get("ligada") else "Desligada. É opcional: a análise não depende dela.")
    mau = [z for z in out if z["ok"] is False]
    return {"ok": not mau, "itens": out, "resumo": "Está tudo a funcionar." if not mau else f"{mau[0]['nome']}: a precisar de atenção." if len(mau) == 1 else f"{len(mau)} peças a precisar de atenção."}
