"""Conhecimento do assistente: responde a perguntas concretas com os dados que a app tem.

- sobre um ativo: preço, variação (hoje, semana, mês, 3/6 meses, ano), valor da empresa (P/E, PEG, margens, dívida,
  crescimento), analistas (preço-alvo, recomendações, revisões), gráfico (RSI, MACD, médias, suportes, máximos),
  risco, resultados, notícias, nota de compra, plano por prazo (quando comprar / vender com prejuízo / com lucro),
  quanto investir, onde comprar (bolsa europeia), e a posição que tens;
- sobre a carteira: valor, ganho, melhor e pior posição, o que fazer;
- listas: melhores ações/cripto, para vender, mais baratas, maior potencial, menor risco;
- o mercado: temas do momento e humor;
- a própria app: como funciona cada parte.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from ..models import Quote, Signal
from . import buyscore, strategy
from .pipeline import market_verdict
from .prices import get_asset, get_state, tech_cached
from .universe import CRYPTO

H_PT = {"short": "curto prazo", "medium": "médio prazo", "long": "longo prazo"}


def n(x, d=2):
    if x is None:
        return "—"
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",").replace("-", "−")


def p(x, d=1, sign=True):
    if x is None:
        return "—"
    s = f"{x:+.{d}f}" if sign else f"{x:.{d}f}"
    return s.replace(".", ",").replace("-", "−") + "%"


def big(x):
    if not x:
        return "—"
    for div, suf in ((1e12, " biliões"), (1e9, " mil milhões"), (1e6, " milhões")):
        if abs(x) >= div:
            return n(x / div, 1) + suf
    return n(x, 0)


def has(t: str, *pats: str) -> bool:
    return any(re.search(x, t) for x in pats)


def horizon_in(t: str, default: str) -> str:
    if has(t, r"curto prazo", r"\bcurto\b", r"dias", r"semanas", r"trading"):
        return "short"
    if has(t, r"longo prazo", r"\blongo\b", r"anos", r"reforma", r"hold"):
        return "long"
    if has(t, r"medio prazo", r"\bmedio\b", r"meses"):
        return "medium"
    return default


def period_in(t: str) -> tuple[str, str]:
    if has(t, r"\bhoje\b", r"\bdia\b"):
        return "day", "hoje"
    if has(t, r"semana"):
        return "week", "na última semana"
    if has(t, r"3 meses", r"tres meses", r"trimestre"):
        return "3m", "nos últimos 3 meses"
    if has(t, r"6 meses", r"seis meses", r"semestre"):
        return "6m", "nos últimos 6 meses"
    if has(t, r"\bano\b", r"12 meses", r"anual"):
        return "1y", "no último ano"
    if has(t, r"\bmes\b"):
        return "1m", "no último mês"
    return "", ""


class AssetCtx:
    def __init__(self, s, sig: Signal, held: dict | None, horizon: str, pv: float | None):
        self.s, self.sig, self.held, self.horizon, self.pv = s, sig, held, horizon, pv
        self.sym = sig.symbol
        a = get_asset(s, sig.symbol)
        self.name = a.name if a else sig.symbol
        self.crypto = sig.asset_type == "crypto" or sig.symbol in CRYPTO
        q = s.get(Quote, sig.asset_id)
        self.price = q.price if q and q.price else sig.ref_price
        self.change = getattr(q, "change_pct", None) if q else None
        self.ccy = sig.currency or ("USD" if not self.crypto else "USD")
        self.tech = tech_cached(s, sig.asset_id)
        self.fund = get_state(s, f"fund:{sig.symbol}") or {}
        self.v = market_verdict(sig)
        self.c = sig.components or {}

    def agent(self, aid: str) -> dict | None:
        return next((a for a in (self.sig.metrics or {}).get("agents") or [] if a.get("id") == aid), None)

    def report(self, rid: str) -> str | None:
        return next((r["text"] for r in (self.sig.metrics or {}).get("report") or [] if r.get("id") == rid), None)

    @property
    def title(self) -> str:
        from .textfix import nice_name

        return f"**{self.sym} · {nice_name(self.name)}**"


# ------------------------------------------------------------------ respostas sobre um ativo
def a_price(x: AssetCtx, t: str) -> str:
    ch = f", {p(x.change, 2)} hoje" if x.change is not None else ""
    out = f"{x.title}: o preço agora é **{n(x.price)} {x.ccy}**{ch}."
    if x.held and x.held.get("price") and x.held.get("currency") != x.ccy:
        out += f" Na bolsa onde compraste ({x.held['symbol']}) está a {n(x.held['price'])} {x.held['currency']}."
    return out


def a_change(x: AssetCtx, t: str) -> str:
    k, txt = period_in(t)
    tc = x.tech
    vals = {"day": x.change, "week": None, "1m": tc.get("roc1m"), "3m": tc.get("roc3m"), "6m": tc.get("roc6m"), "1y": tc.get("roc12m")}
    if k and vals.get(k) is not None:
        return f"{x.title} variou **{p(vals[k])}** {txt} (preço agora {n(x.price)} {x.ccy})."
    parts = [f"hoje {p(x.change, 2)}" if x.change is not None else None,
             f"1 mês {p(tc.get('roc1m'))}" if tc.get("roc1m") is not None else None,
             f"3 meses {p(tc.get('roc3m'))}" if tc.get("roc3m") is not None else None,
             f"6 meses {p(tc.get('roc6m'))}" if tc.get("roc6m") is not None else None,
             f"1 ano {p(tc.get('roc12m'))}" if tc.get("roc12m") is not None else None]
    return f"{x.title}, variação: " + " · ".join(v for v in parts if v) + "."


def a_value(x: AssetCtx, t: str) -> str:
    f = x.fund
    if x.crypto:
        lines = [f"• Capitalização: {big(f.get('market_cap'))} US$" + (f" (n.º {f['rank']} do mundo)" if f.get("rank") else ""),
                 f"• Em circulação: {big(f.get('circulating'))}" + (f" de um máximo de {big(f.get('max_supply'))}" if f.get("max_supply") else " (sem máximo fixo)"),
                 f"• Volume de negócio em 24 h: {big(f.get('volume'))} US$"]
        if f.get("commits_4w") is not None:
            lines.append(f"• Atividade dos programadores: {f['commits_4w']} alterações ao código nas últimas 4 semanas")
    else:
        lines = [f"• P/E (preço/lucro): {n(f.get('trailing_pe'), 1)}" + (f"; com os lucros esperados, {n(f.get('forward_pe'), 1)}" if f.get("forward_pe") else ""),
                 f"• PEG: {n(f.get('peg'), 2)} (abaixo de 1 = barata para o que cresce; acima de 2 = cara)" if f.get("peg") else None,
                 f"• EV/EBITDA: {n(f.get('ev_ebitda'), 1)}" if f.get("ev_ebitda") else None,
                 f"• Margem de lucro: {p((f.get('profit_margin') or 0) * 100, 1, False)}" if f.get("profit_margin") is not None else None,
                 f"• Crescimento das vendas: {p((f.get('revenue_growth') or 0) * 100)}" if f.get("revenue_growth") is not None else None,
                 f"• Rentabilidade do capital (ROE): {p((f.get('roe') or 0) * 100, 1, False)}" if f.get("roe") is not None else None,
                 f"• Dívida/capital: {n((f.get('debt_to_equity') or 0) * 100, 0)}%" if f.get("debt_to_equity") is not None else None,
                 f"• Capitalização: {big(f.get('market_cap'))} US$" if f.get("market_cap") else None]
    ag = x.agent("value")
    head = f"{x.title}, valor: **{ag['label']}**. {ag['summary']}" if ag else f"{x.title}, valor:"
    return head + "\n" + "\n".join(l for l in lines if l)


def a_analysts(x: AssetCtx, t: str) -> str:
    f = x.fund
    if x.crypto:
        return f"{x.title}: as criptomoedas não têm analistas com preço-alvo. O potencial é medido pela adoção, atividade dos programadores e entrada de dinheiro.\n" + ((x.agent("potential") or {}).get("summary") or "")
    if not f.get("n_analysts"):
        return f"{x.title}: ainda não tenho dados de analistas para esta empresa."
    rc = f.get("rec_counts") or {}
    rec = ""
    if rc:
        rec = f" Recomendações: {rc.get('strongBuy', 0) + rc.get('buy', 0)} comprar, {rc.get('hold', 0)} manter, {rc.get('sell', 0) + rc.get('strongSell', 0)} vender."
    up = (f["target_mean"] / x.price - 1) * 100 if f.get("target_mean") and x.price else None
    out = (f"{x.title}: **{f['n_analysts']} analistas** dão um preço-alvo médio de **{n(f.get('target_mean'))} {x.ccy}** "
           f"({p(up)} face a agora), entre {n(f.get('target_low'))} e {n(f.get('target_high'))}.{rec}")
    if f.get("upgrades_90d") is not None:
        out += f" Nos últimos 90 dias: {f.get('upgrades_90d', 0)} subidas e {f.get('downgrades_90d', 0)} cortes de recomendação."
    ag = x.agent("forecasts")
    if ag:
        out += f"\nPrevisões: **{ag['label']}**. {ag['summary']}"
    return out


def a_chart(x: AssetCtx, t: str) -> str:
    tc = x.tech
    if not tc:
        return f"{x.title}: ainda não tenho histórico suficiente para analisar o gráfico."
    ag = x.agent("chart")
    lines = [
        f"• RSI: {n(tc.get('rsi'), 0)} ({'sobrecomprado' if (tc.get('rsi') or 50) > 70 else 'sobrevendido' if (tc.get('rsi') or 50) < 30 else 'neutro'})" if tc.get("rsi") is not None else None,
        f"• MACD: {'a ganhar força' if (tc.get('macd_hist') or 0) > 0 else 'a perder força'}" + (" (cruzou para cima há pouco)" if tc.get("macd_cross_up") else " (cruzou para baixo há pouco)" if tc.get("macd_cross_down") else "") if tc.get("macd_hist") is not None else None,
        f"• Média de 50 dias: {n(tc.get('sma50'))} ({p(tc.get('dist50'))} do preço)" if tc.get("sma50") else None,
        f"• Média de 200 dias: {n(tc.get('sma200'))} ({p(tc.get('dist200'))} do preço)" if tc.get("sma200") else None,
        f"• Suporte: {n(tc.get('support'))} · Resistência: {n(tc.get('resistance'))}" if tc.get("support") else None,
        f"• Máximo de 52 semanas: {n(tc.get('high52'))} ({p(tc.get('from_high52'))}) · mínimo: {n(tc.get('low52'))}" if tc.get("high52") else None,
        f"• Força da tendência (ADX): {n(tc.get('adx'), 0)} ({'forte' if (tc.get('adx') or 0) > 25 else 'fraca'})" if tc.get("adx") is not None else None,
        f"• Oscilação diária normal: {p(tc.get('atr_pct'), 1, False)}" if tc.get("atr_pct") else None,
    ]
    head = f"{x.title}, gráfico: **{ag['label']}**. {ag['summary']}" if ag else f"{x.title}, gráfico:"
    return head + "\n" + "\n".join(l for l in lines if l)


def a_risk(x: AssetCtx, t: str) -> str:
    ag = x.agent("risk")
    vol = x.tech.get("atr_pct")
    out = f"{x.title}, risco: **{ag['label'] if ag else '—'}**. " + ((ag or {}).get("summary") or "")
    if vol:
        out += f"\nOscila em média {p(vol, 1, False)} por dia."
    if ag and ag.get("points"):
        out += "\n" + "\n".join(f"• {pt}" for pt in ag["points"][:4])
    return out


def a_earnings(x: AssetCtx, t: str) -> str:
    if x.crypto:
        return f"{x.title}: as criptomoedas não apresentam resultados trimestrais."
    f = x.fund
    out = []
    if f.get("next_earnings"):
        d = datetime.fromtimestamp(f["next_earnings"], tz=timezone.utc)
        out.append(f"Próximos resultados: **{d:%d/%m/%Y}**.")
    if f.get("surprises"):
        beats = sum(1 for s_ in f["surprises"] if (s_ or 0) > 0)
        out.append(f"Nos últimos {len(f['surprises'])} resultados, superou as estimativas {beats} vezes.")
    return f"{x.title}: " + (" ".join(out) if out else "não tenho a data dos próximos resultados.")


def a_news(x: AssetCtx, t: str, heads: list[dict]) -> str:
    txt = x.report("news") or ""
    out = f"{x.title}, notícias: {txt}".strip()
    if heads:
        out += "\n\n**Títulos mais recentes (no original):**\n" + "\n".join(f"• {h['title']} ({h['publisher']})" for h in heads)
    return out


def a_score(x: AssetCtx, t: str) -> str:
    h = horizon_in(t, x.horizon)
    b = buyscore.compute(x.s, x.sig, horizon=h, portfolio_value=x.pv)
    parts = ", ".join(f"{pp['name'].lower()} {pp['value']}" for pp in b["parts"])
    return f"{x.title}: nota de compra para {H_PT[h]} **{b['score']}/100 ({b['label']})**. Partes: {parts}."


def a_plan(x: AssetCtx, t: str) -> str:
    h = horizon_in(t, x.horizon)
    if x.held and x.held.get("exit") and not has(t, r"se (eu )?comprar", r"para comprar", r"entrar"):
        ex, cur = x.held["exit"], x.held.get("currency") or x.ccy
        adv = (x.held.get("advice") or {})
        return (f"{x.title}, a tua posição: **{adv.get('label', 'Manter')}**. {adv.get('reason', '')}\n"
                f"• Vender com prejuízo se descer a **{n(ex['stop'])} {cur}** ({p(ex['stop_pct'])}): {ex['stop_why']}.\n"
                f"• Vender com lucro se subir a **{n(ex['target'])} {cur}** ({p(ex['target_pct'])}): {ex['target_why']}.\n"
                f"• {ex['mode_text']}")
    from .decision import decide  # o plano de compra é o dos Hot Assets: não há outro

    dec = decide(x.s, x.sym, h)
    if dec["state"] != "hot":
        return f"{x.title}: **{dec['word']}.** {dec['text']}"
    lv = dec["levels"]
    return (f"{x.title}: **Comprar** (Hot Asset n.º {dec['rank']}, nota {dec['score']}).\n"
            f"• Compra perto de **{n(lv['entry'])} {x.ccy}**.\n"
            f"• Vende tudo com lucro a **{n(lv['take2'])} {x.ccy}** ({p(lv['take2_pct'])}).\n"
            f"• Vende tudo com perda se descer a **{n(lv['stop'])} {x.ccy}** ({p(lv['stop_pct'])}).\n"
            f"• Se nada disto acontecer até {lv['until']}, vende e espera pelo próximo Hot Asset.")
    pl = strategy.plan(x.s, x.sig, h, x.pv, tech=dict(x.tech))
    if not pl.get("available"):
        return f"{x.title}: ainda não tenho preço para montar o plano."
    head = f"{x.title}, plano para **{H_PT[h]}** ({pl['span']})"
    if x.v["signal"] != "BUY":
        head += ". Atenção: neste momento a análise **não é de compra**"
    return head + ":\n" + "\n".join(f"{i}. {r}" for i, r in enumerate(pl["rules"], 1)) + \
        (f"\nO prazo que melhor serve este ativo agora: **{pl['best_label'].lower()}**." if pl["best_horizon"] != h else "")


def a_amount(x: AssetCtx, t: str) -> str:
    h = horizon_in(t, x.horizon)
    pl = strategy.plan(x.s, x.sig, h, x.pv, tech=dict(x.tech))
    if not pl.get("amount"):
        return (f"{x.title}: para {H_PT[h]}, a proteção fica {p(abs(pl.get('stop_pct') or 0), 1, False)} abaixo do preço. "
                "Indica o dinheiro disponível na Carteira e eu calculo o montante máximo.")
    return (f"{x.title}, {H_PT[h]}: investe no máximo **{n(pl['amount'])} €**. Se o preço descer até à proteção "
            f"({n(pl['stop'])} {pl['currency']}, {p(pl['stop_pct'])}), perdes cerca de {n(pl['max_loss'])} €.")


def a_where(x: AssetCtx, t: str) -> str:
    from . import eulistings, markets

    if x.crypto:
        return f"{x.title} negoceia 24 horas por dia, todos os dias. Na app o preço aparece em euros, ao câmbio do BCE."
    eu = eulistings.eu_symbol(x.s, x.sym) if hasattr(eulistings, "eu_symbol") else None
    st = markets.state(markets.exchange_code(x.sym, "stock"))
    out = f"{x.title} está cotada na bolsa dos EUA ({(st or {}).get('text', '')})."
    if eu:
        st2 = markets.state(markets.exchange_code(eu, "stock"))
        out += f" Também podes comprar em euros: **{eu}** ({(st2 or {}).get('text', '')})."
    else:
        out += " Não encontrei uma cotação em euros numa bolsa europeia; compra-se em dólares."
    return out


def a_company(x: AssetCtx, t: str) -> str:
    from .profiles import describe

    f = x.fund
    out = f"{x.title}: {describe(x.sym, x.name, f, x.crypto)}"
    if not x.crypto and f.get("revenue"):
        out += f" Vendas de {big(f['revenue'])} US$ por ano."
    return out


def a_position(x: AssetCtx, t: str) -> str:
    h = x.held
    if not h:
        return f"{x.title}: não tens esta posição na carteira."
    adv = h.get("advice") or {}
    return (f"{x.title}, a tua posição: {n(h['quantity'], 6).rstrip('0').rstrip(',')} unidades compradas a {n(h.get('avg_cost'))} {h.get('currency')} em média. "
            f"Valem **{n(h.get('value_base'))} €**, {'ganho' if (h.get('unrealized_base') or 0) >= 0 else 'perda'} de "
            f"**{n(abs(h.get('unrealized_base') or 0))} €** ({p(h.get('unrealized_pct'))}). Indicação: **{adv.get('label', 'Manter')}**.")


ASSET_ATTRS = [
    ("plan", (r"quando (e que )?(devo |eu )?(vend|compr|sai|entr|realiz)", r"plano", r"estrategia", r"stop", r"prejuizo", r"a que preco (vend|compr)", r"ponto de (saida|entrada)", r"vender com lucro", r"alvo de venda"), a_plan),
    ("amount", (r"quanto (devo )?(investir|meter|por|comprar|aplicar)", r"montante", r"quanto dinheiro"), a_amount),
    ("position", (r"(minha|meu|tenho) .*posic", r"quanto (ganhei|perdi|ganho|perco)", r"estou a (ganhar|perder)", r"comprei"), a_position),
    ("score", (r"\bnota\b", r"aconselhavel", r"\bscore\b", r"pontua"), a_score),
    ("analysts", (r"analista", r"preco.?alvo", r"\balvo\b", r"recomendac", r"previs"), a_analysts),
    ("earnings", (r"resultados", r"earnings", r"apresenta contas", r"trimestr"), a_earnings),
    ("chart", (r"\brsi\b", r"\bmacd\b", r"media(s)? (movel|de)", r"grafico", r"tecnic", r"tendencia", r"suporte", r"resistencia", r"bollinger", r"\badx\b", r"maximo", r"minimo", r"52"), a_chart),
    ("value", (r"\bp/?e\b", r"preco.?lucro", r"\bcara\b", r"\bcaro\b", r"barat", r"avalia", r"valuation", r"multiplo", r"\bpeg\b", r"ebitda", r"margem", r"divida", r"capitaliza", r"market cap", r"oferta", r"supply", r"circula", r"vale a empresa", r"valor da empresa", r"\broe\b"), a_value),
    ("risk", (r"risco", r"volatil", r"seguro", r"arriscad", r"oscila"), a_risk),
    ("change", (r"subiu", r"desceu", r"caiu", r"variou", r"variac", r"quanto (subiu|caiu|valorizou|desvalorizou)", r"desempenho", r"rendeu"), a_change),
    ("where", (r"onde (posso )?compr", r"\bbolsa\b", r"xetra", r"euros?\b", r"horario", r"\babre\b", r"\bfecha\b", r"em euros"), a_where),
    ("company", (r"o que (e|faz) (a|o)", r"quem (e|sao)", r"fala-me (da|do|sobre)", r"sobre a empresa", r"o que vende", r"setor", r"industria", r"trabalhadores", r"empregados", r"vendas anuais", r"receita"), a_company),
    ("price", (r"preco", r"cota", r"quanto (custa|vale|esta)", r"valor atual"), a_price),
]


def asset_attr(t: str) -> tuple[str, object] | None:
    for key, pats, fn in ASSET_ATTRS:
        if has(t, *pats):
            return key, fn
    return None


# ------------------------------------------------------------------ perguntas sobre a app
FAQ = [
    ((r"nota de compra", r"\bnota\b.*(calcul|significa|funciona)", r"o que e a nota"),
     "A **nota de compra (0–100)** diz quão aconselhável é comprar agora, para o prazo que escolheste. Junta: a opinião dos agentes que mais contam nesse prazo (40%), a confirmação das notícias por fontes independentes (25%), a margem para subir face ao que pode descer (20%) e o risco (15%). 75+ = muito aconselhável; 60–74 aconselhável; 45–59 razoável. Um ativo com sinal de venda nunca passa de 40. Serve para comparar; não é uma probabilidade garantida."),
    ((r"prazo", r"curto.*medio.*longo"),
     "O **prazo** muda o plano: **curto** (dias a 4 semanas) dá mais peso às notícias e ao gráfico e tem a proteção mais perto; **médio** (1 a 6 meses) usa a opinião de todos os agentes; **longo** (6 meses a anos) dá mais peso ao valor da empresa, potencial e previsões, com mais espaço para oscilar. Escolhe-se em Hoje e também define os níveis de venda das tuas posições."),
    ((r"nive(l|is) de venda", r"protecao", r"vender se descer", r"vender se subir", r"como (sao|e) calculad"),
     "Cada posição tem dois níveis: **vender se descer a X** (proteção) e **vender se subir a Y** (alvo). Vêm do gráfico de agora (oscilação diária, suportes, resistências, máximos) e da análise atual, e são recalculados a cada 15 segundos. A proteção nunca desce: sobe para guardar o ganho. Ao chegar ao alvo, se a análise continuar forte, o alvo sobe; se não, a indicação passa a vender."),
    ((r"agentes", r"como (a app|funciona a analise|analisa)", r"metodologia"),
     "A análise é feita por uma **equipa de agentes**: Notícias (centenas de notícias de todo o mundo, 30%), Verificador (quantas fontes diferentes confirmam), Valor da empresa (20%), Potencial (15%), Previsões dos analistas (10%), Gráfico (15%), Mercado (10%) e Risco (que pode travar uma compra). O Coordenador junta tudo: sinal forte só com a maioria a favor e nada claramente contra."),
    ((r"faisca", r"assistente", r"chatbot", r"boneco"),
     "Sou a **Faísca**: fico no canto de todas as páginas, aviso quando há algo para fazer (vender, reforçar, comprar) e respondo a perguntas sobre ativos, a tua carteira, o mercado e a app, sempre com os dados da app. A minha cara muda: contente com compras fortes, preocupada quando há algo para vender."),
    ((r"atualiz", r"versao nova", r"reiniciar"),
     "As notícias e a análise atualizam-se sozinhas enquanto a app está aberta (e no botão **Atualizar**). Depois de uma atualização da app, basta clicar no ícone da Faísca: a app deteta a versão nova e reinicia sozinha."),
    ((r"iphone", r"telemovel", r"ecra principal"),
     "No **iPhone** (mesma rede Wi-Fi do Mac): em Ajustes → Abrir no iPhone lê o código QR, entra com a tua conta e no Safari toca em Partilhar → Adicionar ao ecrã principal. O Mac tem de estar ligado com a app a correr."),
    ((r"registar", r"adicionar (uma )?compra", r"como (compro|registo)", r"vendi"),
     "Para registar uma compra ou venda vai a **Carteira → Registar compra ou venda**: escolhe o ativo, a bolsa onde compraste (EUA ou europeia, em euros), a quantidade, o preço e a data. A app não executa ordens: compras na tua corretora e registas aqui."),
    ((r"dinheiro disponivel", r"cash", r"liquidez"),
     "Em **Carteira → Dinheiro disponível para investir** indicas quanto tens para investir. A app reparte esse valor pelas melhores oportunidades (no máximo 25% da carteira em cada) e usa-o para calcular o montante máximo de cada plano."),
    ((r"taxa de acerto", r"acerta", r"fiavel", r"precisao", r"resultados da app"),
     "A taxa de acerto real está em **Resultados**: cada sinal de comprar ou vender é avaliado 5 dias úteis depois (comprar acerta se o preço subir, vender se descer). Os primeiros números aparecem quando houver sinais avaliados suficientes."),
    ((r"fontes", r"de onde (vem|vêm) as noticias", r"noticias de onde"),
     "As notícias vêm de dezenas de fontes gratuitas de todo o mundo: CNBC, Bloomberg, Financial Times, Wall Street Journal, BBC, Reuters (via Google Notícias), Nikkei Asia, Economic Times, CoinDesk, Cointelegraph, The Block e outras, mais o Google Notícias em 4 regiões e o Yahoo Finance. A app junta as que falam do mesmo facto e conta quantas fontes diferentes o confirmam."),
    ((r"top 10", r"top10", r"listas"),
     "O **Top 10** tem 10 ações e 10 criptomoedas sempre acompanhadas (ficha com no máximo 1 hora). As listas podem ser alteradas em Ajustes."),
    ((r"bolsa europeia", r"euros ou dolares", r"precos em euros", r"bolsa americana"),
     "No topo podes ver os preços na **bolsa europeia (€)** ou na **americana (US$)**. Na europeia, cada ação aparece com a cotação em euros (Xetra de preferência); ações só cotadas nos EUA ficam em dólares; cripto em euros ao câmbio do BCE. Se compraste na Xetra, o ganho é calculado com o preço da Xetra, em tempo real."),
    ((r"cripto", r"criptomoedas") ,
     "As **criptomoedas** são analisadas como as ações: notícias próprias (ETFs, grandes compradores, liquidações, ataques), dimensão e oferta, atividade dos programadores, gráfico e o mercado cripto (Bitcoin, medo/ganância). Em Hoje há a secção Cripto; as 29 cripto da app são analisadas pelo menos de 2 em 2 horas."),
    ((r"executa", r"faz (as )?compras", r"corretora", r"ordens"),
     "A app **não executa ordens**: diz-te o que fazer e quando. As compras e vendas fazes na tua corretora e depois registas na Carteira."),
]


def faq(t: str) -> str | None:
    best, score = None, 0
    for pats, ans in FAQ:
        hits = sum(1 for x in pats if re.search(x, t))
        if hits > score:
            best, score = ans, hits
    return best
