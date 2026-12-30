"""Assistente da app: responde a perguntas em português com os dados dos agentes, das notícias e da carteira.

Funciona sem IA paga: percebe a intenção da pergunta (um ativo, a carteira, onde investir, notícias, comparar,
o mercado, conceitos) e monta a resposta com as análises da app. Se um ativo ainda não tiver análise recente,
analisa-o na hora. Se houver uma IA configurada em Ajustes, essa IA reescreve a resposta de forma livre,
usando apenas estes dados (nunca inventa números).
"""
from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from datetime import timedelta

from sqlalchemy import select

from ..db import session_scope
from ..models import Asset, NewsArticle, Signal, SymbolDirectory, utcnow
from . import eulistings, macro, plan
from .agents import market_agent
from .pipeline import _latest_signal, analyse_asset, market_verdict
from .prices import daily_ohlcv, get_asset, get_state
from .universe import CRYPTO
from .technicals import compute as tech_compute

log = logging.getLogger(__name__)

ALIASES = {
    "google": "GOOGL", "alphabet": "GOOGL", "facebook": "META", "meta": "META", "nvidia": "NVDA", "apple": "AAPL",
    "microsoft": "MSFT", "amazon": "AMZN", "tesla": "TSLA", "netflix": "NFLX", "broadcom": "AVGO", "jpmorgan": "JPM",
    "jp morgan": "JPM", "amd": "AMD", "intel": "INTC", "palantir": "PLTR", "coca cola": "KO", "coca-cola": "KO",
    "berkshire": "BRK-B", "walmart": "WMT", "disney": "DIS", "nike": "NKE", "visa": "V", "mastercard": "MA",
    "oracle": "ORCL", "salesforce": "CRM", "adobe": "ADBE", "uber": "UBER", "airbnb": "ABNB", "spotify": "SPOT",
    "anthropic": "ANT", "openai": "OPENAI", "s&p": "SPY", "sp500": "SPY", "s&p 500": "SPY", "palo alto": "PANW",
    "mcdonalds": "MCD", "mc donalds": "MCD", "pfizer": "PFE", "boeing": "BA", "ferrari": "RACE", "asml": "ASML",
    "bitcoin": "BTC", "ethereum": "ETH", "ether": "ETH", "solana": "SOL", "ripple": "XRP", "dogecoin": "DOGE",
    "cardano": "ADA", "chainlink": "LINK", "avalanche": "AVAX", "litecoin": "LTC", "binance": "BNB", "polkadot": "DOT",
}
STOP = {"A", "O", "E", "OS", "AS", "UM", "UMA", "DE", "DA", "DO", "EM", "NO", "NA", "SE", "OU", "EU", "TU", "ME", "TE",
        "QUE", "COM", "POR", "PARA", "MAS", "MEU", "MINHA", "DEVO", "IA", "AI", "OK", "EUA", "USD", "EUR", "PT", "UE", "ETF",
        "RSI", "MACD", "ADX", "PEG", "PE", "ROE", "VIX", "ATR", "OBV", "EBITDA", "EV", "CEO", "IPO", "HOJE", "AGORA"}

PT_WORDS = set("""ano anos dia dias mes meses sol bem mal sim nao que qual quais com sem por para pelo pela mais menos muito pouco
hoje ontem agora tudo nada isto isso esta este essa esse ela ele eles elas meu minha teu tua seu sua vou vai ver tem ter ser foi era
como onde quando porque quanto quanta caro cara barato barata alto alta baixo baixa forte fraco boa bom best top sobe desce cai caiu
alvo nota risco preco valor grafico media rsi macd peg roe vix etf app ajuda dar das dos nas nos uma uns umas outro outra""".split())

GLOSSARY = {
    "rsi": "O **RSI** (Índice de Força Relativa) mede, de 0 a 100, se um ativo subiu ou desceu depressa demais nas últimas 14 sessões. Acima de 70 está \"sobrecomprado\" (pode corrigir); abaixo de 30 está \"sobrevendido\" (pode recuperar).",
    "macd": "O **MACD** compara duas médias do preço (12 e 26 dias). Quando cruza a sua linha de sinal para cima é um sinal técnico de compra; para baixo, de venda. Mostra se o movimento está a ganhar ou a perder força.",
    "adx": "O **ADX** mede a força de uma tendência (não a direção). Acima de 25 a tendência é forte; abaixo de 20 o preço anda sem rumo.",
    "bollinger": "As **Bandas de Bollinger** são um canal à volta da média de 20 dias. Quando o preço sai do canal, o movimento está esticado e costuma acalmar.",
    "media de 200": "A **média de 200 dias** é o preço médio dos últimos ~10 meses. Acima dela, a tendência de longo prazo é de subida; abaixo, de descida. É dos indicadores mais seguidos pelos profissionais.",
    "cruz dourada": "A **cruz dourada** acontece quando a média de 50 dias passa para cima da de 200: sinal de mudança para tendência de subida. O contrário é a \"cruz da morte\".",
    "p/e": "O **P/E** (preço/lucro) diz quantos anos de lucros atuais custa a ação. 15 é barato, 25 é normal, acima de 40 é caro — mas empresas que crescem muito justificam P/E mais altos.",
    "peg": "O **PEG** é o P/E dividido pelo crescimento dos lucros. Abaixo de 1 a ação está barata para o que cresce; entre 1 e 2 está num valor justo; acima de 2 está cara.",
    "ev/ebitda": "O **EV/EBITDA** compara o valor total da empresa (incluindo a dívida) com os lucros operacionais. Abaixo de 10 é barato; acima de 20 é exigente.",
    "roe": "O **ROE** (rentabilidade do capital) diz quanto lucro a empresa gera por cada 100 € dos acionistas. Acima de 15–20% é muito bom.",
    "vix": "O **VIX** é o \"índice do medo\" de Wall Street. Abaixo de 15 os mercados estão calmos; acima de 25 há medo; acima de 30 há pânico.",
    "protecao": "O **nível de proteção** é o preço a partir do qual a app manda vender para limitar a perda (custo médio −10% nas ações, −15% nas cripto, ou mais alto se a análise o indicar).",
    "sinal forte": "Um **sinal forte** exige que a maioria das análises (notícias, valor, potencial, previsões e gráfico) aponte no mesmo sentido e que nenhuma aponte claramente ao contrário. Um **sinal fraco** é só a inclinação, sem maioria.",
    "certeza": "A **certeza** (0–100) junta a confiança da análise e a força do sinal. Não é uma probabilidade garantida: a taxa de acerto real está em Resultados.",
    "diversificar": "**Diversificar** é não pôr os ovos todos no mesmo cesto. A app nunca sugere pôr mais de 25% da carteira num só ativo.",
    "etf": "Um **ETF** é um fundo que se compra como uma ação e que replica um índice (ex.: S&P 500). É a forma mais simples de diversificar.",
    "dividendo": "Um **dividendo** é a parte do lucro que a empresa paga aos acionistas, normalmente a cada trimestre.",
    "medo e ganancia": "O **índice de medo/ganância** das cripto vai de 0 (medo extremo) a 100 (ganância extrema). Historicamente, o medo extremo tem sido boa altura para entrar a longo prazo, e a ganância extrema boa altura para ter cuidado.",
}


def _num(x: float, d: int = 2) -> str:
    """Número à portuguesa: 1 234,56."""
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",").replace("-", "−")


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _has(n: str, *words: str) -> bool:
    return any(re.search(rf"\b{re.escape(w)}", n) for w in words)


def find_assets(s, message: str) -> list[str]:
    """Ativos referidos na pergunta: tickers (NVDA, BTC) e nomes (nvidia, bitcoin, palo alto)."""
    n = _norm(message)
    found: list[str] = []
    for name, sym in sorted(ALIASES.items(), key=lambda x: -len(x[0])):
        if re.search(rf"\b{re.escape(name)}\b", n) and sym not in found:
            found.append(sym)
    for tok in re.findall(r"\b[A-Za-z]{1,5}(?:\.[A-Za-z]{1,2})?\b", message):
        up = tok.upper()
        if up in STOP or up in found or (tok != up and len(tok) < 3):
            continue
        if tok != up and up not in CRYPTO:
            # em minúsculas ("nvda") só conta se for um ativo que a app acompanha e não for uma palavra portuguesa
            if len(tok) < 3 or _norm(tok) in PT_WORDS or not get_asset(s, up):
                continue
        if up in CRYPTO or get_asset(s, up) or s.scalar(select(SymbolDirectory.symbol).where(SymbolDirectory.symbol == up)):
            found.append(up)
    if not found:  # nomes de empresas do diretório (ex.: "palantir", "edison")
        from .news import _get_name_index

        idx = _get_name_index(s)
        words = re.findall(r"[a-z0-9&]+", n)
        for k in (3, 2, 1):
            for i in range(len(words) - k + 1):
                key = " ".join(words[i:i + k])
                if len(key) >= 4 and key in idx and idx[key] not in found:
                    found.append(idx[key])
    return found[:3]


def _asset_type(sym: str) -> str:
    return "crypto" if sym in CRYPTO else "stock"


async def ensure_fresh(sym: str, max_age_min: int = 60) -> Signal | None:
    """Análise recente do ativo; se não houver (ou tiver mais de 1 hora), analisa agora."""
    with session_scope() as s:
        a = get_asset(s, sym)
        parent = eulistings.parent_of(s, sym) if a and "." in sym else None
        if parent:
            sym = parent
            a = get_asset(s, sym)
        sg = _latest_signal(s, a.id) if a else None
        fresh = sg and utcnow() - sg.created_at < timedelta(minutes=max_age_min)
        typ = a.asset_type if a else _asset_type(sym)
    if not fresh:
        try:
            await asyncio.wait_for(analyse_asset(sym, typ, always=True), timeout=90)
        except Exception as e:  # noqa: BLE001
            log.info("assistente: análise de %s falhou: %s", sym, e)
    with session_scope() as s:
        a = get_asset(s, sym)
        sg = _latest_signal(s, a.id) if a else None
        if sg:
            s.expunge(sg)
        return sg


def _headlines(s, sym: str, k: int = 4) -> list[dict]:
    since = utcnow() - timedelta(days=4)
    rows = s.scalars(select(NewsArticle).where(NewsArticle.published_at >= since).order_by(NewsArticle.published_at.desc()).limit(3000))
    out = []
    for a in rows:
        if sym in (a.tickers or []):
            out.append({"title": a.title, "url": a.url, "publisher": a.publisher, "at": a.published_at})
            if len(out) >= k:
                break
    return out


def _agent_lines(sig: Signal) -> list[str]:
    ags = [a for a in (sig.metrics or {}).get("agents") or [] if a.get("id") != "coordinator"]
    return [f"• **{a['name']}** ({a['label']}): {a['summary']}" for a in ags]


def _sim_text(d: dict) -> str:
    """Resposta do simulador em texto: quanto em cada ativo, reserva e cenários."""
    lines = [f"**Com {_num(d['amount'], 0)} € (perfil {d['profile'].lower()}, {d['n']} ativos):**"]
    if not d["steps"]:
        what = {"crypto": "Nenhuma criptomoeda", "stock": "Nenhuma ação"}.get(d.get("universe"), "Nenhum ativo")
        lines.append(f"{what} tem agora nota suficiente para o perfil {d['profile'].lower()}. O dinheiro fica em reserva; "
                     "a app volta a analisar ao longo do dia e a Faísca avisa quando surgir uma boa compra.")
        return "\n\n".join(lines)
    for x in d["steps"]:
        crypto = x.get("asset_type") == "crypto"
        units = float(x.get("units") or 0)
        cur = {"USD": " US$", "EUR": " €"}.get(x.get("currency") or "", "")
        if units:
            q = _num(units, 0) if units.is_integer() else _num(units, 6 if crypto else 2)
            u = f" (≈ {q} {'unid.' if crypto else 'ação' if units == 1 else 'ações'})"
        else:
            u = ""
        lines.append(f"• **{x['symbol']}**: {_num(x['amount'])} €{u}, nota {x.get('score')}/100. "
                     f"Vender com perda a {_num(x['stop'])}{cur} ou com lucro a {_num(x['target'])}{cur}.")
    lines.append(f"Investir agora **{_num(d['invested'])} €** e guardar **{_num(d['reserve'])} €** de reserva.")
    lines.append(f"Se correr mal (todas as proteções atingidas): {_num(d['max_loss'])} €. Se correr bem (todos os alvos): +{_num(d['max_gain'])} €.")
    lines += [f"_{x}_" for x in d["notes"]]
    lines.append("Para mudar o montante, o número de ativos ou o perfil, abre **Plano → Tenho dinheiro para investir**.")
    return "\n".join(lines[:1]) + "\n" + "\n".join(lines[1:])


def _conclusion(sig: Signal) -> str:
    """Conclusão da análise sem repetir a palavra da decisão, que já vem na linha de cima."""
    rep = (sig.metrics or {}).get("report") or []
    txt = next((r["text"] for r in rep if r.get("id") == "conclusion"), sig.main_reason or "")
    txt = re.sub(r"^(Comprar|Vender|Manter)(,? com sinal (fraco|forte))?[.:]\s*", "", txt or "").strip()
    return txt[:1].upper() + txt[1:]


def _word(v: dict) -> str:
    return f"{'Comprar' if v['signal'] == 'BUY' else 'Vender'} (sinal {v['strength']}, certeza {round(v['certainty'])}/100)"


FOLLOW = re.compile(r"^(e (a|o|os|as)\b|e sobre|e quanto|e o |e a |dela|dele|isso|essa|esse|nessa|nesse)|\b(dela|dele|desta|deste|dessa|desse)\b")


def _list_answer(s, n: str, horizon: str, pv: float | None) -> dict | None:
    """Listas: melhores, para vender, mais baratas, maior potencial, menor risco (ações, cripto ou ambas)."""
    from . import assistant_kb as kb
    from .buyscore import compute as bscore
    from .pipeline import certainty, current_signals

    kind = None
    if re.search(r"melhor|top|comprar|investir|invisto|aposta|oportunidad|recomend", n):
        kind = "best"
    if re.search(r"pior|vender|a evitar|evitar|cair|perigos", n):
        kind = "sell"
    if re.search(r"barat", n):
        kind = "cheap"
    if re.search(r"potencial|mais (pode )?subir|maior (subida|alvo)", n):
        kind = "potential"
    if re.search(r"menos risco|menor risco|mais segur|seguras?|conservador", n):
        kind = "safe"
    if not kind:
        return None
    want = "crypto" if re.search(r"cripto|moedas|coins?\b", n) else "stock" if re.search(r"acoes|acao|empresas|bolsa", n) else None
    cutoff = utcnow() - timedelta(hours=26)
    sigs = [x for x in current_signals(s) if x.created_at >= cutoff and (want is None or (x.asset_type == "crypto") == (want == "crypto"))
            and x.symbol not in ("SPY",)]
    rows = []
    for x in sigs:
        v = market_verdict(x)
        rows.append((x, v))
    label = {"best": "As melhores compras agora", "sell": "Os que a análise manda evitar ou vender", "cheap": "As ações mais baratas (P/E)",
             "potential": "Os de maior potencial de subida", "safe": "As compras com menor risco"}[kind]
    lines = []
    if kind == "best":  # as mesmas dos Hot Assets, pela mesma ordem e com a mesma nota
        from .decision import HZ_PT, hot_index

        idx = hot_index(s, horizon)
        seen, picks = set(), []
        for sym_, v_ in idx.items():
            o = v_.get("item")
            if not o or o["symbol"] in seen or (want and o["type"] != want):
                continue
            seen.add(o["symbol"])
            picks.append((v_["rank"], o))
        picks.sort(key=lambda r: (r[1]["type"] != "stock", r[0]))
        label = f"Os Hot Assets de agora (prazo {HZ_PT[horizon]})" if picks else "Agora nenhuma compra passa no teste: melhor esperar"
        for rank, o in picks[:6]:
            lv = o["levels"]
            lines.append(f"• **{o['symbol']}** (n.º {rank} em {'cripto' if o['type'] == 'crypto' else 'ações'}): nota **{o.get('score')}/100** · "
                         f"vende tudo a {kb.p(lv['take2_pct'])} · stop {kb.p(lv['stop_pct'])}")
    elif kind == "sell":
        cand = sorted([(x, v) for x, v in rows if v["signal"] == "SELL"], key=lambda r: certainty(r[0]) if r[1]["strength"] == "forte" else r[1]["certainty"], reverse=True)
        lines = [f"• **{x.symbol}**: vender, sinal {v['strength']}, certeza {round(v['certainty'])}/100" for x, v in cand[:6]]
    elif kind == "cheap":
        cand = []
        for x, v in rows:
            if x.asset_type == "crypto":
                continue
            f = get_state(s, f"fund:{x.symbol}") or {}
            if (f.get("trailing_pe") or 0) > 0:
                cand.append((f["trailing_pe"], x, v, f))
        cand.sort(key=lambda r: r[0])
        lines = [f"• **{x.symbol}**: P/E {kb.n(pe, 1)}" + (f", PEG {kb.n(f.get('peg'), 2)}" if f.get("peg") else "") + f" · análise: {'comprar' if v['signal'] == 'BUY' else 'vender'} ({v['strength']})" for pe, x, v, f in cand[:6]]
    elif kind == "potential":
        cand = []
        for x, v in rows:
            f = get_state(s, f"fund:{x.symbol}") or {}
            from .models import Quote as _Q  # noqa: F401
            if x.asset_type != "crypto" and f.get("target_mean") and x.ref_price:
                cand.append(((f["target_mean"] / x.ref_price - 1) * 100, x, f"preço-alvo dos analistas {kb.p((f['target_mean'] / x.ref_price - 1) * 100)}"))
            elif x.asset_type == "crypto" and (x.components or {}).get("potential_score") is not None:
                cand.append(((x.components or {})["potential_score"], x, f"potencial {round((x.components or {})['potential_score'])}/100"))
        cand.sort(key=lambda r: r[0], reverse=True)
        lines = [f"• **{x.symbol}**: {why}" for _, x, why in cand[:6]]
    else:
        cand = sorted([(x, v) for x, v in rows if v["signal"] == "BUY"], key=lambda r: (r[0].components or {}).get("risk_agent") or 50)
        lines = [f"• **{x.symbol}**: risco {round((x.components or {}).get('risk_agent') or 50)}/100" for x, v in cand[:6]]
    if not lines:
        return {"text": f"{label}: neste momento não há nenhum que cumpra isto nas análises das últimas 24 horas.", "assets": [], "intent": "lista"}
    syms = [re.search(r"\*\*([A-Z0-9.\-]+)\*\*", l_).group(1) for l_ in lines if re.search(r"\*\*([A-Z0-9.\-]+)\*\*", l_)]
    return {"text": f"**{label}:**\n" + "\n".join(lines), "assets": syms, "intent": "lista"}


async def answer(user_id: str, message: str, portfolio: dict | None = None, history: list[dict] | None = None) -> dict:
    from . import assistant_kb as kb

    n = _norm(message)
    with session_scope() as s:
        syms = find_assets(s, message)
        # pergunta de seguimento ("e o RSI?", "e quanto investir?"): usa o ativo da conversa
        if not syms and history and (FOLLOW.search(n) or (kb.asset_attr(n) and len(n.split()) <= 8)):
            for h in reversed(history[-6:]):
                prev = find_assets(s, h.get("text") or "")
                if prev:
                    syms = prev[:1]
                    break
    horizon = (portfolio or {}).get("horizon") or "medium"
    pv = ((portfolio or {}).get("total_value") or 0) + float((portfolio or {}).get("cash") or 0) or None
    amount = None
    m = re.search(r"(\d[\d\s.]*(?:,\d+)?)\s*(?:€|eur|euros)", n)
    if m:
        try:
            amount = float(m.group(1).replace(" ", "").replace(".", "").replace(",", "."))
        except ValueError:
            amount = None
    out = {"text": "", "assets": [], "sources": [], "intent": ""}

    # a app está a acertar? (ponto de situação diário, com números reais)
    if not syms and re.search(r"acert|correr bem|ir bem|a funcionar bem|resultados da app|ponto de situacao|fiavel|precisao|taxa de acerto|desempenho da app", n):
        from . import hotday

        with session_scope() as s:
            c = hotday.check(s)
        body = "\n".join(f"- {x}" for x in c["lines"]) or "Ainda não há Hot Assets fechados suficientes para medir."
        return out | {"text": f"**{c['headline']}**\n\n{body}\n\nO detalhe e a evolução dia a dia estão em **Resultados**.", "intent": "checkup"}

    # conceitos
    asks_meaning = _has(n, "o que e", "o que sao", "explica", "significa", "como funciona", "que quer dizer", "para que serve")
    for k, v in GLOSSARY.items():
        if re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", n) and (asks_meaning or not syms) and not kb.faq(n):
            return out | {"text": v, "intent": "glossario"}
    # perguntas sobre a própria app
    if not syms and (asks_meaning or _has(n, "app", "aplicacao", "faisca", "como uso", "como funciona", "como faco", "como registo")):
        f = kb.faq(n)
        if f:
            return out | {"text": f, "intent": "app"}

    # comparar
    if len(syms) >= 2 and _has(n, "compar", "vs", "versus", "ou ", "melhor entre", "qual e melhor", "qual a melhor", "qual compro"):
        from .buyscore import compute as bscore

        lines, best = [], None
        for x in syms[:3]:
            sg = await ensure_fresh(x)
            if not sg:
                lines.append(f"• **{x}**: não consegui analisar agora.")
                continue
            from .decision import decide

            with session_scope() as s:
                dec = decide(s, sg.symbol, horizon)
            lines.append(f"• **{x}**: {dec['word']}. {dec['text']}")
            sc = dec.get("score") if dec["state"] == "hot" else -1
            if best is None or (sc or -1) > best[1]:
                best = (x, sc or -1, dec)
        txt = "Comparação:\n" + "\n".join(lines)
        if best and best[2]["state"] == "hot":
            txt += f"\n\n**Melhor escolha agora: {best[0]}** (Hot Asset, nota {best[1]})."
        elif best:
            txt += "\n\nNenhum está agora nos Hot Assets: melhor esperar ou ver a lista dos Hot Assets."
        return out | {"text": txt, "assets": syms[:3], "intent": "comparar"}

    # um ativo
    if syms:
        sym = syms[0]
        sg = await ensure_fresh(sym)
        if not sg:
            return out | {"text": f"Não encontrei dados suficientes para analisar **{sym}** agora (pode não estar cotado nas fontes gratuitas). Tenta com o ticker americano, por exemplo NVDA ou PANW.", "intent": "ativo"}
        held = next((p for p in (portfolio or {}).get("positions", []) if p.get("is_open") and (p["symbol"] == sym or p.get("parent") == sg.symbol or p["symbol"] == sg.symbol)), None)
        with session_scope() as s:
            sg = s.merge(sg)
            heads = _headlines(s, sg.symbol)
            x = kb.AssetCtx(s, sg, held, horizon, pv)
            attr = kb.asset_attr(n)
            sources = [{"title": h["title"], "url": h["url"], "publisher": h["publisher"]} for h in heads]
            if _has(n, "noticia", "news", "aconteceu", "porque caiu", "porque subiu", "porque esta", "porque sobe", "porque desce"):
                return out | {"text": kb.a_news(x, n, heads), "assets": [sg.symbol], "sources": sources, "intent": "ativo"}
            if attr:
                return out | {"text": attr[1](x, n), "assets": [sg.symbol], "intent": f"ativo:{attr[0]}"}
            v = market_verdict(sg)
            parts = [x.title]
            if held and held.get("advice"):
                adv = held["advice"]
                parts.append(f"**Na tua carteira: {adv['label']}.** {adv['reason']}"
                             + (f" Estás {'a ganhar' if held['unrealized_pct'] >= 0 else 'a perder'} {_num(abs(held['unrealized_pct']), 1)}%." if held.get("unrealized_pct") is not None else ""))
            from .decision import decide

            dec = decide(s, sg.symbol, horizon)
            if not held:
                parts.append(f"**Para quem não tem: {dec['word']}.** {dec['text']}")
            if dec["state"] == "hot" and not held and dec.get("levels"):
                lv = dec["levels"]
                cur = {"USD": " US$", "EUR": " €"}.get(sg.currency or "", "")
                parts.append(f"**Plano (igual ao dos Hot Assets):** compra perto de {kb.n(lv['entry'])}{cur}; vende tudo a {kb.n(lv['take2'])}{cur} "
                             f"({kb.p(lv['take2_pct'])}); stop a {kb.n(lv['stop'])}{cur} ({kb.p(lv['stop_pct'])}); prazo até {lv['until']}.")
            parts.append("**Contexto das análises do dia** (não decidem a compra; a decisão é a de cima):\n" + "\n".join(_agent_lines(sg)))
            parts.append(f"_Análise de {sg.created_at:%d/%m às %H:%M} (UTC). Pergunta-me pelo preço, gráfico, analistas, valor, risco, resultados, plano ou quanto investir. Não é aconselhamento financeiro._")
        return out | {"text": "\n\n".join(p_ for p_ in parts if p_), "assets": [sg.symbol], "sources": sources, "intent": "ativo"}

    # carteira
    if _has(n, "carteira", "portfolio", "portefolio", "minhas posic", "o que tenho", "minhas acoes", "minhas cripto", "meu dinheiro", "ganhei", "perdi", "melhor posic", "pior posic", "investido"):
        if not portfolio or not any(p_.get("is_open") for p_ in portfolio.get("positions", [])):
            return out | {"text": "Ainda não tens posições registadas. Vai a **Carteira → Registar compra ou venda** e a app passa a dizer-te o que fazer com cada uma.", "intent": "carteira"}
        openp = [p_ for p_ in portfolio["positions"] if p_.get("is_open")]
        base = portfolio.get("base_currency", "EUR")
        if _has(n, "melhor posic", "pior posic", "mais ganh", "mais perd", "ganha mais", "perde mais"):
            srt = sorted(openp, key=lambda p_: p_.get("unrealized_pct") or 0, reverse=True)
            b_, w_ = srt[0], srt[-1]
            if len(srt) == 1:
                return out | {"text": f"Só tens uma posição: **{b_['symbol']}** ({kb.p(b_.get('unrealized_pct'))}, {_num(b_.get('unrealized_base') or 0)} {base}).", "assets": [b_["symbol"]], "intent": "carteira"}
            return out | {"text": f"Melhor posição: **{b_['symbol']}** ({kb.p(b_.get('unrealized_pct'))}, {_num(b_.get('unrealized_base') or 0)} {base}).\n"
                                  f"Pior posição: **{w_['symbol']}** ({kb.p(w_.get('unrealized_pct'))}, {_num(w_.get('unrealized_base') or 0)} {base}).",
                          "assets": [b_["symbol"], w_["symbol"]], "intent": "carteira"}
        if _has(n, "quanto (tenho|vale)", "valor da carteira", "ganhei", "perdi", "investido", "rendimento"):
            pct_ = portfolio.get("unrealized_pct") or 0
            return out | {"text": f"A tua carteira vale **{_num(portfolio.get('total_value') or 0)} {base}**. Investiste {_num(portfolio.get('cost_basis_open') or 0)} {base} nas posições abertas: "
                                  f"{'ganho' if pct_ >= 0 else 'perda'} de **{_num(abs(portfolio.get('unrealized') or 0))} {base}** ({kb.p(pct_)}). Realizado (vendas): {_num(portfolio.get('realized') or 0)} {base}."
                                  + (f" Dinheiro disponível: {_num(portfolio.get('cash') or 0)} €." if portfolio.get("cash") else ""), "intent": "carteira"}
        with session_scope() as s:
            pl = plan.build(s, portfolio, base, portfolio.get("cash") or 0)
        pct_ = portfolio.get("unrealized_pct") or 0
        lines = [f"Valor da carteira: **{_num(portfolio.get('total_value') or 0)} {base}**, resultado {'+' if pct_ >= 0 else '−'}{_num(abs(pct_))}%."]
        for a_ in pl["actions"]:
            l_ = f"• **{a_['label']} {a_['symbol']}**: {a_['reason']}"
            if a_.get("exit"):
                l_ += f"\n  Vender se descer a {_num(a_['exit']['stop'])} ou se subir a {_num(a_['exit']['target'])} {a_.get('currency') or ''}."
            if a_.get("replacement"):
                r_ = a_["replacement"]
                l_ += f"\n  → Com esse dinheiro: comprar **{r_['buy']['symbol']}** ({r_['name']})."
            lines.append(l_)
        for c in pl.get("cash_plan") or []:
            lines.append(f"• **Com o dinheiro disponível: comprar {c['buy']['symbol']}** ({c['name']}), {_num(c['amount'])} €.")
        return out | {"text": "\n".join(lines), "assets": [a_["symbol"] for a_ in pl["actions"]], "intent": "carteira"}

    # "tenho X €, onde invisto?": o mesmo simulador do Plano
    if amount and not syms and _has(n, "invest", "invist", "aplic", "meter", "por ", "onde", "comprar", "tenho"):
        risk = "low" if _has(n, "prudente", "seguro", "pouco risco") else "high" if _has(n, "arrojad", "agressiv", "muito risco") else "mid"
        uni = "crypto" if _has(n, "cripto", "crypto", "bitcoin") else "stock" if _has(n, "acoes", "acao", "bolsa") else "all"
        held_syms = {p_["symbol"] for p_ in (portfolio or {}).get("positions", []) if p_.get("is_open")}
        with session_scope() as s:
            sim = plan.simulate(s, (portfolio or {}).get("base_currency", "EUR"), amount, 3, risk, uni, horizon,
                                (portfolio or {}).get("fractional"), held_syms)
        return out | {"text": _sim_text(sim), "assets": [x["analysis_symbol"] for x in sim["steps"]], "intent": "simular"}

    # listas (melhores, vender, baratas, potencial, menos risco)
    with session_scope() as s:
        la = _list_answer(s, n, horizon, pv)
    if la:
        return out | la

    # mercado
    if _has(n, "mercado", "bolsa", "wall street", "noticias", "o que se passa", "o que mexe", "humor", "medo", "vix", "como esta"):
        from .headlines import market_topics

        with session_scope() as s:
            topics = market_topics(s, hours=12) or market_topics(s, hours=36)
        mc = await macro.get()
        with session_scope() as s:
            spy, btc = get_asset(s, "SPY"), get_asset(s, "BTC")
            ms = market_agent(tech_compute(daily_ohlcv(s, spy.id)) if spy else None, "stock", mc)
            mb = market_agent(tech_compute(daily_ohlcv(s, btc.id)) if btc else None, "crypto", mc)
        txt = f"**Ações: {ms['label']}.** {ms['summary']}\n**Cripto: {mb['label']}.** {mb['summary']}"
        if topics:
            txt += "\n\n**O que mexe com o mercado agora:**\n" + "\n".join(f"• **{t_['topic']}**: {t_['text']}." for t_ in topics)
        return out | {"text": txt, "intent": "mercado"}

    f = kb.faq(n)
    if f:
        return out | {"text": f, "intent": "app"}
    return out | {"intent": "ajuda", "text": (
        "Não encontrei isso nos dados da app. Posso responder a:\n"
        "• **Um ativo** (ação ou cripto): \"o que achas da Solana?\", \"preço da Nvidia\", \"RSI do Bitcoin\", \"a Apple está cara?\", "
        "\"alvo dos analistas para a Microsoft\", \"quando vender a Tesla a longo prazo?\", \"quanto investir em ETH?\", \"quando são os resultados da Nvidia?\"\n"
        "• **A tua carteira**: \"quanto ganhei?\", \"qual a minha pior posição?\", \"o que faço com a carteira?\"\n"
        "• **Listas**: \"melhores cripto\", \"ações mais baratas\", \"o que devo evitar\", \"maior potencial\", \"menos risco\"\n"
        "• **O mercado**: \"como está o mercado?\"\n"
        "• **A app e conceitos**: \"como funciona a nota?\", \"o que é o PEG?\", \"como uso no iPhone?\"")}


async def answer_with_ai(user_id: str, message: str, history: list[dict], portfolio: dict | None) -> dict:
    """Resposta da app; se houver uma IA configurada, reescreve-a de forma livre com os mesmos dados."""
    base = await answer(user_id, message, portfolio, history)
    from . import registry

    llm = registry.llm()
    if not llm.configured or base["intent"] == "ajuda" and not history:
        return base
    system = ("És o assistente da app HOT ASSETS AI, em português de Portugal. Responde de forma simples e direta. "
              "Usa APENAS os dados entre <dados>: não inventes números, notícias nem preços. Não garantas resultados. "
              "Se os dados não chegarem para responder, diz isso. Termina com uma recomendação clara quando os dados a suportarem.")
    hist = "\n".join(f"{h.get('role')}: {h.get('text', '')[:600]}" for h in history[-6:])
    try:
        text = await llm.complete_text(system, f"Conversa anterior:\n{hist}\n\nPergunta: {message}\n\n<dados>\n{base['text']}\n</dados>")
        if text.strip():
            return base | {"text": text.strip(), "ai": llm.model_id}
    except Exception as e:  # noqa: BLE001
        log.info("assistente: IA indisponível (%s); resposta da app", e)
    return base


def companion(pl: dict) -> dict:
    """O que o boneco diz sozinho: a ação mais urgente da carteira, ou as melhores compras do momento.

    mood: happy (há compras fortes / comprar mais), calm (nada a fazer), worried (há algo para vender ou trocar).
    """
    acts = pl.get("actions") or []
    opps = pl.get("opportunities") or []
    sell = [a for a in acts if a["action"] in ("SELL", "SWITCH")]
    more = [a for a in acts if a["action"] == "BUY_MORE"]
    if sell:
        a = sell[0]
        rep = (a.get("replacement") or {}).get("buy", {}).get("symbol")
        verb = "vender" if a["action"] == "SELL" else "trocar"
        from .brands import say

        msg = f"Atenção: a minha indicação é {verb} {say(a['symbol'])}." + (f" Com esse dinheiro, comprava {say(rep)}." if rep else "")
        if len(sell) > 1:
            msg += f" Há mais {len(sell) - 1} posição(ões) para rever no Plano."
        chips = [f"Porquê {verb} {a['symbol']}?"] + ([f"O que achas da {rep}?"] if rep else []) + ["O que faço com a minha carteira?"]
        return {"mood": "worried", "message": msg, "chips": chips, "symbols": [a["symbol"]] + ([rep] if rep else []), "link": "/plano"}
    near = [a for a in acts if (a.get("exit") or {}).get("near")]
    for a in near:
        ex, cur = a["exit"], a.get("currency") or ""
        if ex["near"] == "stop":
            return {"mood": "worried", "message": f"{a['symbol']} está perto do nível de venda: se descer a {_num(ex['stop'])} {cur}, a indicação passa a vender.",
                    "chips": [f"O que achas da {a.get('parent') or a['symbol']}?", "O que faço com a minha carteira?"], "symbols": [a["symbol"]], "link": "/plano"}
        return {"mood": "happy", "message": f"{a['symbol']} está perto do alvo de {_num(ex['target'])} {cur}. Se a análise deixar de estar forte quando lá chegar, é altura de vender e garantir o lucro.",
                "chips": [f"O que achas da {a.get('parent') or a['symbol']}?", "O que faço com a minha carteira?"], "symbols": [a["symbol"]], "link": "/plano"}
    if more:
        a = more[0]
        return {"mood": "happy", "message": f"A {a['symbol']} continua forte e ainda tens espaço para reforçar. Vale a pena comprar mais.",
                "chips": [f"Porquê comprar mais {a['symbol']}?", "O que faço com a minha carteira?"], "symbols": [a["symbol"]], "link": "/plano"}
    if opps:
        st = [o for o in opps if o.get("type") == "stock"]
        cx = [o for o in opps if o.get("type") and o.get("type") != "stock"]
        def _p(o):
            return f" (nota {o['score']})" if o.get("score") is not None else ""
        if st or cx:
            parts = []
            if st:
                parts.append(f"Em ações, o n.º 1 é {st[0]['symbol']}{_p(st[0])}")
            if cx:
                parts.append(f"em cripto, {cx[0]['symbol']}{_p(cx[0])}" if st else f"Em cripto, o n.º 1 é {cx[0]['symbol']}{_p(cx[0])}")
            names = [o["symbol"] for o in (st[:1] + cx[:1])]
            return {"mood": "happy", "message": "; ".join(parts) + ".",
                    "chips": [f"O que achas da {names[0]}?", "Onde invisto 500 €?", "Como está o mercado?"], "symbols": names, "link": "/"}
        names = [o["symbol"] for o in opps[:3]]
        return {"mood": "happy", "message": f"Há {len(opps)} Hot Asset{'s' if len(opps) > 1 else ''} agora. O n.º 1 é {names[0]}"
                + (f"; a seguir, {', '.join(names[1:])}." if len(names) > 1 else "."),
                "chips": [f"O que achas da {names[0]}?", "Onde invisto 500 €?", "Como está o mercado?"], "symbols": names, "link": "/"}
    held = sum(1 for a in acts)
    msg = ("Nada urgente: as tuas posições estão para manter e não há compras fortes. Esperar também é uma decisão."
           if held else "Agora nenhuma compra passa no teste. Quando aparecer um Hot Asset, aviso-te aqui.")
    return {"mood": "calm", "message": msg, "chips": ["Como está o mercado?", "O que faço com a minha carteira?", "O que é o RSI?"], "symbols": [], "link": None}
