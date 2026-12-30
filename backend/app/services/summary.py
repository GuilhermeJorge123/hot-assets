"""Resumo geral de um ativo, em linguagem simples: junta tudo o que a app analisa numa decisão e explica o porquê.

Fontes (as mesmas que o resto da app usa, para nunca dizerem coisas diferentes):
- Radar: qualidade da empresa/rede e preço (nota Hot Assets);
- última análise diária (notícias, gráfico, mercado, analistas) e as regras que a app aprendeu com os seus resultados;
- motor de estratégias testadas no histórico (edge): há hoje um ponto de entrada que já provou resultar?
- calendário de resultados trimestrais.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, Signal
from . import calibration, edge
from .prices import get_state

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _pc(x: float, d: int = 1) -> str:
    s = f"{abs(x):.{d}f}".replace(".", ",")
    return ("+" if x > 0 else "−" if x < 0 else "") + s + "%"


def _money(x: float, cur: str) -> str:
    sym = {"USD": "US$", "EUR": "€", "GBP": "£"}.get(cur, cur)
    s = f"{x:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} {sym}"


def _dia(d: date) -> str:
    return f"{d.day} de {MESES[d.month - 1]}"


def _radar_item(s: Session, symbol: str, horizon: str) -> dict | None:
    from . import radar

    try:
        it = [x for x in radar.build(s) if x["symbol"] == symbol]
        return radar.with_moment(s, it, horizon)[0] if it else None
    except Exception:  # noqa: BLE001
        return None


def _quality_words(q: float | None, crypto: bool) -> str:
    if q is None:
        return "ainda sem dados suficientes para avaliar a " + ("rede" if crypto else "empresa")
    if crypto:
        return "uma rede muito sólida" if q >= 80 else "uma rede sólida" if q >= 65 else "uma rede razoável" if q >= 45 else "uma rede com pontos fracos"
    return "uma excelente empresa" if q >= 80 else "uma boa empresa" if q >= 65 else "uma empresa razoável" if q >= 45 else "uma empresa com pontos fracos"


def _price_words(v: float | None, crypto: bool) -> str | None:
    if v is None:
        return None
    base = "face ao seu histórico" if crypto else "face aos lucros que dá"
    return (f"o preço está barato {base}" if v >= 60 else f"o preço está justo {base}" if v >= 45 else f"o preço está caro {base}")


def build(s: Session, symbol: str, horizon: str = "medium") -> dict | None:
    a = s.execute(select(Asset).where(Asset.symbol == symbol)).scalar_one_or_none()
    if not a:
        return None
    crypto = a.asset_type == "crypto"
    name = a.name or symbol
    ri = _radar_item(s, symbol, horizon) or {}
    q, v = ri.get("quality"), ri.get("valuation")
    vd = ri.get("verdict") or {}
    nota, nota_label = vd.get("score"), vd.get("label")
    sig = s.scalar(select(Signal).where(Signal.asset_id == a.id).order_by(Signal.created_at.desc()).limit(1))
    comp = (sig.components or {}) if sig else {}
    agents = {x.get("id"): x for x in ((sig.metrics or {}).get("agents") or [])} if sig else {}
    tech = edge.asset_view(s, symbol) or {}
    tested = [x for x in tech.get("signals") or [] if x.get("active")] if tech.get("tradable") else []
    hot = next((o for o in (get_state(s, edge.key_for(edge.NOW, horizon)) or {}).get("items") or [] if o["symbol"] == symbol), None)
    if hot:  # está na lista dos Hot Assets agora: usa exatamente o mesmo sinal e os mesmos níveis
        tested = [{"setup": hot["setup"], "label": hot["setup_label"], "why": hot["setup_why"], "active": True,
                   "proof": {"n": hot["proof"]["n"], "mean": hot["proof"]["mean"], "win": hot["proof"]["win"], "excess": hot["proof"]["excess"],
                             "folds_good": hot["proof"].get("folds_good")}, "levels": hot["levels"]}]
    rejected = [x for x in tech.get("signals") or [] if not x.get("active")]
    rsi = tech.get("rsi14")

    # resultados trimestrais nos próximos dias
    earn_days = None
    if not crypto:
        ne = (get_state(s, f"fund:{symbol}") or {}).get("next_earnings")
        if ne:
            ed = datetime.fromtimestamp(ne, tz=timezone.utc).date()
            dd = (ed - date.today()).days
            if 0 <= dd <= 14:
                earn_days = (dd, ed)

    learned: list[str] = []
    points: list[dict] = []

    # --- empresa e preço
    qw = _quality_words(q, crypto)
    pw = _price_words(v, crypto)
    reading = ri.get("reading")
    points.append({"key": "company", "title": "A rede" if crypto else "A empresa", "tone": "pos" if (q or 0) >= 65 else "neg" if q is not None and q < 45 else "neutral",
                   "text": (qw[0].upper() + qw[1:] + (f" ({round(q)} em 100)." if q is not None else ".")) + (f" {reading}" if reading else "")})
    if pw:
        points.append({"key": "price", "title": "O preço", "tone": "pos" if v >= 60 else "neg" if v < 45 else "neutral", "text": pw[0].upper() + pw[1:] + "."})

    # --- notícias e análises do dia
    if sig:
        votes = [(k, x) for k, x in agents.items() if x.get("available") is not False and k in ("news", "chart", "market", "potential", "forecasts", "experts", "insiders")]
        pro = [x for _, x in votes if x.get("tone") == "pos"]
        con = [x for _, x in votes if x.get("tone") == "neg"]
        news = agents.get("news") or {}
        nt = news.get("summary")
        txt = (f"Das {len(votes)} análises do dia, {len(pro)} {'está' if len(pro) == 1 else 'estão'} a favor e {len(con)} contra." if votes else "")
        if nt:
            txt += f" Notícias: {nt[0].lower() + nt[1:] if nt[:1].isupper() and not nt[:2].isupper() else nt}"
        if txt:
            points.append({"key": "news", "title": "Notícias e análises de hoje", "tone": "pos" if len(pro) > len(con) else "neg" if len(con) > len(pro) else "neutral",
                           "text": txt.strip()})
        g = comp.get("guard") or ""
        if g == "state_oversold":
            learned.append("Havia sinais de venda, mas este ativo já caiu muito. A app aprendeu com os seus próprios resultados que avisos de venda "
                           "depois de quedas fortes falharam a maior parte das vezes, por isso não manda vender à pressa.")
        elif g == "state_overbought":
            learned.append("Havia sinais de compra, mas o preço subiu muito depressa. A app aprendeu que comprar depois de subidas assim falhou "
                           "a maior parte das vezes, por isso prefere esperar por um recuo.")
        elif g == "low_conf_sell":
            learned.append("Havia sinais de venda com pouca confiança. Nos resultados reais da app, avisos assim falharam, por isso fica só a vigiar.")

    # --- gráfico com estratégias testadas
    if tech.get("enough"):
        if tested:
            t0 = tested[0]
            pf = t0.get("proof") or {}
            points.append({"key": "chart", "title": "Gráfico (estratégias testadas)", "tone": "pos",
                           "text": f"{t0['label']}. Esta situação foi testada em {pf.get('n', 0):,} casos recentes".replace(",", " ")
                                   + f" e deu lucro em {round(pf.get('win', 0))}% das vezes, com ganho médio de {_pc(pf.get('mean', 0), 2)} por operação."})
        else:
            trend = tech.get("trend")
            extra = ""
            if rsi is not None and rsi > 70:
                extra = " Subiu muito depressa nas últimas semanas (RSI acima de 70)."
            elif rsi is not None and rsi < 30:
                extra = " Caiu muito nas últimas semanas (RSI abaixo de 30)."
            points.append({"key": "chart", "title": "Gráfico (estratégias testadas)", "tone": "neutral",
                           "text": f"Tendência de fundo {trend}.{extra} Hoje não há nenhum ponto de entrada que tenha dado lucro no teste do histórico."})
        if rejected:
            lab = [x["label"][:1].lower() + x["label"][1:] for x in rejected[:2]]
            one = len(lab) == 1
            learned.append("No gráfico também aparece " + " e ".join(lab) + (", mas a app testou esse padrão no histórico e ele não deu lucro, "
                           "por isso não conta para a decisão." if one else ", mas a app testou esses padrões no histórico e não deram lucro, "
                           "por isso não contam para a decisão."))
        if tech.get("tradable") is False:
            learned.append("O preço mexe demasiado de um dia para o outro: com um stop razoável seria apanhado pelo ruído, por isso a app não dá alvos de trade para este ativo.")
    st = get_state(s, edge.KEY) or {}
    off = [v_ for v_ in (st.get("setups") or {}).values() if v_.get("type") == a.asset_type and v_.get("track_off")]
    if off:
        learned.append("A app desligou " + ", ".join(edge.SETUPS[x["setup"]][0].lower() for x in off[:2]) +
                       " porque, nas ideias reais que mostrou, deixou de dar lucro.")
    if crypto and not any(v_.get("active") for v_ in (st.get("setups") or {}).values() if v_.get("type") == "crypto"):
        learned.append("Na cripto, nenhuma estratégia diária ganhou no período recente do teste, por isso a app é mais exigente antes de dizer para comprar.")

    if earn_days:
        dd, ed = earn_days
        points.append({"key": "earnings", "title": "Resultados trimestrais", "tone": "neutral",
                       "text": f"A empresa apresenta resultados {'hoje' if dd == 0 else 'amanhã' if dd == 1 else f'a {_dia(ed)}'}. "
                               "Nesse dia o preço pode mexer muito, para cima ou para baixo."})

    # --- decisão: a MESMA dos Hot Assets (só "Comprar" se estiver lá agora, com o mesmo plano e a mesma nota)
    from .decision import decide

    dec = decide(s, symbol, horizon)
    word, tone, why = dec["word"], dec["tone"], dec["text"]
    levels = dec.get("levels") if dec["state"] == "hot" else None
    if dec["state"] == "hot" and nota is not None and nota < 45:
        why += (" A " + ("rede" if crypto else "empresa") + " não é das melhores para guardar muito tempo: "
                "é uma compra para este plano, não para ficar com ela.")
    # --- o que faria mudar a decisão
    if tone == "buy":
        nxt = ("Se comprares, segue os alvos e o stop. Se o preço tocar no stop, vende sem hesitar: é o que protege o teu dinheiro."
               if levels else "Se comprares, a app avisa quando for altura de vender.")
    else:
        need = []
        if not tested:
            need.append("aparecer no gráfico um ponto de entrada testado (normalmente depois de uma descida curta numa tendência a subir)")
        if q is not None and q < 45:
            need.append(("a rede" if crypto else "a empresa") + " melhorar os números")
        if sig and nota_label in ("Esperar", "Não comprar"):
            need.append("as notícias e análises do dia passarem a estar a favor")
        nxt = ("Passa a compra se " + " ou ".join(need) + ". A app volta a analisar sozinha várias vezes por dia.") if need else \
            "A app volta a analisar sozinha várias vezes por dia."

    # --- resumo em 3–4 frases
    story = []
    intro = f"{name} é {qw}" + (f" e {pw}" if pw else "") + "."
    story.append(intro)
    story.append(why)
    if levels:
        story.append(f"Plano: compra com o montante todo perto de {_money(levels['entry'], a.currency)} e vende tudo a {_pc(levels['take2_pct'])} "
                     f"({_money(levels['take2'], a.currency)}). Se descer {_pc(levels['stop_pct'])} ({_money(levels['stop'], a.currency)}), vende tudo. "
                     f"Se nada disto acontecer até {_dia(date.fromisoformat(levels['until']))}, vende e espera pela próxima.")

    try:  # o que aprendeu com os Hot Assets de cada dia, aplicado a este ativo
        from . import hotday

        hr = get_state(s, hotday.RULES) or {}
        if tech.get("enough"):
            it = {"source": "nota", "type": a.asset_type,
                  "ft": {"rsi14": tech.get("rsi14") or 50, "atr_pct": tech.get("atr_pct") or 2, "trend": "a subir" if tech.get("above200") else "a descer"}}
            for b in hotday.buckets(it)[1:]:
                r = (hr.get("rules") or {}).get(b) or {}
                if r.get("action") == "evitar":
                    learned.append(f"Nos Hot Assets dos últimos dias, as escolhas de {hotday.BUCKET_PT.get(b, b)} perderam dinheiro "
                                   f"({r['n']} fechadas, média {_pc(r['avg'])}). A app passou a evitá-las, e este ativo está nessa situação.")
                elif r.get("action") == "preferir":
                    learned.append(f"Nos Hot Assets dos últimos dias, as escolhas de {hotday.BUCKET_PT.get(b, b)} correram bem "
                                   f"({r['n']} fechadas, {round(r['win'])}% com lucro). Este ativo está nessa situação.")
    except Exception:  # noqa: BLE001
        pass

    track = edge.track_summary(s)
    if track.get("n"):
        learned.append(f"Resultado real das ideias que a app já mostrou: {track['n']} fechadas, {round(track['win'])}% com lucro, média {_pc(track['mean'], 2)}. "
                       "Estes números entram no teste de cada dia.")
    sr = calibration.current_state_rules(s)
    learned_rules = sum(1 for r in sr.values() if r.get("n", 0) >= calibration.STATE_MIN_N)
    if learned_rules:
        learned.append(f"A app revê todos os dias {learned_rules} regras com base nos seus próprios acertos e erros.")

    return {"symbol": symbol, "name": name, "decision": {"word": word, "tone": tone, "nota": dec.get("score"), "nota_label": None, "state": dec["state"],
                                                         "rank": dec.get("rank"), "hit": dec.get("hit"), "horizon": horizon},
            "story": story, "points": points, "learned": learned, "next": nxt, "levels": levels, "currency": a.currency,
            "updated": sig.created_at.isoformat() if sig else None}
