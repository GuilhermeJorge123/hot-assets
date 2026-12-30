"""Dados DEMONSTRATIVOS para testar a interface sem chaves de API.

Todos os registos têm is_demo=True, tickers terminados em "-DEMO" e só são mostrados com DEMO_MODE=true
(a interface mostra uma faixa "DADOS DEMONSTRATIVOS"). Nunca são usados no pipeline real.
Uso:  python -m app.demo seed   |   python -m app.demo purge
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from .db import init_engine, session_scope
from .models import (Asset, NewsArticle, NewsEvent, PriceBar, Quote, Report, Signal, SignalEvaluation, Transaction,
                     utcnow)
from .services import evaluation
from .services.evaluation import ensure_evaluation_row
from .services.market import add_sessions, is_trading_day, last_session_date, session_open_utc
from .services.news import url_hash
from .services.scoring import active_methodology, compute_signal

DEMO = [
    ("AURA-DEMO", "Aurora Semicondutores (DEMO)", "stock", 182.0, 0.024),
    ("NOVA-DEMO", "Nova Robotics (DEMO)", "stock", 64.5, 0.031),
    ("HELI-DEMO", "Helios Energia (DEMO)", "stock", 41.2, 0.022),
    ("ORCA-DEMO", "Orca Biotech (DEMO)", "stock", 23.8, 0.045),
    ("VECT-DEMO", "Vector Pagamentos (DEMO)", "stock", 118.4, 0.018),
    ("MERI-DEMO", "Meridian Retalho (DEMO)", "stock", 77.1, 0.016),
    ("TITN-DEMO", "Titan Aeroespacial (DEMO)", "stock", 305.0, 0.02),
    ("COIN-DEMO", "Moeda Demo (DEMO)", "crypto", 64000.0, 0.03),
]
CATALYSTS = [
    ("Resultados trimestrais acima do consenso e revisão em alta do guidance", 0.7, "bullish"),
    ("Contrato plurianual com cliente governamental anunciado", 0.6, "bullish"),
    ("Regulador abre investigação às práticas comerciais", -0.6, "bearish"),
    ("Corte de guidance devido a procura mais fraca", -0.7, "bearish"),
    ("Rumor de aquisição citado por fonte anónima", 0.4, "bullish"),
    ("Aprovação de novo produto pela autoridade competente", 0.65, "bullish"),
]


def purge() -> None:
    with session_scope() as s:
        ids = list(s.scalars(select(Asset.id).where(Asset.is_demo.is_(True))))
        sig_ids = list(s.scalars(select(Signal.id).where(Signal.is_demo.is_(True))))
        s.execute(delete(SignalEvaluation).where(SignalEvaluation.signal_id.in_(sig_ids)))
        s.execute(delete(Signal).where(Signal.is_demo.is_(True)))
        s.execute(delete(Transaction).where(Transaction.asset_id.in_(ids)))
        s.execute(delete(PriceBar).where(PriceBar.asset_id.in_(ids)))
        s.execute(delete(Quote).where(Quote.asset_id.in_(ids)))
        s.execute(delete(NewsArticle).where(NewsArticle.is_demo.is_(True)))
        s.execute(delete(NewsEvent).where(NewsEvent.is_demo.is_(True)))
        for r in s.scalars(select(Report)):
            if (r.metrics or {}).get("is_demo"):
                s.delete(r)
        s.execute(delete(Asset).where(Asset.is_demo.is_(True)))


def seed(seed_value: int = 7) -> None:
    rnd = random.Random(seed_value)
    purge()
    now = utcnow()
    last = last_session_date(now)
    with session_scope() as s:
        m = active_methodology(s)
        assets = []
        for sym, name, typ, p0, vol in DEMO:
            a = Asset(symbol=sym, name=name, asset_type=typ, currency="USD", is_demo=True, exchange="DEMO",
                      industry="Demonstração", market_cap=rnd.uniform(2e9, 2e11))
            s.add(a)
            s.flush()
            # barras diárias (passeio aleatório — sintético, apenas para demonstração)
            days = []
            d = last - timedelta(days=420)
            while d <= last:
                if typ == "crypto" or is_trading_day(d):
                    days.append(d)
                d += timedelta(days=1)
            if typ == "crypto":
                days.append(now.date()) if now.date() not in days else None
            price = p0 * rnd.uniform(0.7, 0.9)
            closes = {}
            for d in days:
                o = price
                price = max(1.0, price * (1 + rnd.gauss(0.0006, vol)))
                hi, lo = max(o, price) * (1 + abs(rnd.gauss(0, vol / 3))), min(o, price) * (1 - abs(rnd.gauss(0, vol / 3)))
                s.add(PriceBar(asset_id=a.id, interval="1day", ts=datetime.combine(d, datetime.min.time()), open=o, high=hi,
                               low=lo, close=price, volume=rnd.uniform(2e6, 9e6), source="demo"))
                closes[d] = (o, price)
            # barras intradiárias da última sessão (5 min) e horárias da última semana
            t0 = session_open_utc(last) if typ != "crypto" else now - timedelta(hours=24)
            steps = 78 if typ != "crypto" else 288
            ip = closes[days[-1]][0]
            for k in range(steps):
                o = ip
                ip = ip * (1 + rnd.gauss(0, vol / 9))
                s.add(PriceBar(asset_id=a.id, interval="5min", ts=t0 + timedelta(minutes=5 * k), open=o, high=max(o, ip) * 1.001,
                               low=min(o, ip) * 0.999, close=ip, volume=rnd.uniform(1e4, 9e4), source="demo"))
            bar = s.scalar(select(PriceBar).where(PriceBar.asset_id == a.id, PriceBar.interval == "1day").order_by(PriceBar.ts.desc()).limit(1))
            bar.close = ip
            bar.high, bar.low = max(bar.high, ip), min(bar.low, ip)
            hp = closes[days[-6]][1]
            hourly = []
            for k in range(24 * 8):
                ts = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=24 * 8 - 1 - k)
                o = hp
                hp = hp * (1 + rnd.gauss(0, vol / 5))
                hourly.append([ts, o, max(o, hp) * 1.002, min(o, hp) * 0.998, hp])
            k_scale = ip / hp  # a última barra horária termina exatamente no preço atual
            for ts, o, h, lo, c in hourly:
                s.add(PriceBar(asset_id=a.id, interval="1h", ts=ts, open=o * k_scale, high=h * k_scale, low=lo * k_scale,
                               close=c * k_scale, volume=rnd.uniform(1e5, 9e5), source="demo"))
            prev_close = closes[days[-2]][1]
            s.add(Quote(asset_id=a.id, price=ip, prev_close=prev_close, change_pct=(ip / prev_close - 1) * 100,
                        provider_ts=now - timedelta(seconds=20), received_at=now, source="demo", is_demo=True))
            assets.append((a, closes, days))

        # notícias e sinais ao longo das últimas 3 semanas
        for back in range(21, -1, -1):
            day = now - timedelta(days=back)
            for a, closes, days in rnd.sample(assets, 3 if back else len(assets)):
                title, impact, stance = rnd.choice(CATALYSTS)
                n_sources = rnd.choice([1, 2, 3])
                created = day.replace(hour=14, minute=rnd.randint(0, 59)) if back else now - timedelta(minutes=rnd.randint(5, 300))
                ev = NewsEvent(title=f"{a.name.replace(' (DEMO)', '')}: {title}", tokens=[], tickers=[a.symbol],
                               first_published=created - timedelta(hours=3), last_published=created - timedelta(hours=1),
                               article_count=n_sources, is_demo=True)
                s.add(ev)
                s.flush()
                arts = []
                for j in range(n_sources):
                    pub = ["Reuters", "Bloomberg", "CNBC", "Business Wire", "Benzinga"][j + rnd.randint(0, 2)]
                    url = f"https://example.com/demo/{a.symbol.lower()}/{back}-{j}"
                    art = NewsArticle(url=url, url_hash=url_hash(url + str(rnd.random())), title=f"[DEMO] {ev.title}", publisher=pub,
                                      summary="Notícia fictícia gerada para demonstração da interface.",
                                      published_at=created - timedelta(hours=3 - j), collected_at=created - timedelta(hours=2 - j * 0.5),
                                      provider="demo", tickers=[a.symbol], event_id=ev.id, is_demo=True)
                    s.add(art)
                    s.flush()
                    arts.append(art)
                llm = {"asset_relevant": True, "stance": stance, "news_impact": impact, "sentiment": impact * 0.8,
                       "catalyst_relevance": rnd.uniform(0.5, 0.95), "novelty": rnd.choice(["new", "partially_priced", "new"]),
                       "speculative": "Rumor" in title, "risk_level": rnd.uniform(0.2, 0.7), "horizon": "short"}
                feats = {"bars": 300, "ret_1d": rnd.gauss(0, 2), "ret_5d": rnd.gauss(impact * 4, 3), "ret_20d": rnd.gauss(0, 6),
                         "vol_daily": 2.0, "vol_ann": 32.0, "sma20_dist": rnd.gauss(impact * 3, 2), "rsi14": rnd.uniform(30, 70),
                         "volume_ratio": rnd.uniform(0.8, 3.0)}
                events = [{"credibility": 0.9 - 0.1 * j, "age_h": 2 + j, "articles": 1} for j in range(min(n_sources, 2))]
                res = compute_signal(m, feats, llm, events, "realtime", 1.0)
                d_created = created.date()
                ref = closes.get(d_created, closes[days[-1]])[0]
                direction_word = "valorização" if res["signal"] == "BUY" else "desvalorização" if res["signal"] == "SELL" else "movimento"
                sig = Signal(
                    asset_id=a.id, symbol=a.symbol, asset_type=a.asset_type, version=1, created_at=created,
                    signal=res["signal"], score=res["score"], rank_score=res["rank_score"], direction=res["direction"],
                    strength=res["strength"], evidence_quality=res["evidence_quality"], confidence=res["confidence"],
                    confidence_label=res["confidence_label"], horizon="short", horizon_days=5, ref_price=ref,
                    ref_price_ts=created, ref_price_status="realtime", currency="USD", components=res["components"],
                    model_version="demo", methodology_version=m.version,
                    main_reason=f"{title} (exemplo fictício).",
                    factors=[{"title": "Catalisador", "explanation": f"{title}. Exemplo de fator com evidência associada.", "direction": "+" if impact > 0 else "-", "evidence_ids": [arts[0].id]},
                             {"title": "Momentum", "explanation": "Variação em 5 dias úteis e posição face à média de 20 dias.", "direction": "+" if feats["ret_5d"] > 0 else "-", "evidence_ids": [0]},
                             {"title": "Volume", "explanation": f"Volume {feats['volume_ratio']:.1f}x a média de 20 dias.", "direction": "=", "evidence_ids": [0]}],
                    risks=["Reação do mercado já poderá refletir a notícia.", "Dados fictícios — apenas demonstração."],
                    invalidation=[f"Fecho abaixo de {ref * 0.95:.2f} USD", "Desmentido oficial do catalisador"],
                    conclusion=f"Exemplo DEMONSTRATIVO de sinal {res['signal']}: catalisador com potencial de {direction_word} no curto prazo, com confiança {res['confidence_label'].lower()}.",
                    evidence=[{"id": x.id, "event_id": ev.id, "title": x.title, "publisher": x.publisher, "url": x.url,
                               "published_at": x.published_at.isoformat(), "collected_at": x.collected_at.isoformat(),
                               "summary": x.summary, "relation": "Fonte do catalisador (fictícia)", "event_date": None,
                               "credibility": 0.9} for x in arts],
                    metrics=feats | {"notes": res["notes"]}, is_demo=True)
                s.add(sig)
                s.flush()
                ensure_evaluation_row(s, sig)
    evaluation.evaluate_pending()
    # relatórios demonstrativos
    with session_scope() as s:
        rows = [(a, b) for a, b in s.execute(select(Signal, SignalEvaluation).outerjoin(
            SignalEvaluation, SignalEvaluation.signal_id == Signal.id).where(Signal.is_demo.is_(True))).all()]
        for back in range(14, 0, -1):
            d = (now - timedelta(days=back)).date()
            day_rows = [r for r in rows if r[1] and r[1].horizon_end and r[1].horizon_end.date() == d]
            met = evaluation.compute_metrics(day_rows) | {"is_demo": True}
            s.add(Report(kind="daily", scope="system", period_start=d, period_end=d, metrics=met,
                         ai_summary=f"[DEMO] Relatório diário fictício: {met['directional']['correct']} de {met['directional']['n']} previsões direcionais corretas.",
                         model="demo"))
        for wk in (2, 1):
            end = (now - timedelta(days=7 * (wk - 1) + 1)).date()
            start = end - timedelta(days=6)
            wr = [r for r in rows if r[1] and r[1].horizon_end and start <= r[1].horizon_end.date() <= end]
            met = evaluation.compute_metrics(wr) | {"is_demo": True, "series": evaluation.accuracy_series(wr, "daily")}
            s.add(Report(kind="weekly", scope="system", period_start=start, period_end=end, metrics=met,
                         ai_summary="[DEMO] Relatório semanal fictício. Amostra pequena: conclusões prematuras.",
                         proposals=[{"change": "Exemplo: exigir 2 fontes independentes para rumores", "rationale": "Demonstração"}], model="demo"))


if __name__ == "__main__":
    init_engine()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "seed"
    if cmd == "purge":
        purge()
        print("Dados demonstrativos removidos.")
    else:
        seed()
        print("Dados demonstrativos criados (visíveis apenas com DEMO_MODE=true).")
