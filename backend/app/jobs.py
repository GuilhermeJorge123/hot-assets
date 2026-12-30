"""Tarefas agendadas. Processos separados para preços, notícias, IA, avaliação e relatórios,
para que os preços possam atualizar com frequência sem aumentar o custo de IA."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import delete, select

from .config import get_settings
from .db import session_scope
from .models import JobRun, PriceBar, utcnow
from .services import agent, evaluation, fxrates, news, pipeline, prices, reports
from .services.market import is_us_market_open

log = logging.getLogger("jobs")
_locks: dict[str, asyncio.Lock] = {}
_last_offhours_prices = {"at": None}


async def job_prices():
    now = utcnow()
    if not is_us_market_open(now):
        last = _last_offhours_prices["at"]
        if last and now - last < timedelta(minutes=15):
            return "fora de horas: aguarda"
        _last_offhours_prices["at"] = now
    return await prices.refresh_quotes(("stock", "etf"))


async def job_crypto():
    return await prices.refresh_quotes(("crypto",))


async def job_eu_live():
    """Preço em tempo real (Lang & Schwarz) das cotações europeias em carteira."""
    from .services import realtime_eu

    return await realtime_eu.refresh_held()


async def job_crypto_universe():
    """Analisa aos poucos todas as criptomoedas do universo (não só as do Top 10)."""
    from .services.pipeline import analyse_crypto_universe

    return await analyse_crypto_universe()


async def job_news():
    await news.refresh_symbol_directory()
    return await news.collect_news()


async def job_news_cycle():
    """Recolhe notícias novas e analisa logo os ativos com acontecimentos novos."""
    await news.refresh_symbol_directory()
    n = await news.collect_news()
    # analisa se houver notícias novas ou fichas feitas com uma metodologia antiga (ex.: depois de uma atualização da app)
    a = await pipeline.run_analysis(full=False) if (n.get("new") or pipeline.outdated_symbols()) else {"skipped": "sem notícias novas"}
    return {"news": n, "analysis": a}


async def job_analysis():
    return await pipeline.run_analysis(full=False)


async def job_daily_analysis():
    await news.refresh_symbol_directory()
    return await pipeline.run_analysis(full=True)


async def job_agent_import():
    return await agent.import_responses()


async def job_history():
    with session_scope() as s:
        assets = [(a.id, a.asset_type) for a in prices.tracked_assets(s)]
    n = 0
    for aid, typ in assets:
        n += await prices.ensure_history(aid, "1day", 400)
        if typ == "crypto":
            n += await prices.ensure_history(aid, "1h", 31)
    return {"refreshed": n}


async def job_fx():
    return {"new_rates": await fxrates.refresh_fx()}


async def job_evaluation():
    return evaluation.evaluate_pending()


async def job_financials():
    """Vai buscando as contas de vários anos das ações seguidas (40 de cada vez), para o Radar e o Raio-X."""
    from .db import session_scope
    from .models import Asset
    from .services import financials
    from .services.prices import get_state

    with session_scope() as s:
        syms = [a.symbol for a in s.scalars(select(Asset).where(Asset.asset_type == "stock")).all()
                if "." not in a.symbol and "-" not in a.symbol and get_state(s, f"fund:{a.symbol}")]
        todo = [x for x in syms if not (get_state(s, f"fin:{x}") or {}).get("at")][:40]
    done = 0
    for sym in todo:
        if await financials.get(sym):
            done += 1
        await asyncio.sleep(0.5)
    return {"fetched": done, "left": max(0, len(syms) - done)}


async def job_ctrade():
    """Trading cripto: guarda as ideias de trade e vê, com as velas reais, se teriam dado lucro (a app aprende sozinha)."""
    from .api.ctrade import _SCAN, _scan
    from .services import ctrade

    with session_scope() as s:
        _SCAN.clear()
        data, _ = _scan(s)
        r = ctrade.evaluate(s)
    return {"ideas": sum(1 for x in data if x["ok"]), **r}


async def job_edge():
    """Melhor oportunidade agora: testa as estratégias no histórico (1x/dia), procura as de hoje e avalia as antigas."""
    import asyncio as _a

    from .services import edge

    def run():
        try:  # cripto da Revolut X: atualiza a lista e o histórico diário (a 1.ª vez demora uns minutos)
            from .services import cryptox

            with session_scope() as s:
                cryptox.sync(s)
        except Exception as e:  # noqa: BLE001
            log.warning("cripto Revolut X: %s", e)
        with session_scope() as s:
            return edge.cycle(s)

    try:
        from .services.derivatives import ping_reserve

        await ping_reserve()
    except Exception:  # noqa: BLE001
        pass
    try:  # ETFs: o americano (sinal, 20 anos) e o europeu equivalente em euros (para comprar)
        from .services import etfs

        await etfs.sync()
    except Exception as e:  # noqa: BLE001
        log.warning("ETFs: %s", e)
    res = await _a.to_thread(run)
    try:  # cotação europeia (€) das ações que estão nos Hot Assets, para quem compra em euros
        from .services import eulistings
        from .services.prices import get_state as _gs

        with session_scope() as s:
            syms = [o["symbol"] for k in ("edge_now", "edge_now:medium", "edge_now:long")
                    for o in (_gs(s, k) or {}).get("items") or [] if o["type"] == "stock"]
            syms = list(dict.fromkeys(syms))
        if syms:
            await eulistings.refresh(syms[:15], max_new=10)
    except Exception as e:  # noqa: BLE001
        log.info("cotações europeias dos Hot Assets: %s", e)
    return res


async def job_earnings_cal():
    """Calendário de resultados (últimos 100 dias e próximos 45) das ações seguidas."""
    from .services import earnings

    return await earnings.refresh()


async def job_brands():
    """Nome oficial e bolsa de cada ação (60 de cada vez; renova a cada 30 dias)."""
    from .services import brands

    return await brands.refresh(60)


async def _experts() -> None:
    """Ranking das casas de análise (todos os dias) e movimentos dos grandes investidores (uma vez por semana)."""
    from .db import session_scope
    from .services import experts

    try:
        with session_scope() as s:
            experts.firm_records(s)
        await experts.refresh_funds()
    except Exception as e:  # noqa: BLE001
        log.warning("os melhores: %s", e)


def _learn() -> None:
    """Atualiza os pesos aprendidos com as recomendações já avaliadas."""
    from .db import session_scope
    from .services import calibration

    try:
        with session_scope() as s:
            calibration.learn(s)
            calibration.learn_states(s)  # regras por estado do preço, com os resultados reais a 3 dias de bolsa
    except Exception as e:  # noqa: BLE001
        log.warning("aprendizagem: %s", e)


def _checkups() -> int:
    """Regista o ponto de situação do dia de cada utilizador (fica no histórico mesmo sem abrir a página)."""
    from .db import session_scope
    from .models import User
    from .services import checkup

    k = 0
    with session_scope() as s:
        for u in s.scalars(select(User)).all():
            try:
                checkup.today(s, u.id, max_age_s=0)
                k += 1
            except Exception as e:  # noqa: BLE001
                log.warning("ponto de situação %s: %s", u.id, e)
    return k


async def job_daily_report():
    evaluation.evaluate_pending()
    _learn()
    await _experts()
    out = await reports.generate_daily()
    out["checkups"] = _checkups()
    return out


async def job_weekly_report():
    return await reports.generate_weekly()


async def job_catch_up():
    """Ao abrir a app: avalia sinais cujo horizonte terminou e gera relatórios em falta (app esteve fechada)."""
    await prices.ensure_history_for_evaluation()
    res = evaluation.evaluate_pending()
    made = await reports.catch_up()
    asyncio.get_running_loop().create_task(_experts())  # demora uns minutos na 1.ª vez: corre em segundo plano
    return {"evaluation": res, "reports": made, "checkups": _checkups()}


async def job_cleanup():
    now = utcnow()
    with session_scope() as s:
        a = s.execute(delete(PriceBar).where(PriceBar.interval == "5min", PriceBar.ts < now - timedelta(days=14))).rowcount
        b = s.execute(delete(PriceBar).where(PriceBar.interval == "1h", PriceBar.ts < now - timedelta(days=400))).rowcount
        c = s.execute(delete(JobRun).where(JobRun.started_at < now - timedelta(days=30))).rowcount
    return {"bars_5min": a, "bars_1h": b, "job_runs": c}


async def job_deep_history():
    """Histórico de 20 anos das ações (crises incluídas), aos poucos: 60 ações por execução até ter todas."""
    import asyncio as _a

    from .services import cryptox, deephist, edge

    def syms():
        from sqlalchemy import func

        from .models import Asset, PriceBar

        with session_scope() as s:
            q = (select(Asset.symbol).join(PriceBar, PriceBar.asset_id == Asset.id)
                 .where(Asset.asset_type == "stock", PriceBar.interval == "1day", Asset.is_demo.is_(False))
                 .group_by(Asset.symbol).having(func.count() >= edge.MIN_BARS))
            return list(s.scalars(q).all())

    try:  # lista da Trading 212 (1 vez por dia, se houver chave)
        from .services import t212

        await _a.to_thread(t212.refresh)
    except Exception as e:  # noqa: BLE001
        log.info("trading 212: %s", e)
    from .services import etfs

    res = await deephist.fill(list(etfs.MAP) + await _a.to_thread(syms), max_new=60)
    try:
        res["crypto"] = await _a.to_thread(cryptox.deepen)
    except Exception as e:  # noqa: BLE001
        log.info("cripto desde 2017: %s", e)
    return res


async def job_alerts():
    import asyncio as _a

    from .services import alerts

    from .services.prices import get_state
    from .v2 import github

    def run():
        with session_scope() as s:
            if github.vivo(get_state(s, github.CHAVE)):  # o vigia na nuvem está a trabalhar: é ele que avisa, para não chegarem dois
                from sqlalchemy import select

                from .models import User
                from .v2 import vigias

                for u in s.scalars(select(User.id)).all():
                    if vigias.itens(s, u):
                        vigias.ver(s, u, calado=True)
                return {"sent": 0, "nuvem": True}
            return alerts.check(s)

    return await _a.to_thread(run)


async def job_nuvem():
    from .v2 import github, segundo

    with session_scope() as s:
        st = await github.passo(s)
    with session_scope() as s:
        sg = await segundo.passo(s)
    return {"vivo": st.get("vivo"), "erro": st.get("erro") or sg.get("erro")}


async def job_segundo():
    """Uma compra nova, um preço a vigiar ou um telemóvel: o vigia ao segundo fica a saber em menos de um minuto."""
    from .v2 import segundo

    with session_scope() as s:
        await segundo.passo(s, so_dono=True)
    return {}


async def job_crypto_h1():
    """Cripto em velas de 1 hora (Revolut X, USDC): atualiza as velas, refaz o teste 1x/dia e avalia todas as moedas."""
    import asyncio as _a

    from .services import cryptoh, cryptox
    from .services.prices import get_state, set_state

    def run():
        with session_scope() as s:
            syms = sorted(cryptox.usdc_set(s) | {"BTC"})
        res = cryptoh.sync(syms)
        with session_scope() as s:
            st = get_state(s, cryptoh.KEY) or {}
            old = not st.get("at") or st.get("version") != cryptoh.VERSION or \
                (datetime.now(timezone.utc) - datetime.fromisoformat(st["at"])).total_seconds() > 20 * 3600
            if old:
                st = cryptoh.study(syms)
                set_state(s, cryptoh.KEY, st)
            set_state(s, cryptoh.NOW_KEY, cryptoh.now(st, syms))
            from .services import nostop  # trading sem stop: estatística 1x/dia, melhor moeda a cada 15 minutos

            ns = get_state(s, nostop.KEY) or {}
            if not ns.get("at") or ns.get("version") != nostop.VERSION or \
                    (datetime.now(timezone.utc) - datetime.fromisoformat(ns["at"])).total_seconds() > 20 * 3600:
                ns = nostop.study(syms)
                set_state(s, nostop.KEY, ns)
            set_state(s, nostop.NOW_KEY, {"profiles": {pf: nostop.now(ns, syms, pf) for pf in nostop.PROFILES}})
        return res

    return await _a.to_thread(run)


async def job_v2_precos():
    """Versão 2: preços de agora, mercado global e decisão, a cada minuto."""
    from .v2 import ciclo

    return await ciclo.precos()


async def job_v2_noticias():
    """Versão 2: motor de notícias. Cada passagem lê perto de 70 fontes e pesquisas; em 11 minutos dá a volta a todos os ativos."""
    from .v2 import ciclo

    return await ciclo.noticias_rapidas()


async def job_t212():
    from .services import t212

    return {"instrumentos": await asyncio.to_thread(t212.refresh)}


async def job_eu_v2():
    """Cotação europeia (em euros) das ações que estão à frente, para quem compra em euros."""
    from .services import eulistings
    from .v2 import ciclo

    syms = [x["sym"] for x in ciclo.ESTADO.get("lista") or [] if x["tipo"] == "stock"][:12]
    return {"novas": await eulistings.refresh(syms, max_new=6) if syms else 0}


JOBS = {
    "v2_precos": job_v2_precos, "v2_noticias": job_v2_noticias, "t212": job_t212, "eu_v2": job_eu_v2,
    "prices": job_prices, "crypto": job_crypto, "eu_live": job_eu_live, "crypto_universe": job_crypto_universe, "financials": job_financials, "brands": job_brands, "earnings_cal": job_earnings_cal, "ctrade": job_ctrade, "edge": job_edge, "news": job_news, "news_cycle": job_news_cycle, "analysis": job_analysis,
    "daily_analysis": job_daily_analysis, "history": job_history, "fx": job_fx, "evaluation": job_evaluation,
    "daily_report": job_daily_report, "catch_up": job_catch_up, "agent_import": job_agent_import, "weekly_report": job_weekly_report, "cleanup": job_cleanup,
    "deep_history": job_deep_history, "alerts": job_alerts, "nuvem": job_nuvem, "segundo": job_segundo, "crypto_h1": job_crypto_h1,
}
QUIET = {"nuvem", "segundo", "v2_precos", "v2_noticias", "prices", "crypto", "agent_import", "alerts", "crypto_h1"}  # não guardar histórico de execuções de alta frequência


async def run_job(name: str):
    fn = JOBS[name]
    lock = _locks.setdefault(name, asyncio.Lock())
    if lock.locked():
        return {"skipped": "já em execução"}
    async with lock:
        run_id = None
        if name not in QUIET:
            with session_scope() as s:
                r = JobRun(job=name)
                s.add(r)
                s.flush()
                run_id = r.id
        try:
            res = await fn()
            ok, detail = True, str(res)[:1000]
        except Exception as e:  # noqa: BLE001
            log.exception("job %s falhou", name)
            res, ok, detail = {"error": str(e)}, False, f"{type(e).__name__}: {e}"[:1000]
        if run_id:
            with session_scope() as s:
                r = s.get(JobRun, run_id)
                r.finished_at, r.ok, r.detail = utcnow(), ok, detail
        return res


def last_runs() -> dict:
    with session_scope() as s:
        out = {}
        for name in JOBS:
            r = s.scalar(select(JobRun).where(JobRun.job == name).order_by(JobRun.started_at.desc()).limit(1))
            if r:
                out[name] = {"started_at": r.started_at, "finished_at": r.finished_at, "ok": r.ok, "detail": r.detail}
        return out


def build_scheduler() -> AsyncIOScheduler:
    st = get_settings()
    sch = AsyncIOScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300})

    def add(name, trigger=None, **kw):
        if trigger == "date":
            sch.add_job(run_job, "date", run_date=kw["next_run_time"], args=[name], id=name, replace_existing=True)
            return
        sch.add_job(run_job, trigger or "interval", args=[name], id=name, replace_existing=True, **kw)

    now = utcnow()
    add("prices", seconds=st.price_interval_s, next_run_time=now + timedelta(seconds=5))
    add("crypto", seconds=st.crypto_interval_s, next_run_time=now + timedelta(seconds=8))
    add("eu_live", seconds=20, next_run_time=now + timedelta(seconds=12))
    add("brands", minutes=15, next_run_time=now + timedelta(seconds=40))
    add("earnings_cal", hours=6, next_run_time=now + timedelta(seconds=90))
    add("alerts", minutes=2, next_run_time=now + timedelta(seconds=50))
    add("nuvem", minutes=10, next_run_time=now + timedelta(seconds=70))
    add("segundo", seconds=45, next_run_time=now + timedelta(seconds=55))
    # versão 2: as tarefas pesadas da v1 (testes, sinais e relatórios antigos) deixaram de correr; ficam só estas
    add("v2_precos", seconds=60, next_run_time=now + timedelta(seconds=2))
    add("v2_noticias", seconds=60, next_run_time=now + timedelta(seconds=4))
    add("eu_v2", minutes=30, next_run_time=now + timedelta(minutes=3))
    add("t212", hours=12, next_run_time=now + timedelta(minutes=2))
    add("history", hours=6, next_run_time=now + timedelta(seconds=40))
    add("fx", hours=12, next_run_time=now + timedelta(seconds=20))
    add("cleanup", CronTrigger(hour=3, minute=30))
    return sch
