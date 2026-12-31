"""O cérebro da v2: a mesma sequência de perguntas para cada ação e cada criptomoeda, uma só decisão e uma só nota.

As regras vêm de testes ao passado (2012–2026 nas ações, 2018–2026 na cripto) e estão resumidas em provas.json:
- Cripto: só compensou comprar com a Bitcoin em subida (3 dos 4 sinais) e a moeda acima da média de 50 dias, preferindo as mais fortes.
  Quando nenhuma passa, escolhe-se na mesma a melhor do momento, marcada como arriscada, pela regra que a `escola` revê todas as semanas.
- Ações: compensou comprar as mais fortes do último ano quando fazem uma pausa curta, sem esperar por confirmação da bolsa.
- As notícias e as datas de resultados travam compras (prudência); não foram testadas no passado e por isso nunca forçam uma compra.

A nota segue a decisão: Escolha forte 93–98, Comprar 70–92, Esperar 40–69 (55 ou mais se só falta o preço), Evitar 5–39. Assim a nota mais alta é sempre a melhor compra.
"""
from __future__ import annotations

import json
import re
from datetime import date

from . import conselho
from . import dados as D
from . import escola
from . import leitura as L
from . import tec as T

PCT = json.loads((D.HERE / "percentagens.json").read_text(encoding="utf-8"))  # por agitação e por percentagem de venda
PROVAS = json.loads((D.HERE / "provas.json").read_text(encoding="utf-8"))
CUSTO = {"stock": 0.35, "etf": 0.35, "crypto": 0.20}  # % ida e volta
# dois planos de venda, os dois testados. O normal é o dos lucros pequenos: 4% nas ações e 5% na cripto, sem as ações mais agitadas.
# "alvo" e "limite" em vezes a oscilação normal de um dia; "pct" é um alvo fixo, que baixa para 3 oscilações nas mais calmas; "agita" é a oscilação máxima que se aceita.
PLANOS = {"certo": {"stock": {"pct": 0.04, "limite": 5, "dias": 30, "agita": 0.045}, "etf": {"alvo": 2, "teto": 0.04, "limite": 5, "dias": 40}, "crypto": {"pct": 0.05, "limite": None, "dias": 30}},
          "lucro": {"stock": {"alvo": 3, "limite": 5, "dias": 40}, "etf": {"alvo": 2, "limite": 5, "dias": 40}, "crypto": {"alvo": 3, "limite": None, "dias": 30}}}
_modo: dict = {}
PROVA_ETF = {"n": 5030, "pos": 76, "ret": 0.63, "d": 14.8}
LUGARES = {"stock": 5, "crypto": 3}
SETOR = {"Technology": "tecnologia", "Semiconductors": "chips", "Communications": "equipamento de comunicações", "Crypto": "empresas ligadas à cripto", "Marine": "transporte marítimo", "Household Durables": "eletrodomésticos"}
CONTEXTO: dict = {}  # preenchido por preparar()


def modo() -> str:
    p = str(D.pasta())
    if _modo.get("p") != p:
        g = D.ler("modo.json")  # as escolhas de antes da 2.7 não contam: o plano normal passou a ser o dos lucros pequenos
        _modo.update(p=p, m=g["modo"] if g.get("v") == 2 and g.get("modo") in PLANOS else "certo")
    return _modo["m"]


def muda_modo(m: str) -> None:
    if m in PLANOS:
        D.gravar("modo.json", {"modo": m, "v": 2})
        _modo.update(p=str(D.pasta()), m=m)


def plano(tp: str) -> dict:
    return PLANOS[modo()][tp]


def lucro_alvo(pl: dict, atr: float) -> float:
    """A que distância se vende, em fração do preço."""
    return min(pl["pct"], 3 * atr) if pl.get("pct") else min(pl["alvo"] * atr, pl.get("teto") or 9.0)


def parecidas(tp: str, atr: float, contra: bool = False) -> list[dict]:
    """O que aconteceu a compras iguais em ativos que mexem parecido, para cada percentagem de venda."""
    if tp == "etf":
        return []
    if contra:
        return PCT["contra"][escola.regra()]
    v = PCT["crypto" if tp == "crypto" else "stock"]
    return next((x for x in v if atr <= x["ate"]), v[-1])["linhas"]


def so_lucro(sym_ou_tipo: str) -> bool:
    """Na cripto, a regra dele é só vender com lucro: nem limite de perda nem prazo mandam vender, em nenhum ecrã."""
    return sym_ou_tipo == "crypto" or sym_ou_tipo in D.CRIPTO


ESPERA = PROVAS["nunca"]["crypto"]["rec"]  # o que aconteceu a essa regra desde meados de 2022, os anos mais difíceis


CONTRA_PCT = escola.ALVO  # quando nenhuma moeda passa na regra normal, compra-se a melhor do momento e vende-se a +3%


def contra_(lugar: int = 0) -> dict:
    """O que aconteceu, desde 2018, à regra que hoje escolhe a cripto do momento (a app troca-a quando outra passa a fazer melhor).
    A 2.ª e a 3.ª escolhas têm os seus próprios números: renderam menos do que a primeira."""
    r = PROVAS["contra"][escola.regra()]
    return {**r, **r["lugares"][min(lugar, len(r["lugares"]) - 1)]}


LUGAR = ("melhor cripto do momento", "segunda melhor cripto do momento", "terceira melhor cripto do momento")


def espera(contra: bool, lugar: int = 0) -> dict:
    return contra_(lugar) if contra else ESPERA


def escolhe_contra(lista: list[dict], antes: dict | None = None) -> list[dict]:
    """Ele quer ter sempre a melhor cripto do momento, com o mercado bom ou mau. Quando nenhuma passa na regra normal, escolhem-se as três melhores,
    por ordem, pela regra em vigor na `escola`: quem já tem a primeira passa à segunda. Ficam marcadas como arriscadas. No mesmo dia só mudam se uma sair das 6 da frente."""
    CONTEXTO["contra"] = None
    cr = [x for x in lista if x["tipo"] == "crypto"]
    if not cr or any(x["decisao"] == "comprar" for x in cr):
        return lista
    ordem = escola.ordem([x["sym"] for x in cr])
    hoje, rg = date.today().isoformat(), escola.regra()
    if antes and antes.get("dia") == hoje and antes.get("regra") == rg:
        fica = [s for s in antes.get("syms") or [] if s in ordem[:6]]
        ordem = [*fica, *[s for s in ordem if s not in fica]]
    bons, novas = [], {}
    for s in ordem:
        CONTEXTO["contra"] = {"syms": [*bons, s], "dia": hoje, "regra": rg}
        x = avaliar(s)
        if x and x["decisao"] == "comprar":  # preços velhos ou uma má notícia grave continuam a travar
            bons.append(s)
            novas[s] = x
            if len(bons) == len(PROVAS["contra"][rg]["lugares"]):
                break
    CONTEXTO["contra"] = {"syms": bons, "dia": hoje, "regra": rg} if bons else None
    return ordenar([novas.get(y["sym"], y) for y in lista]) if bons else lista


def prova(cl: str) -> dict:
    """Resultados do teste ao passado para a classe (stock ou crypto), no modo de venda escolhido."""
    return PROVAS["crypto" if cl == "crypto" else "stock"][modo()]


def setor_pt(x: str | None) -> str:
    from ..services.profiles import FINNHUB_PT, SECTORS

    return SETOR.get(x or "") or FINNHUB_PT.get(x or "") or SECTORS.get(x or "") or (x or "")


NOMES = {"AMD": "AMD", "MA": "Mastercard", "V": "Visa", "BRK.B": "Berkshire Hathaway", "IBM": "IBM", "TSM": "TSMC", "GOOG": "Alphabet", "GOOGL": "Alphabet", "META": "Meta", "OKTA": "Okta", "CG": "Carlyle", "CGON": "CG Oncology", "PBF": "PBF Energy", "AMZN": "Amazon", "DIS": "Disney", "BA": "Boeing", "NOK": "Nokia", "RACE": "Ferrari",
         "FER": "Ferrovial", "OKLO": "Oklo", "IONQ": "IonQ", "SJM": "J.M. Smucker", "TCOM": "Trip.com", "BCE": "Bell Canada", "DAVE": "Dave", "CHRW": "C.H. Robinson", "ESTC": "Elastic", "NYT": "The New York Times", "WTW": "Willis Towers Watson", "KO": "Coca-Cola", "HD": "Home Depot"}


def nome(sym: str) -> str:
    from ..services.etfs import name_of
    from ..services.local_ai import short_name

    if sym in D.CRIPTO:
        return D.CRIPTO[sym]
    if sym == "SPY":
        return "Bolsa americana (as 500 maiores)"
    if sym in D.ETFS:
        return name_of(sym) or sym
    if sym in NOMES:
        return NOMES[sym]
    u = D.UNIVERSO.get(sym) or (CONTEXTO.get("nomes") or {}).get(sym)
    return re.sub(r"^The |\s*-\s?[A-C]$|\s+(Incorporated|Ag|AG|Sa-Adr|-?Adr|(& )?Company)$", "", short_name(u["n"].split("-Cl")[0].split(" - Class")[0], sym).strip(" &,.-")) if u else sym


def preparar(clima: dict, temas: list[dict], noticias: dict[str, list], resultados: dict[str, str]) -> None:
    """Contas que comparam todos com todos (força relativa) e o contexto do mercado, uma vez por ciclo."""
    fa = T.percentis({s: T.forca_acao(D.serie(s)) for s in D.UNIVERSO})
    fc = T.percentis({s: T.forca_cripto(D.serie(s)) for s in D.CRIPTO})
    vol = {}
    for s in D.CRIPTO:
        rows = (D.VELAS.get(s) or {}).get("rows") or []
        if len(rows) >= 90:
            vol[s] = sum(r[5] for r in rows[-90:]) / 90
    ordem = sorted(vol, key=vol.get, reverse=True)
    CONTEXTO.update(clima=clima, temas=temas, noticias=noticias, resultados=resultados, forca={**fa, **fc}, volume=vol,
                    rank_vol={s: i + 1 for i, s in enumerate(ordem)}, voto_btc=T.voto(D.serie("BTC")) if len(D.serie("BTC")) >= 200 else None)
    conselho.preparar(CONTEXTO)


def _forca(sym: str) -> float:
    f = CONTEXTO.get("forca") or {}
    if sym in f:
        return f[sym]
    x = T.forca_acao(D.serie(sym))
    if x is None:
        return 0.0
    v = [T.forca_acao(D.serie(s)) for s in list(D.UNIVERSO)[:120]]
    v = [y for y in v if y is not None]
    return round(100 * sum(y < x for y in v) / max(1, len(v)), 1)


def _dias_ate(d: str | None) -> int | None:
    try:
        return (date.fromisoformat(d[:10]) - date.today()).days if d else None
    except ValueError:
        return None


def nota_compra(bruto: float) -> int:
    """De 70 a 92. As compras têm quase todas partes entre 45 e 85: a escala abre-se aí, para não darem todas a mesma nota."""
    return round(70 + 22 * max(0.0, min(1.0, (bruto - 45) / 40)))


def avaliar(sym: str, nt: dict | None = None, c: list[float] | None = None) -> dict | None:
    """Decisão, nota, condições (cumpridas ou não), preço que muda a decisão e plano. `c`: outros fechos, para perguntar "e se o preço fosse este?"."""
    c = c or D.serie(sym)
    if len(c) < 210:
        return None
    tp = D.tipo(sym)
    cr = tp == "crypto"
    cl = CONTEXTO.get("clima") or {}
    nt = nt if nt is not None else L.ler(sym, (CONTEXTO.get("noticias") or {}).get(sym) or [])
    p = c[-1]
    m50, m200 = T.media(c, 50), T.media(c, 200)
    r2, f = T.rsi2(c), _forca(sym)
    vix = cl.get("vix") or 0
    rows = (D.VELAS.get(sym) or {}).get("rows")
    atr = T.atr_pct(rows) if rows else None
    atr_ok = atr is not None
    atr = atr or T.atr_fechos(c) or 0.03
    conds, trava, gat, pan = [], None, None, False
    # quem já é compra hoje só deixa de o ser com uma mudança a sério: evita que a app mude de opinião a cada minuto
    ja = (CONTEXTO.get("compras") or {}).get(sym) == date.today().isoformat()
    lim_r, lim_f = (25, 60) if ja else (10, 70)
    lim_c = 40 if ja else 50

    def cond(ok: bool, nome_: str, txt: str):
        conds.append({"ok": bool(ok), "nome": nome_, "texto": txt})

    vd = D.velho(sym)
    if vd:  # nunca aconselhar uma compra com preços antigos
        cond(False, "Preços atualizados", f"o último preço que tenho é de {vd[8:10]}/{vd[5:7]}; estou a tentar ir buscar os novos")
    salto = T.ret(c, 1)
    if not cr and salto is not None and abs(salto) > 0.35:  # divisão de ações ou erro da fonte: não decidir em cima disto
        cond(False, "Preço confirmado", f"mexeu {T.pc(salto)} num só dia; pode ser uma divisão de ações ou um erro da fonte")
    cf = (CONTEXTO.get("confere") or {}).get(sym)
    if cf and cf.get("ok") is False:
        cond(False, "Preço confirmado", f"a segunda fonte ({cf['fonte']}) diz {T.num(cf['preco'])}, uma diferença de {T.pc(abs(cf['dif']), sinal=False)}")
    if cr:
        vb = CONTEXTO.get("voto_btc") or {"n": 0, "favor": False, "limiar": None}
        rk = (CONTEXTO.get("rank_vol") or {}).get(sym, 99)
        cond(vb["favor"], "Bitcoin em subida", f"{vb['n']} de 4 sinais de subida" + ("" if vb["favor"] or not vb["limiar"] else f"; precisa de fechar o dia acima de {T.num(vb['limiar'], 0)} dólares"))
        l50 = T.limiar_media(c, 50)
        cond(p > m50, "A própria moeda em subida", f"está {T.pc(abs(p / m50 - 1), sinal=False)} {'acima' if p > m50 else 'abaixo'} da média de 50 dias ({T.num(m50)})")
        cond(f >= lim_c, "Mais forte do que as outras", f"bate {round(f)}% das moedas nos últimos 30 dias, já a contar com a agitação")
        cond(rk <= 12, "Fácil de comprar e vender", f"{rk}.ª em dinheiro negociado entre as {len(D.CRIPTO)} moedas com USDC")
        compra = all(x["ok"] for x in conds)
        evita = not compra and p < m50 and not vb["favor"]
        if not compra:
            if not vb["favor"] and vb["limiar"]:
                gat = {"sym": "BTC", "acima": True, "preco": vb["limiar"], "texto": f"a Bitcoin fechar um dia acima de {T.num(vb['limiar'], 0)} dólares (agora {T.num(D.preco('BTC'), 0)})"
                       + (f" e {sym} acima de {T.num(l50)}" if p <= m50 and sym != "BTC" else "")}
            elif p <= m50:
                gat = {"sym": sym, "acima": True, "preco": l50, "texto": f"{sym} fechar um dia acima de {T.num(l50)} dólares (agora {T.num(p)})"}
            elif f < lim_c:
                gat = {"sym": sym, "acima": None, "preco": None, "texto": f"{sym} passar a ser das moedas mais fortes; neste momento há melhores"}
    else:
        pan = vix > 30 and r2 < 5 and p > m200
        alvo_r, aberta = _proxima(c)
        cond(p > m200, "Tendência de fundo a subir", f"está {T.pc(abs(p / m200 - 1), sinal=False)} {'acima' if p > m200 else 'abaixo'} da média de 200 dias ({T.num(m200)})")
        if tp == "stock":
            cond(f >= lim_f or pan, "Das mais fortes do último ano", f"bate {round(f)}% das ações no último ano, já a contar com a agitação")
        cond(r2 < lim_r, "Preço em saldo", "caiu nos últimos dias, uma pausa curta dentro da subida" if r2 < lim_r else
             f"ainda não fez uma pausa: seria preciso recuar até {T.num(alvo_r)} dólares" if alvo_r else "ainda não fez uma pausa")
        dr = _dias_ate((CONTEXTO.get("resultados") or {}).get(sym))
        if tp == "stock":
            cond(dr is None or dr > 7 or dr < 0, "Sem resultados à porta", "não há resultados marcados para os próximos 7 dias" if dr is None or dr > 7 or dr < 0 else
                 f"apresenta resultados {'hoje' if dr == 0 else 'amanhã' if dr == 1 else f'daqui a {dr} dias'}: pode saltar para qualquer lado")
        calma = plano(tp).get("agita")
        if calma:
            # sem velas, a oscilação é estimada pelos fechos e fica quase sempre abaixo da verdadeira: perto do limite, não se arrisca
            medir = not atr_ok and 0.75 * calma < atr <= calma
            cond(atr <= calma and not medir, "Sem saltos grandes", "ainda estou a medir quanto mexe por dia; volta a ver daqui a uns minutos" if medir else f"num dia normal mexe {T.pc(atr, sinal=False)}" + ("" if atr <= calma else f", mais do que os {T.pc(calma, sinal=False)} que aceito. Para um lucro pequeno, arriscava-se demasiado"))
        compra = all(x["ok"] for x in conds)
        evita = p <= m200
        if not compra:
            if p <= m200:
                gat = {"sym": sym, "acima": True, "preco": T.limiar_media(c, 200), "texto": f"voltar a fechar acima de {T.num(T.limiar_media(c, 200))} dólares, a média de 200 dias"}
            elif tp == "stock" and f < lim_f and not pan:
                gat = {"sym": sym, "acima": None, "preco": None, "texto": "passar a ser das 30% mais fortes da bolsa; neste momento há melhores"}
            elif r2 >= lim_r and alvo_r:
                gat = {"sym": sym, "acima": False, "preco": alvo_r, "texto": f"o preço recuar até {T.num(alvo_r)} dólares ({T.pc(alvo_r / p - 1)}), para entrar em saldo"}
            else:
                gat = {"sym": sym, "acima": None, "preco": None, "texto": "passar a mexer menos de dia para dia" if calma and atr > calma else "passar a apresentação de resultados"}
    if any(x["nome"] == "Preço confirmado" for x in conds):
        gat = {"sym": sym, "acima": None, "preco": None, "texto": "as duas fontes de preço voltarem a dizer o mesmo"}
    if vd and not compra:
        gat = {"sym": sym, "acima": None, "preco": None, "texto": "chegarem os preços novos e continuar tudo certo"}
    lugares = (CONTEXTO.get("contra") or {}).get("syms") or []
    lugar = lugares.index(sym) if sym in lugares else 0
    contra = cr and not compra and sym in lugares and not any(x["nome"].startswith("Preço") for x in conds)
    if contra:
        compra, evita, gat = True, False, None
    if nt.get("grave"):
        trava = nt["grave"]
        cond(False, "Sem más notícias graves", f"{nome(sym)} {trava['frase']} ({trava['fontes']} fontes)")
        if compra:
            compra, contra, gat = False, False, {"sym": sym, "acima": None, "preco": None, "texto": "a notícia ficar esclarecida e o preço parar de cair"}
    elif nt["n"]:
        cond(True, "Sem más notícias graves", f"li {nt['n']} notícia{'s' if nt['n'] > 1 else ''} dos últimos 4 dias" + (f", de {nt['fontes']} fontes" if nt.get("fontes", 0) > 1 else ""))
    dec = "comprar" if compra else "evitar" if evita else "esperar"
    # só lhe falta o preço: não é preciso ficar a olhar, deixa-se uma ordem de compra à espera nesse preço
    ordem = None
    if tp == "stock" and dec == "esperar" and gat and gat.get("preco") and gat["preco"] <= p and [x["nome"] for x in conds if not x["ok"]] == ["Preço em saldo"]:
        fh = (D.META.get("fora") or {}).get(sym)  # com preço de fora de horas, a distância conta-se a partir dele
        ch = executa((1 - gat["preco"] / (fh["preco"] if fh else p)) / atr)
        if ch >= 15:  # mais longe do que isso, a ordem quase nunca compra: é só esperar
            ordem = {"preco": gat["preco"], "pct": gat["preco"] / p - 1, "chance": ch, "aberta": aberta, "dia": D.proxima_sessao(), "alvo": None, "limite": None}

    # o conselho dos especialistas: a probabilidade de esta compra dar lucro. Quando passa o limiar é uma escolha forte: passa à frente e vende-se a +3%
    regra, forte, pc_ = False, False, None
    if tp == "stock":
        regra = p > m200 and r2 < 10 and f >= 70 and (T.atr_fechos(c) or 1) <= 0.045
        if compra and not pan:
            pc_ = conselho.prob("stock", conselho.olhar(sym, c, CONTEXTO, nt, _temas_do({"tipo": tp, "setor_id": (D.UNIVERSO.get(sym) or {}).get("s")}))[1])
            forte = conselho.forte(pc_)

    # nota: partes de 0 a 100, com o mesmo peso para ações e cripto
    vento = (cl.get("cripto" if cr else "acoes") or {}).get("nota", 50)
    dist = (p / (m50 if cr else m200) - 1) / (0.25 if cr else 0.30)
    tend = max(0, min(100, 50 + 50 * dist)) if dist > 0 else max(0, 40 + 60 * dist)
    mom = max(0, min(100, 100 - r2)) if not cr else max(0, min(100, 50 + (p / max(c[-21:-1]) - 1) * 400))
    partes = [("Força face às outras", f, 0.35, "quanto subiu face às outras, descontando a agitação"), ("Tendência", tend, 0.20, "se o preço está acima ou abaixo da média longa"),
              ("Momento de entrada", mom, 0.20, "se o preço de hoje é bom para entrar"), ("Mercado global", vento, 0.15, "o vento a favor ou contra"),
              ("Notícias", 50 + 50 * nt["tom"], 0.10, "o tom das notícias dos últimos dias")]
    bruto = sum(v * w for _, v, w, _ in partes)
    lo, hi = {"comprar": (70, 92), "esperar": (40, 69), "evitar": (5, 39)}[dec]
    if contra:
        lo, hi = 74 - 2 * lugar, 75 - 2 * lugar  # por ordem de escolha, e abaixo de qualquer compra que passe em tudo com folga
    pl = plano(tp)
    alvo = p * (1 + (min(CONTRA_PCT, 3 * atr) if contra else min(conselho.ALVO["stock"], 3 * atr) if forte and modo() == "certo" else lucro_alvo(pl, atr)))
    limite = m50 if cr else p * (1 - pl["limite"] * atr)
    if cr and limite >= p:
        limite = p * (1 - 2.5 * atr)
    pv = PROVA_ETF if tp == "etf" else prova(tp)["fear" if pan else "sig"]
    if contra:
        pv = contra_(lugar)
    pare = parecidas(tp, atr) if not contra and modo() == "certo" and not pan else []
    if pare:  # só com as que mexem parecido: o mesmo número em todos os ecrãs
        z = min(pare, key=lambda o: abs(o["alvo"] - (alvo / p - 1)))
        pv = {"n": z["n"], "pos": z["ganhou"], "ret": z["media"], "d": z["dias"]}
    if pc_ is not None and modo() == "certo":  # o mesmo número em todos os ecrãs: o que aconteceu às compras a que o conselho dava uma probabilidade parecida
        z, fo = conselho.linha(pc_), conselho.FORTE
        pv = {"n": fo["n"], "pos": fo["pos"], "ret": fo["ret"], "d": fo["mediana"]} if forte else {"n": z["n"], "pos": z["acerto4"], "ret": z["media4"], "d": z["d4"]}
    # entre as que esperam, a força já não separa boas de más (testado); o que conta é estar perto de poder entrar
    nota = 55 + round(14 * ordem["chance"] / 82) if ordem else nota_compra(bruto) if dec == "comprar" and not contra else round(lo + (54 - lo if dec == "esperar" else hi - lo) * bruto / 100)
    if forte:  # sempre acima de qualquer compra normal
        nota = min(98, 93 + round(5 * (pc_ - conselho.FORTE["limiar"]) / 0.09))
    if ordem:  # as contas da ordem fazem-se com o preço dela, não com o de agora
        ordem["alvo"], ordem["limite"] = ordem["preco"] * alvo / p, ordem["preco"] * limite / p
    return {"sym": sym, "nome": nome(sym), "tipo": tp, "decisao": dec, "contra": contra, "forte": forte, "acerto": round(pv["pos"]) if pc_ is not None and modo() == "certo" else None, "regra": regra, "escolha": {"id": escola.regra(), "curta": escola.REGRAS[escola.regra()]["curta"], "lugar": lugar + 1, "titulo": LUGAR[lugar], "porque": escola.porque(sym, lugar), "trinta": pv["dias30"], "presas": 100 - pv["dias180"]} if contra else None, "nota": nota, "ordem": ordem, "bruto": round(bruto, 1),
            "preco": p, "dia": T.ret(c, 1), "semana": T.ret(c, 5 if not cr else 7), "mes": T.ret(c, 21 if not cr else 30), "ano": T.ret(c, 251 if not cr else 365),
            "atr": round(atr, 5), "atr_certo": atr_ok, "condicoes": conds, "gatilho": gat, "panico": pan, "forca": f, "setor": setor_pt((D.UNIVERSO.get(sym) or {}).get("s")) if tp == "stock" else None,
            "setor_id": (D.UNIVERSO.get(sym) or {}).get("s"), "partes": [{"nome": a, "valor": round(v), "peso": round(w * 100), "texto": t} for a, v, w, t in partes],
            "plano": {"entrada": p, "alvo": alvo, "alvo_pct": alvo / p - 1, "limite": limite, "limite_pct": limite / p - 1, "dias": pl["dias"],
                      "ate": D.sessoes(D.FECHOS[sym][-1][0], pl["dias"], cr), "custo": CUSTO[tp], "movel": cr, "so_lucro": cr,
                      "duracao": round(pv["d"] * (1 if cr else 1.4)), "modo": modo()},
            "prova": {"n": round(pv["n"]), "ganhou": round(pv["pos"]), "media": pv["ret"], "dias": pv["d"]},
            "tom": nt["tom"], "n_noticias": nt["n"], "fora": (D.META.get("fora") or {}).get(sym), "faisca": [r[1] for r in D.FECHOS[sym][-40:]]}


def _temas_do(a: dict) -> list[dict]:
    """Que temas do mundo tocam neste ativo, e de que lado."""
    out = []
    for t in CONTEXTO.get("temas") or []:
        if a["tipo"] == "crypto":
            e = t["cripto"]
        else:
            e = 1 if a["setor_id"] in t["ganham"] else -1 if a["setor_id"] in t["perdem"] else t["acoes"] if t["id"] in ("fed", "yields", "inflation", "trade", "geo", "china") else 0
        if e:
            out.append({"id": t["id"], "tema": t["tema"], "texto": t["texto"], "efeito": e, "depois": t["depois"], "fontes": t["fontes"], "noticias": t["noticias"][:2],
                        "direto": a["setor_id"] in t["ganham"] + t["perdem"] or (a["tipo"] == "crypto" and t["id"] in ("crypto", "dollar", "fed"))})
    out.sort(key=lambda x: not x["direto"])
    return out[:5]


def analise(sym: str, arts: list | None = None, outros: list[dict] | None = None) -> dict | None:
    """Análise completa em português simples: porquê esta, porquê agora, o mundo, as notícias, o que pode correr mal e o plano."""
    nt = L.ler(sym, arts if arts is not None else (CONTEXTO.get("noticias") or {}).get(sym) or [])
    a = avaliar(sym, nt)
    if not a:
        return None
    cr, n, dec = a["tipo"] == "crypto", a["nome"], a["decisao"]
    cl = (CONTEXTO.get("clima") or {}).get("cripto" if cr else "acoes") or {}
    pl, pv = a["plano"], a["prova"]
    tms = _temas_do(a)
    coisa = "moeda" if cr else "ETF" if a["tipo"] == "etf" else "ação"
    falta = [c for c in a["condicoes"] if not c["ok"]]
    num1 = bool(outros) and outros[0]["sym"] == sym

    a["conselho"] = conselho.reunir(sym, D.serie(sym), CONTEXTO, nt, tms, a["acerto"], a["forte"]) if a["tipo"] != "etf" else None

    # 1. veredicto numa frase
    if dec == "comprar":
        ver = f"Compra {n} a {T.num(a['preco'])} dólares e vende tudo a {T.num(pl['alvo'])}, com {T.pc(pl['alvo_pct'])} de lucro."
    elif a.get("ordem"):
        o = a["ordem"]
        ver = f"{n}: não compres ao preço de agora. Deixa uma ordem de compra a {T.num(o['preco'])} dólares e, se comprar, vende tudo a {T.num(o['alvo'])}, com {T.pc(pl['alvo_pct'])} de lucro."
    elif dec == "esperar":
        ver = f"{n}: ainda não. Passa a compra se {a['gatilho']['texto']}." if a["gatilho"] else f"{n}: ainda não."
    else:
        ver = f"Fica de fora {'da' if sym == 'BTC' else 'de'} {n} por agora." + (f" Só volta a interessar se {a['gatilho']['texto']}." if a["gatilho"] else "")

    # 2. porquê
    pq = []
    if dec == "comprar":
        if a["contra"]:
            vb = CONTEXTO.get("voto_btc") or {"n": 0}
            pq.append(f"É a {a['escolha']['titulo']}: {a['escolha']['porque']}. É uma compra arriscada, porque " +
                      (f"a Bitcoin só tem {vb['n']} de 4 sinais de subida." if not vb.get("favor") else "nenhuma moeda passa hoje em todas as condições."))
            pq.append("Por isso peço pouco: vende-se tudo com um lucro pequeno, sem esperar por mais.")
        elif cr:
            pq.append(f"A Bitcoin está em subida e {n if sym != 'BTC' else 'ela própria'} está entre as moedas mais fortes: bate {round(a['forca'])}% das outras nos últimos 30 dias, já a descontar a agitação."
                      if sym != "BTC" else f"A Bitcoin está em subida em quase todos os prazos e bate {round(a['forca'])}% das outras moedas nos últimos 30 dias.")
        elif a["tipo"] == "etf":
            pq.append(f"{n} está em subida de fundo e fez uma pausa nos últimos dias. É um conjunto de muitas empresas, por isso mexe menos do que uma ação sozinha.")
        else:
            pq.append(f"{n} é das ações mais fortes do último ano ({T.pc(a['ano'])}) e bate {round(a['forca'])}% das 400 mais negociadas, já a descontar a agitação." if not a["panico"] else
                      f"Há pânico na bolsa e {n} caiu com o resto, mas continua em subida de fundo. Comprar boas empresas em dias de pânico foi, no passado, o que correu melhor.")
        if a["forte"]:
            fo = conselho.FORTE
            pq.insert(0, f"É uma escolha forte: o conselho dos especialistas dá-lhe {a['acerto']}% de hipóteses. Só há dias destes perto de {fo['porano']} vezes por ano.")
        if not cr:
            pq.append(f"Está em saldo: {'caiu ' + T.pc(-a['semana'], sinal=False) + ' numa semana' if (a['semana'] or 0) < -0.002 else 'recuou nos últimos dias'} sem perder a subida de fundo. Foi nestas pausas que comprar compensou mais.")
        if num1:
            pq.append(f"Entre {'as ' + str(len(D.CRIPTO)) + ' moedas com USDC na Revolut X' if cr else 'as mais de 400 ações e ETF'} que a app compara, é a que tem hoje a nota mais alta.")
    else:
        for c in falta[:3]:
            pq.append(f"{c['nome']}: ainda não. {n} {c['texto']}." if not c["nome"].startswith(("Bitcoin", "Sem más", "Preço")) else f"{c['nome']}: ainda não. {c['texto'][:1].upper() + c['texto'][1:]}.")
        bons = [c["nome"][:1].lower() + c["nome"][1:] if not c["nome"].startswith("Bitcoin") else c["nome"] for c in a["condicoes"] if c["ok"]]
        if bons:
            pq.append("O que já está bem: " + ", ".join(bons[:3]) + ".")

    # 3. o mundo
    mundo = {"a favor": f"O mercado {'da cripto' if cr else 'de ações'} está com vento a favor.", "contra": f"O mercado {'da cripto' if cr else 'de ações'} está com vento contra.",
             "misto": f"O mercado {'da cripto' if cr else 'de ações'} está indeciso."}.get(cl.get("vento"), "")
    bom = [t for t in tms if t["efeito"] > 0]
    mau = [t for t in tms if t["efeito"] < 0]
    if bom:
        mundo += f" A ajudar: {bom[0]['texto']}."
    if mau:
        mundo += f" A atrapalhar: {mau[0]['texto']}."

    # 4. notícias
    ev = nt["eventos"]
    if ev:
        e = ev[0]
        news = f"{n} {e['frase']}, segundo {e['fonte']}" + (f" e mais {e['fontes'] - 1} fonte{'s' if e['fontes'] > 2 else ''}" if e["fontes"] > 1 else ", por agora a única fonte") + "."
        op = next((x for x in ev[1:] if x["bom"] != e["bom"]), None)
        if op:
            news += f" Em sentido contrário, {op['frase']}."
        jp = L.ja_no_preco(sym, nt)
        news += f" {jp}" if jp else ""
    elif nt["n"]:
        news = (f"Há {nt['n']} notícias dos últimos quatro dias, mas nenhuma com um acontecimento que mude o valor da {coisa}: são comentários." if nt["n"] > 1 else f"Só encontrei uma notícia dos últimos quatro dias, e não muda o valor da {coisa}.")
    else:
        news = "Não encontrei notícias dos últimos quatro dias. Isto não é bom nem mau: a decisão assenta no preço e no mercado."

    # 5. o que pode correr mal
    ag = prova("crypto")["against"]
    riscos = [(f"Em 100 compras iguais no passado, cerca de {100 - pv['ganhou']} não chegaram ao preço de venda no primeiro mês. Como só vendes com lucro, o dinheiro fica preso até lá chegar." if cr else
               f"Em 100 compras iguais no passado, cerca de {100 - pv['ganhou']} deram prejuízo. Esta pode ser uma delas.")] if dec == "comprar" else []
    if dec != "comprar" and cr and falta and falta[0]["nome"].startswith("Bitcoin"):
        riscos.append(f"Comprar moedas com a Bitcoin em queda perdeu dinheiro no passado: em média {T.pc(ag['ret'] / 100)} por compra, em {T.num(ag['n'], 0)} casos.")
    if dec == "comprar" and cr:
        e_ = espera(a["contra"], a["escolha"]["lugar"] - 1 if a["contra"] else 0)
        riscos.append(f"{100 - e_['dias180']} em 100 ficaram presas mais de seis meses. " + (f"Nessa altura perdiam {abs(e_['presas'])}% em média." if a["contra"] else f"As que nunca chegaram ao preço de venda perdem hoje {abs(e_['presas'])}% em média."))
        if a["contra"]:
            k = contra_()["carteira"]
            riscos.insert(0, f"Comprar sempre assim, dividido por {k['partes']} moedas e a vender só com lucro, {'rendeu' if k['ano'] > 0 else 'perdeu'} perto de {abs(k['ano'])}% por ano desde abril de 2022, com uma queda de {abs(k['queda'])}% pelo caminho." + (" Tudo numa só correu pior." if k["uma"] < k["ano"] else ""))
    elif a["forte"]:
        fo = conselho.FORTE
        riscos.append(f"Acerta muito, mas quando falha, falha a sério: perdeu {T.num(abs(fo['perda']), 0)}% em média. Uma perda dessas apaga o ganho de cinco compras certas. Por isso não ponhas tudo numa só.")
    elif dec == "comprar" and -pl["limite_pct"] > 1.5 * pl["alvo_pct"]:
        k = round(-(pl["limite_pct"] - pl["custo"] / 100) / (pl["alvo_pct"] - pl["custo"] / 100))
        riscos.append(f"O lucro é pequeno de propósito, para acertar mais vezes. Em troca, uma venda no limite apaga o ganho de {k} que corram bem.")
    if cr:
        riscos.append("Se a Bitcoin cair mais, esta moeda costuma ir atrás." if a["contra"] and sym != "BTC" else "Se a Bitcoin virar, esta moeda cai com ela, e normalmente mais depressa." if sym != "BTC" else "A Bitcoin já caiu mais de 75% duas vezes desde 2017. Por isso não ponhas tudo numa só compra.")
    if not cr and dec == "esperar" and any(c["nome"] == "Preço em saldo" for c in falta):
        riscos.append("Comprar já, sem esperar pela pausa, rendeu menos nos testes: entra-se caro.")
    if not cr and dec == "evitar":
        riscos.append("Está abaixo da média de 200 dias: comprar aqui é apostar contra a tendência.")
    dr = _dias_ate((CONTEXTO.get("resultados") or {}).get(sym))
    if dr is not None and 0 <= dr <= pl["dias"] * 1.4:
        riscos.append(f"Apresenta resultados {'hoje' if dr == 0 else 'amanhã' if dr == 1 else f'daqui a {dr} dias'}, ainda antes do fim do prazo. Nesse dia o preço pode saltar para qualquer lado.")
    if mau and mau[0]["depois"]:
        riscos.append(mau[0]["depois"])
    neg = next((x for x in ev if not x["bom"]), None)
    if neg:
        riscos.append(f"{n} {neg['frase']} ({neg['fonte']}).")
    if a["atr"] > (0.07 if cr else 0.045):
        riscos.append(f"Mexe muito: num dia normal oscila {T.pc(a['atr'], sinal=False)}. É normal vê-la no vermelho antes de chegar ao alvo.")
    if not cr and a["tipo"] == "stock" and (a["ano"] or 0) > 1.5:
        riscos.append(f"Já subiu {T.pc(a['ano'], 0, False)} num ano. Quem subiu muito também cai muito quando o mercado muda de ideias.")

    # 6. o que muda a decisão
    if a["contra"]:
        muda = ["Outra moeda passar para a frente: a partir daí a escolha do dia é essa. Quem já tem esta espera pelo preço de venda.", "Uma moeda passar em todas as condições: essa fica à frente, com menos risco.", "Sair uma má notícia grave confirmada por mais do que uma fonte."]
    elif dec == "comprar":
        muda = ([f"A Bitcoin ou {n} perderem a tendência de subida. {n} perde-a se fechar um dia abaixo de {T.num(pl['limite'])}: aí deixa de ser compra, e quem já tem espera pelo preço de venda."] if cr else
                [f"O preço descer até {T.num(pl['limite'])}: aí a ideia falhou e vende-se.", "O preço subir já hoje: deixa de estar em saldo e a oportunidade passa para outra."]) + ["Sair uma má notícia grave confirmada por mais do que uma fonte."]
    else:
        muda = [f"Passa a Comprar se {a['gatilho']['texto']}."] if a["gatilho"] else []
        if a.get("ordem"):
            muda.append("Se subir em vez de recuar, a ordem não compra e não perdes nada. No dia seguinte o preço da ordem é outro: vê o novo aqui.")

    # 7. porque não as outras
    alt = []
    for o in [x for x in (outros or []) if x["sym"] != sym and x["tipo"] in (("crypto",) if cr else ("stock", "etf"))][:3]:
        if o["decisao"] == "comprar":
            alt.append({"sym": o["sym"], "nome": o["nome"], "nota": o["nota"], "decisao": "comprar", "texto": f"{'Também é' if dec == 'comprar' else 'Já é'} compra, com {'nota mais baixa' if o['nota'] < a['nota'] else 'a mesma nota' if o['nota'] == a['nota'] else 'nota mais alta'}: " + _pior(a, o)})
        elif o.get("ordem"):
            alt.append({"sym": o["sym"], "nome": o["nome"], "nota": o["nota"], "texto": f"Só lhe falta o preço: deixa-se uma ordem de compra a {T.num(o['ordem']['preco'])} dólares."})
        else:
            f0 = next((c for c in o["condicoes"] if not c["ok"]), None)
            alt.append({"sym": o["sym"], "nome": o["nome"], "nota": o["nota"], "texto": f"Ainda não: falta “{f0['nome']}”." if f0 else "Ainda não."})

    passado = (f"Desde 2018, a app encontrou {T.num(pv['n'], 0)} situações com esta mesma regra em moedas que mexem parecido. {pv['ganhou']} em cada 100 chegaram ao preço de venda no primeiro mês, e metade em {round(pv['dias'])} dias ou menos. Desde 2022, {ESPERA['dias180']} em 100 tinham lá chegado ao fim de seis meses. As que nunca chegaram estão a perder {abs(ESPERA['presas'])}% em média: é esse o risco de não vender a perder.") if cr else (f"Desde 2007, a app encontrou {T.num(pv['n'], 0)} situações com esta mesma regra{' em ações que mexem parecido' if pl['modo'] == 'certo' and a['tipo'] != 'etf' and not a['panico'] else ''}. {pv['ganhou']} em cada 100 acabaram com lucro, a média foi {T.pc(pv['media'] / 100, 1)} por compra e "
               f"cada uma demorou perto de {pl['duracao']} dias.")
    if a["acerto"] is not None and not a["forte"] and pl["modo"] == "certo":
        passado = (f"De 2011 a 2026 houve {T.num(pv['n'], 0)} compras a que o conselho dava uma probabilidade parecida com esta. {pv['ganhou']} em cada 100 acabaram com lucro, metade em {round(pv['dias'])} dias de bolsa ou menos, e a média foi {T.pc(pv['media'] / 100, 1)} por compra.")
    if a["forte"]:
        fo = conselho.FORTE
        passado = passado if pl["modo"] != "certo" else (f"De 2011 a 2026 houve {fo['n']} dias com uma escolha forte. {fo['pos']} em cada 100 deram lucro, metade em {fo['mediana']} dias ou menos, e a média foi de {T.pc(fo['ret'] / 100, 1)} por compra, já a contar com as que falharam. "
                   "Cada ano foi avaliado só com o que se sabia até aí.")
    if a["contra"]:
        lg = a["escolha"]["lugar"]
        pc_ = contra_(lg - 1)
        passado = (f"Desde 2018, com a Bitcoin sem força, testei {T.num(pv['n'], 0)} dias a comprar {a['escolha']['curta'] if lg == 1 else f'a {lg}.ª escolha desta regra'}. {pc_['dias7']} em cada 100 subiram 3% em sete dias, {pc_['dias30']} num mês e {pc_['dias180']} em seis meses. "
                   f"Mas o resultado médio ao fim de um mês foi de {T.pc(pc_['ret'] / 100, 1)} por compra: acerta-se muitas vezes, e as poucas que falham caem muito. O teste inclui moedas que quase desapareceram, como a Luna.")
    if a["tipo"] == "stock" and not a["panico"] and not a["forte"]:
        b = prova("stock")["base"]
        s_ = prova("stock")["sig"]
        passado += f" Em todas as ações juntas, a regra deu {round(s_['pos'])} em 100 e {T.pc(s_['ret'] / 100, 1)} por compra; comprar ao acaso, com o mesmo plano, deu {round(b['pos'])} em 100 e {T.pc(b['ret'] / 100, 1)}. A regra ajuda, mas a vantagem é pequena."
    regra_saida = (f"Vende tudo a {T.num(pl['alvo'])} ({T.pc(pl['alvo_pct'])}). Se cair antes disso, esperas: a tua regra na cripto é só vender com lucro. Se um dia fechar abaixo de {T.num(pl['limite'])}, a subida acabou: não compres mais desta." if cr else
                   f"Vende tudo a {T.num(pl['alvo'])} ({T.pc(pl['alvo_pct'])}). Se descer até {T.num(pl['limite'])} ({T.pc(pl['limite_pct'])}), sai: a ideia falhou. Prazo máximo: {pl['dias']} dias de bolsa.")
    if a["contra"]:
        regra_saida = f"Vende tudo a {T.num(pl['alvo'])} ({T.pc(pl['alvo_pct'])}). Se cair antes disso, esperas: a tua regra na cripto é só vender com lucro. Não reforces enquanto estiver a perder."
    if dec == "comprar":
        abre = pq[0]
    elif falta and falta[0]["nome"] == "Preços atualizados":
        abre = f"Não aconselho compras com preços antigos: {falta[0]['texto']}."
    elif falta and falta[0]["nome"] == "Preço confirmado":
        abre = f"Não aconselho sem ter a certeza do preço: {falta[0]['texto']}."
    elif falta and falta[0]["nome"].startswith("Bitcoin"):
        vb = CONTEXTO.get("voto_btc") or {"n": 0}
        abre = (f"{n} até está bem colocada, mas a" if len(falta) == 1 and sym != "BTC" else "A") + f" Bitcoin só tem {vb['n']} de 4 sinais de subida, e quando ela cai arrasta quase todas."
    elif falta and falta[0]["nome"] == "Sem más notícias graves":
        abre = f"{n} {nt['grave']['frase']}: melhor esperar que se esclareça."
    elif falta:
        abre = f"{n} {falta[0]['texto']}."
    else:
        abre = ""
    resumo = " ".join([abre, mundo.split(" A ajudar")[0].split(" A atrapalhar")[0], (news.split(".")[0] + ".") if ev else "",
                       f"No passado, {pv['ganhou']} em 100 compras assim {'chegaram ao preço de venda num mês' if cr else 'deram lucro'}." if dec == "comprar" else ""]).replace("  ", " ").strip()
    from . import razao

    return {**a, "razao": razao.contar(a, news, mundo, tms, outros or []), "veredicto": ver, "resumo": resumo, "porque": pq, "mundo": mundo, "temas": tms, "noticias": {"texto": news, **{k: nt[k] for k in ("tom", "n", "eventos", "recentes", "grave")}},
            "riscos": riscos[:5], "muda": muda, "alternativas": alt, "passado": passado, "regra_saida": regra_saida, "eurusd": D.eurusd()}


def _pior(a: dict, o: dict) -> str:
    d = sorted(zip(a["partes"], o["partes"]), key=lambda x: (x[1]["valor"] - x[0]["valor"]) * x[0]["peso"])
    x, y = d[0] if o["nota"] <= a["nota"] else d[-1]
    return f"{x['nome'].lower()} {y['valor']} contra {x['valor']}."


# de cada 100 ordens de compra postas neste preço, quantas se fizeram na sessão seguinte, conforme a distância em oscilações de um dia
# (263 mil ordens em ações das mais fortes, 2006 a 2026). As que se fizeram deram lucro 73 vezes em 100, tal como as compras com sinal.
EXECUTA = [(0.0, 82), (0.075, 77), (0.225, 64), (0.4, 48), (0.625, 31), (0.875, 19), (1.25, 9), (2.0, 2), (3.0, 0)]


def executa(dist: float) -> int:
    """Hipótese, em 100, de o preço lá chegar na próxima sessão. `dist` em oscilações de um dia."""
    if dist <= 0:
        return EXECUTA[0][1]
    for (x0, y0), (x1, y1) in zip(EXECUTA, EXECUTA[1:]):
        if dist <= x1:
            return round(y0 + (y1 - y0) * (dist - x0) / (x1 - x0))
    return 0


def _proxima(c: list[float]) -> tuple[float | None, bool]:
    """(preço a que a próxima sessão põe a ação em saldo, bolsa aberta agora?). Com a bolsa fechada, a sessão de hoje já é passado."""
    from ..models import utcnow
    from ..services.market import is_us_market_open

    aberta = is_us_market_open(utcnow())
    return T.preco_recuo(c if aberta else [*c, c[-1]]), aberta


def ordenar(xs: list[dict]) -> list[dict]:
    return sorted(xs, key=lambda x: (-x["nota"], -((x.get("ordem") or {}).get("chance") or 0), -x["bruto"]))
