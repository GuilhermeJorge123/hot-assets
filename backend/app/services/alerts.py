"""Avisos no telemóvel, enviados pela própria app (Web Push): nova compra n.º 1, ordem de compra do dia, hora de vender, limite de
perda, má notícia numa compra tua, perguntas que ficaram à espreita e a data em que uma moeda faz 365 dias.

- O telemóvel instala a página da app (GitHub Pages) no ecrã principal e pede os avisos.
- Para se dar a conhecer ao Mac, deixa uma mensagem cifrada no vigia da Cloudflare do dono (sem ele, numa caixa pública, o ntfy.sh), com o código que o Mac
  está a mostrar. Sem o código certo, não entra. A caixa só serve para isso: nenhum aviso passa por lá.
- Os avisos vão cifrados até ao telemóvel e não levam montantes: só o ativo, o preço e o que fazer.
"""
from __future__ import annotations

import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import User
from ..v2 import push
from .prices import get_state, set_state

log = logging.getLogger(__name__)

CAIXA = "https://ntfy.sh"
VALE = 15 * 60  # segundos que o código dura
MAX = 6  # telemóveis


def key(uid: int) -> str:
    return f"alerts:{uid}"


def get(s: Session, uid: int) -> dict:
    st = get_state(s, key(uid)) or {}
    st.setdefault("on", False)
    st.setdefault("hot", True)
    st.setdefault("manha", True)
    st.setdefault("sent", {})
    return st


# ------------------------------------------------------------------ telemóveis
def chaves(s: Session, uid: int) -> dict:
    """As chaves da app e os telemóveis ligados."""
    return get_state(s, f"push:{uid}") or {}


def com_chaves(s: Session, uid: int) -> dict:
    p = chaves(s, uid)
    if not p.get("priv"):
        (priv, pub), (cpriv, cpub) = push.par(), push.par()
        p = {"priv": priv, "pub": pub, "cpriv": cpriv, "cpub": cpub, "caixa": "ha-" + secrets.token_hex(12), "subs": []}
        set_state(s, f"push:{uid}", p)
    return p


def novo_codigo(s: Session, uid: int) -> dict:
    p = com_chaves(s, uid)
    p["codigo"] = {"n": f"{secrets.randbelow(10**6):06d}", "de": int(time.time()), "falhas": 0}
    set_state(s, f"push:{uid}", p)
    return p


def codigo(p: dict) -> dict | None:
    c = p.get("codigo")
    return c if c and time.time() - c["de"] < VALE and c["falhas"] < 10 else None


def recebe(s: Session, uid: int, mensagens: list[str]) -> dict | None:
    """Vê se algum telemóvel respondeu com o código certo. Devolve o novo, se houver."""
    p = chaves(s, uid)
    c = codigo(p)
    if not c:
        return None
    vistas = c.setdefault("vistas", [])
    for m in mensagens[:50]:
        h = push.hashlib.sha256(m.encode()).hexdigest()[:16]
        if h in vistas or c["falhas"] >= 10:
            continue
        vistas.append(h)
        try:
            x = push.abre_pedido(p["cpriv"], m)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        sub = push.endereco(x.get("s"))
        if not sub or not hmac.compare_digest(str(x.get("c")), c["n"]):
            c["falhas"] += 1
            continue
        nv = {**sub, "nome": str(x.get("n") or "Telemóvel")[:30], "em": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        p["subs"] = [q for q in p.get("subs") or [] if q["endpoint"] != sub["endpoint"]][-(MAX - 1):] + [nv]
        p.pop("codigo", None)
        set_state(s, f"push:{uid}", p)
        st = get(s, uid)
        st["on"] = True
        set_state(s, key(uid), st)
        return nv
    set_state(s, f"push:{uid}", p)
    return None


def espreita(s: Session, uid: int) -> dict | None:
    """Enquanto há um código à espera, vai buscar o que os telemóveis deixaram na caixa."""
    p = chaves(s, uid)
    c = codigo(p)
    if not c:
        return None
    from ..v2 import segundo

    sg = get_state(s, segundo.CHAVE)
    ms = segundo.entregas(sg, c["de"] - 60) if segundo.ligado(sg) else None
    if ms is not None:  # com o vigia ao segundo, o telemóvel entrega-o lá; o ntfy.sh, que há redes que barram, só serve a quem não o tem
        return recebe(s, uid, ms) if ms else None
    try:
        with httpx.Client(timeout=8) as h:
            r = h.get(f"{CAIXA}/{p['caixa']}/json", params={"poll": 1, "since": c["de"] - 5})
        ms = [json.loads(x).get("message") or "" for x in r.text.splitlines()[:200] if x.strip()] if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError) as e:
        log.info("caixa: %s", type(e).__name__)
        return None
    return recebe(s, uid, [m for m in ms if m])


def esquece(s: Session, uid: int, marcas: list[str]) -> None:
    p = chaves(s, uid)
    if any(push.marca(q) in marcas for q in p.get("subs") or []):
        p["subs"] = [q for q in p["subs"] if push.marca(q) not in marcas]
        set_state(s, f"push:{uid}", p)


def send(p: dict, title: str, message: str, priority: int = 4, click: str | None = None, dono: str | None = None) -> bool:
    """Envia a todos os telemóveis. Os que desligaram os avisos ficam em p["mortos"]."""
    foi = False
    for q in p.get("subs") or []:
        m = push.marca(q)
        if m in (p.get("mortos") or []):
            continue
        r = push.envia(q, p["priv"], p["pub"], dono or "https://github.com", {"t": title, "x": message, "u": click}, priority >= 4)
        foi |= r == "ok"
        if r == "morto":
            p.setdefault("mortos", []).append(m)
    return foi


def _num(x: float) -> str:
    from ..v2 import tec

    return tec.num(x)  # com as casas certas: uma moeda de 0,000012 não pode aparecer como 0,00


def txt_venda(nome: str, px: str, alvo: float, cur: str = "dólares") -> tuple[str, str]:
    return f"Vende {nome}: chegou ao lucro", f"Preço {px} {cur} (alvo {_num(alvo)}). Vende tudo agora para garantir o lucro."


def txt_limite(nome: str, px: str, limite: float, cur: str = "dólares") -> tuple[str, str]:
    return f"Sai de {nome}: bateu no limite", f"Preço {px} {cur} (limite {_num(limite)}). Vende tudo agora para limitar a perda."


def _alvo_hoje(top: dict) -> str:
    from ..v2 import tec

    pl = top["plano"]
    if pl.get("so_lucro", pl["movel"]):  # uma análise guardada por uma versão antiga ainda não traz o campo
        return f"Compra perto de {tec.num(top['preco'])} dólares e deixa logo a ordem de venda de tudo a {tec.num(pl['alvo'])} ({tec.pc(pl['alvo_pct'])}). Se cair, esperas: só vendes com lucro."
    return f"Compra perto de {tec.num(top['preco'])} dólares e vende tudo a {tec.num(pl['alvo'])} ({tec.pc(pl['alvo_pct'])}). Se correr mal, sai a {tec.num(pl['limite'])} ({tec.pc(pl['limite_pct'])})."


def _perto(x: dict) -> str:
    from ..v2 import tec

    return f"Compra perto de {_num(x['preco'])} dólares e vende tudo a {_num(x['plano']['alvo'])} ({tec.pc(x['plano']['alvo_pct'])})."


def check(s: Session, so: str | None = None) -> dict:
    """Corre a cada poucos minutos: envia os alertas novos de cada utilizador com alertas ligados."""
    from zoneinfo import ZoneInfo

    from ..api.ops import _view
    from ..services import market
    from ..v2 import cerebro as B2, ciclo, dados as D2, diario, escola, guarda, segundo, tec, vigias

    total, seg = 0, get_state(s, segundo.CHAVE)
    for u in s.scalars(select(User)).all():
        if so and u.id != so:
            continue
        st = get(s, u.id)
        pu = chaves(s, u.id)
        if not st.get("on") or not pu.get("subs"):
            if B2.CONTEXTO and vigias.itens(s, u.id):
                vigias.ver(s, u.id)  # mesmo sem avisos, regista-se o que mudou, para se ver na app
            continue
        done = dict(st.get("sent") or {})

        def manda(titulo: str, texto: str, prio: int, etiqueta: str, marca: str | None = None, rota: str = "") -> bool:
            """Um aviso. Com `marca`, só sai uma vez. Tocar nele abre a app no ativo certo."""
            nonlocal total
            if marca and done.get(marca):
                return False
            s.commit()  # nunca falar com a internet com a base de dados presa
            r = segundo.avisa(seg, marca, titulo, texto, prio, rota) if segundo.ligado(seg) and seg.get("uid") in (None, u.id) else None
            if r == "ja":  # o vigia ao segundo chegou primeiro
                done[marca] = datetime.now(timezone.utc).isoformat()
                return True
            if r == "nao" or r is None and not send(pu, titulo, texto, prio, f"#{rota}" if rota else None, st.get("click")):
                return False
            if marca:
                done[marca] = datetime.now(timezone.utc).isoformat()
            total += 1
            return True

        for op in (get_state(s, f"ops:{u.id}") or {}).get("items") or []:
            if op.get("status") == "closed":
                continue
            v = _view(s, op)
            if v["tone"] == "neutral":
                continue
            cur = "€" if v.get("currency") == "EUR" else "dólares" if v.get("currency") == "USD" else v.get("currency") or ""
            nm = v.get("nome") or v["symbol"]
            rota = f"/analisar/{v['symbol']}"
            if v["tone"] == "pos":
                manda(*txt_venda(nm, _num(v["price"]), v["target"], cur), 5, "white_check_mark", f"{op['id']}:pos", rota)
            elif v["tone"] == "neg":
                manda(*txt_limite(nm, _num(v["price"]), v["stop"], cur), 5, "warning", f"{op['id']}:neg", rota)
            else:
                manda(f"{nm}: {'confirma o preço' if v['action'].startswith('Confirma') else 'acabou o prazo'}", f"Mudou mais de 35% de um dia para o outro. Vê o preço na corretora antes de venderes." if v["action"].startswith("Confirma") else f"Preço {_num(v['price'])} {cur}. Vende e espera pela próxima oportunidade.", 4, "hourglass", f"{op['id']}:watch", rota)
        tenho = {o["symbol"] for o in (get_state(s, f"ops:{u.id}") or {}).get("items") or [] if o.get("status") != "closed"} | {p["symbol"] for p in (get_state(s, f"nostop:{u.id}") or {}).get("positions") or []}
        lista = ciclo.ESTADO.get("lista") or []
        certo = lambda x: x["tipo"] == "crypto" or x["atr_certo"] and not D2.velho(x["sym"])  # noqa: E731
        lx = datetime.now(ZoneInfo("Europe/Lisbon"))
        if B2.CONTEXTO:
            for i in guarda.ver(s, u)["itens"]:  # o motivo da compra acabou, ou saiu uma má notícia grave
                if i["acao"] in ("Vende agora", "Atenção"):
                    manda(f"{i['nome']}: {i['acao'].lower()}", i["texto"], 4, "warning", f"{i['id']}:{i['acao']}", f"/analisar/{i['sym']}")
                if i["origem"] == "usdc" and i["tom"] == "pos":
                    manda(*txt_venda(i["nome"], _num(i["preco"]), i["alvo"]), 5, "white_check_mark", f"{i['id']}:pos", f"/analisar/{i['sym']}")
                if (i.get("irs") or {}).get("feito"):
                    manda(f"{i['nome']} faz 365 dias contigo", "Em regra, a partir de hoje o lucro ao passar esta moeda para euros não paga IRS, mas declara-se. Se a compraste a trocar outra moeda, a conta dos dias pode ser outra: confirma nas Finanças.", 3, "calendar", f"{i['id']}:irs")
        for titulo, texto, marca in vigias.ver(s, u.id):
            manda(titulo, texto, 4, "eyes", marca)

        rel = next((r for r in reversed(diario.ler().get("relatorios") or []) if r.get("fechado")), None)
        if rel and st.get("rel2") != rel["dia"]:  # relatório diário, depois de a bolsa fechar
            primeira, st["rel2"] = st.get("rel2") is None, rel["dia"]
            if not primeira:
                manda(f"Relatório do dia: {tec.num(rel['do_dia'], 0)} €", rel["texto"], 2, "bar_chart", rota="/resultados")
        if st.get("manha", True) and 8 <= lx.hour < 12 and st.get("manha_em") != lx.date().isoformat():  # um por dia, quando o resumo está pronto
            from ..api.v2 import resumo_de
            from ..v2 import resumo

            m = resumo_de(s, u)
            if m and manda("O teu resumo da manhã", resumo.curto(m), 3, "sunrise"):
                st["manha_em"] = lx.date().isoformat()
        if st.get("hot"):
            for v in (x for x in diario.saidas() if x["sym"] not in tenho):  # a hora de vender o que a app aconselhou, mesmo a quem não registou a compra
                manda(v["t"], v["x"], 5, "white_check_mark", v["m"], f"/analisar/{v['sym']}")
            vb = B2.CONTEXTO.get("voto_btc") or {}
            if vb.get("limiar") is not None and not D2.velho("BTC"):  # a Bitcoin manda nas outras todas: virar de direção muda o risco de cada compra
                fav = bool(vb.get("favor"))
                if st.get("btc") is None or st["btc"] != fav and st.get("btc_em", "") < (lx.date() - timedelta(days=2)).isoformat() and manda("A Bitcoin voltou a subir" if fav else "A Bitcoin perdeu a força", "Volta a haver compras de cripto a passar em todas as condições, com menos risco. Abre a app para veres qual está à frente." if fav else
                                                                    "A partir de agora, as compras de cripto passam a arriscadas: usa uma parte pequena do dinheiro. Não vendas a perder.", 4, "chart", f"btc:{lx.date()}:{int(fav)}", "/analisar/BTC"):
                    if st.get("btc") is not None:
                        st["btc_em"] = lx.date().isoformat()  # perto da fronteira muda e volta: um aviso de três em três dias chega
                    st["btc"] = fav
            tr = (escola.ler().get("trocas") or [None])[-1]
            if tr and st.get("escola") != tr["dia"]:
                if tr["dia"] < (lx.date() - timedelta(days=10)).isoformat() or manda("A app corrigiu-se na cripto", escola.frase(tr) + " Vê porquê nos Resultados.", 3, "mortar_board", f"escola:{tr['dia']}", "/resultados"):
                    st["escola"] = tr["dia"]
            for typ, label in (("stock", "ações"), ("crypto", "cripto")):
                top = next((x for x in lista if (x["tipo"] == "crypto") == (typ == "crypto") and not (x["decisao"] == "comprar" and x["sym"] in tenho)), None)  # a que ele já tem não é novidade: conta a seguinte
                if not top or top["decisao"] == "comprar" and lx.hour < 8:  # uma compra nova não acorda ninguém: fica para as 8h
                    continue
                if top["decisao"] == "comprar" and not certo(top):
                    continue  # a oscilação ou o preço ainda não estão confirmados: fica para a próxima volta
                if top.get("forte"):
                    label = "ações, e é uma escolha forte"
                risco = f"O conselho dá-lhe {top['acerto']}% de hipóteses. " if top.get("forte") else "Compra arriscada: o mercado da cripto está contra. " if top.get("contra") else f"No passado, {top['prova']['ganhou']} em 100 deram lucro. " if typ == "stock" and top["decisao"] == "comprar" and top.get("prova") else ""
                novo = top["sym"] if top["decisao"] == "comprar" else ""
                prev = (st.get("top2") or {}).get(typ)
                if novo == prev:
                    continue
                if novo and prev is not None and done.get(f"compra:{lx.date()}:{novo}"):  # saiu e voltou no mesmo dia: já foi avisado
                    st.setdefault("top2", {})[typ] = novo
                    continue
                if prev is None:  # ao ligar, diz logo o que há para comprar
                    st.setdefault("top2", {})[typ] = novo
                    if novo:
                        manda(f"Para comprar agora em {label}: {top['nome']}", f"{risco}Nota {top['nota']}. {_alvo_hoje(top)}", 4, "bell", f"compra:{lx.date()}:{novo}", f"/analisar/{novo}")
                    continue
                if not novo or manda(f"Compra n.º 1 em {label}: {top['nome']}", f"{risco}Nota {top['nota']}. {_alvo_hoje(top)} Abre a app para veres porquê.", 4, "bell", f"compra:{lx.date()}:{novo}", f"/analisar/{novo}"):
                    st.setdefault("top2", {})[typ] = novo
            cc = [x for x in lista if x["tipo"] == "crypto" and x["decisao"] == "comprar" and certo(x)]
            cs = [x for x in cc if x["sym"] not in tenho]
            if cs and 9 <= lx.hour < 23 and not any(k.startswith(f"compra:{lx.date()}:") and k.split(":")[2] in D2.CRIPTO for k in done):
                # todos os dias há uma cripto para comprar, mesmo que seja a mesma de ontem; e, para quem já a tem, a seguinte
                x, y = cs[0], cs[1] if len(cs) > 1 else None
                ja = f"Já tens {cc[0]['nome']}, por isso a de hoje é a seguinte. " if cc[0]["sym"] in tenho else ""
                manda(f"Cripto de hoje: {x['nome']}", ja + ("Compra arriscada: o mercado está contra. " if x.get("contra") else "") + f"{_perto(x)}" + ("" if tenho & set(D2.CRIPTO) else f" Já tens {x['nome']}? A seguinte é {y['nome']}: {_perto(y)[0].lower()}{_perto(y)[1:]}" if y else f" Se já tens {x['nome']}, não compres mais: espera pela venda."),
                      4, "sunrise", f"cripto:{lx.date()}", f"/analisar/{x['sym']}")
            # sem nenhuma ação em compra, a meio do dia: que ordem deixar antes de a bolsa americana abrir
            od = next((x for x in lista if x.get("ordem") and certo(x)), None)
            ab = market.session_open_utc(lx.date()).replace(tzinfo=timezone.utc) if market.is_trading_day(lx.date()) else None
            falta = (ab - datetime.now(timezone.utc)).total_seconds() / 60 if ab else 0
            if od and 0 < falta < 150 and not any(x["decisao"] == "comprar" and x["tipo"] != "crypto" for x in lista):
                o = od["ordem"]
                manda(f"Ordem de compra para hoje: {od['nome']} a {tec.num(o['preco'])} $", f"Ao preço de agora ainda não é compra. Deixa a ordem só para hoje: em 100 dias parecidos, o preço chegou lá em {o['chance']}. Se comprar, vende tudo a {tec.num(o['alvo'])} $ e sai se cair até {tec.num(o['limite'])} $.", 4, "hourglass_flowing_sand", f"ordem:{lx.date()}", f"/analisar/{od['sym']}")
        favs = (get_state(s, f"v2pref:{u.id}") or {}).get("fav") or []
        if favs:  # as que marcaste com a estrela: avisa quando passam a compra
            antes, agora_ = st.get("fav2") or {}, {x["sym"]: x for x in lista if x["sym"] in favs}
            for sy, x in agora_.items():
                if x["decisao"] == "comprar" and certo(x) and antes.get(sy) not in (None, "comprar"):
                    manda(f"{x['nome']} passou a compra", f"Nota {x['nota']}. {_alvo_hoje(x)}", 4, "star", f"compra:{lx.date()}:{sy}", f"/analisar/{sy}")
            if agora_:
                st["fav2"] = {sy: x["decisao"] for sy, x in agora_.items()}
        # esquece alertas de operações que já não existem e os dos dias que passaram
        ids = {str(o["id"]) for o in (get_state(s, f"ops:{u.id}") or {}).get("items") or []} | {str(p["id"]) for p in (get_state(s, f"nostop:{u.id}") or {}).get("positions") or []}
        velho = (lx.date() - timedelta(days=3)).isoformat()
        st["sent"] = {k: v for k, v in done.items() if (k.split(":")[1] >= velho if k.startswith(("compra:", "ordem:", "btc:", "escola:", "cripto:", "hot:")) else k.split(":")[0] in ids or not k.split(":")[0].isdigit())}
        set_state(s, key(u.id), st)
        if pu.get("mortos"):
            set_state(s, f"push:{u.id}", pu)
    return {"sent": total}
