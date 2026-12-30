"""Recolha, normalização, deduplicação e agrupamento de notícias em eventos."""
from __future__ import annotations

import hashlib
import html
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

from .textfix import nice_publisher
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..models import NewsArticle, NewsEvent, SymbolDirectory, utcnow
from ..providers.base import ProviderError, record_status
from . import registry
from .prices import get_state, set_state

log = logging.getLogger("news")

STOP = set("""the a an and or of to in on for with at by from as is are was were be been it its this that these those
into over after before than about amid says said will would could may might new news report reports stock stocks
shares share market markets inc corp co ltd plc company companies year quarter today week amp per up down""".split())

from .universe import CRYPTO, CRYPTO_PATTERNS, crypto_in  # noqa: E402
SOURCE_CREDIBILITY = {  # 0..1 — hipótese metodológica, configurável
    "reuters": 1.0, "bloomberg": 1.0, "wsj": 1.0, "wall street journal": 1.0, "financial times": 1.0, "ft": 1.0,
    "associated press": 0.95, "ap": 0.95, "cnbc": 0.9, "marketwatch": 0.85, "barron's": 0.9, "barrons": 0.9,
    "sec": 1.0, "the economist": 0.9, "nikkei": 0.9, "axios": 0.8,
    "globenewswire": 0.75, "business wire": 0.75, "businesswire": 0.75, "pr newswire": 0.75, "prnewswire": 0.75,
    "yahoo": 0.7, "benzinga": 0.65, "seekingalpha": 0.55, "seeking alpha": 0.55, "business insider": 0.7,
    "fortune": 0.75, "forbes": 0.65, "coindesk": 0.75, "the block": 0.7, "decrypt": 0.65,
    "investorplace": 0.4, "motley fool": 0.45, "zacks": 0.5, "investing.com": 0.6, "tipranks": 0.5,
    "bbc": 0.9, "guardian": 0.85, "economic times": 0.75, "south china morning post": 0.8, "scmp": 0.8,
    "globe and mail": 0.85, "sydney morning herald": 0.8, "straits times": 0.8, "investor's business daily": 0.75,
    "investors business daily": 0.75, "nasdaq": 0.7, "techcrunch": 0.75, "the verge": 0.7, "handelsblatt": 0.85,
    "les echos": 0.85, "nikkei asia": 0.9, "kiplinger": 0.7, "the motley fool": 0.45, "marketbeat": 0.45,
}
EXCHANGE_RE = re.compile(r"\((?:NYSE|NASDAQ|Nasdaq|NYSE American|NYSE Arca|AMEX|CBOE|OTCQX|OTCQB|OTC)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)\)")
CASHTAG_RE = re.compile(r"(?<![A-Za-z0-9])\$([A-Z]{1,5})\b")
TAG_RE = re.compile(r"<[^>]+>")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def credibility(publisher: str) -> float:
    """Credibilidade de base da fonte, ajustada pelo que a app aprendeu com os resultados (0,7× a 1,3×)."""
    from .calibration import source_factor

    p = (publisher or "").lower()
    base = 0.55
    for k, v in SOURCE_CREDIBILITY.items():
        if k == p or (len(k) > 3 and k in p):
            base = v
            break
    return round(min(1.0, base * source_factor(publisher)), 3)


def sanitize(text: str, limit: int = 600) -> str:
    """Remove HTML, caracteres de controlo e marcadores que poderiam ser usados para injeção de instruções."""
    t = html.unescape(TAG_RE.sub(" ", text or ""))
    t = CTRL_RE.sub(" ", t).replace("```", " ").replace("<<", " ").replace(">>", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def url_hash(url: str) -> str:
    u = url.strip().split("#")[0]
    u = re.sub(r"[?&](utm_[^=]+|guccounter|cmpid)=[^&]*", "", u)
    return hashlib.sha256(u.lower().encode()).hexdigest()


def tokens(title: str) -> list[str]:
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9'\-]{2,}", title.lower())
    return sorted({w for w in words if w not in STOP})


def jaccard(a: list[str] | set[str], b: list[str] | set[str]) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def extract_tickers(text: str) -> set[str]:
    out = set(EXCHANGE_RE.findall(text)) | set(CASHTAG_RE.findall(text))
    out |= crypto_in(text)
    return out


# ---------------------------------------------------------------- empresas por nome
SUFFIXES = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LIMITED", "PLC", "HOLDINGS", "HOLDING", "GROUP",
            "SA", "NV", "AG", "SE", "LP", "LLC", "TRUST", "CLASS", "CL", "A", "B", "C", "SHARES", "ORD", "ADR", "THE",
            "INCORPORATED", "COS", "&", "SPONSORED", "SPON", "NEW", "DE", "REIT", "ETF", "FUND"}
GENERIC = set("""american america global international first capital national united general financial energy
bank group health healthcare technologies technology systems solutions services industries resources partners
pacific atlantic western eastern northern southern north south east west new world media digital data power
gold silver oil gas water real estate life care one prime target visa meta block square match key
fair rocket shift snap chase best dollar express trade signal value focus vision summit point core strategy
alpha beta delta omega sun star city home bio pharma therapeutics medical labs network networks software
steel copper iron chemical motors auto bancorp
mobile wireless cloud ai quantum green clean solar wind china china's japan korea india europe canada
mexico brazil states state federal reserve treasury market markets stock stocks street wall here there today
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december israel russia ukraine iran gaza paris london berlin texas california florida
york washington africa asia america's europe's next bullish bearish nasdaq dow s&p nyse bitcoin ethereum ether
solana crypto coinbase-free federal fed opec liquidity inflation income credit rates rate bond bonds yield yields
futures options earnings revenue profit growth economy economic recession tariff tariffs trade trading investor investors
investment investments fund funds money cash dollar euro yen equity equities shares share price prices value index
indexes indices sector sectors bull bear rally selloff volatility risk risks outlook forecast guidance demand supply
consumer consumers retail housing jobs labor employment wage wages tech technology semiconductor chips chip ai
artificial intelligence cloud data center centers bank banks banking insurance lending loan loans mortgage
oil energy power utility utilities defense security health insurance travel airline airlines auto autos car cars
electric vehicle vehicles battery batteries mining miner miners gold silver copper steel commodity commodities
bitcoin's crypto's ethereum's analyst analysts upgrade downgrade target targets report reports quarter results
strategy strategies capital venture private public global international national american united first""".split())
DESCRIPTORS = {"COM", "MOTOR", "MOTORS", "WHOLESALE", "TECHNOLOGIES", "TECHNOLOGY", "PLATFORMS", "SYSTEMS",
               "SEMICONDUCTOR", "SEMICONDUCTORS", "PHARMACEUTICALS", "ENTERPRISES", "BRANDS", "STORES", "AIRLINES",
               "ENTERTAINMENT", "COMMUNICATIONS", "HOTELS", "RESORTS", "ELECTRONICS", "LABORATORIES", "SCIENCES",
               "SOFTWARE", "DEVICES", "INDUSTRIES", "SERVICES", "WORLDWIDE", "INTERACTIVE", "DIGITAL", "NETWORKS"}
MAJOR_EXCHANGES = {"XNAS", "XNYS", "XASE", "ARCX", "BATS", "XNMS", "XNGS", "XNCM"}
_name_index: dict[str, str] | None = None


def _core(desc: str) -> list[str]:
    words = re.sub(r"[^A-Za-z0-9& ]", " ", desc.upper()).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    return words


def build_name_index(rows: list[tuple]) -> dict[str, str]:
    """{nome normalizado: ticker} a partir do diretório: ações/ADR das bolsas principais dos EUA.
    Ignora nomes genéricos (palavras comuns, países, dias) para evitar falsos positivos."""
    idx: dict[str, str] = {}
    short: dict[str, set[str]] = {}
    for row in rows:
        sym, desc, typ = row[0], row[1], row[2]
        exch = row[3] if len(row) > 3 else ""
        if typ not in ("Common Stock", "ADR") or "." in sym or "-" in sym:
            continue
        if exch and exch not in MAJOR_EXCHANGES:
            continue
        words = _core(desc)
        if not words:
            continue
        key = " ".join(words).lower()
        if len(key) >= 4 and key not in GENERIC and not all(w.lower() in GENERIC for w in words):
            if key not in idx or len(sym) < len(idx[key]):
                idx[key] = sym
        # marca curta: "COSTCO WHOLESALE" -> "costco", "AMAZON COM" -> "amazon"
        brand = list(words)
        while len(brand) > 1 and brand[-1] in DESCRIPTORS:
            brand.pop()
        bkey = " ".join(brand).lower()
        if bkey != key and len(bkey) >= 4 and bkey not in GENERIC:
            short.setdefault(bkey, set()).add(sym)
    for k, syms in short.items():  # só se for inequívoco
        if k not in idx and len(syms) == 1:
            idx[k] = next(iter(syms))
    return idx


def _get_name_index(s: Session) -> dict[str, str]:
    global _name_index
    if _name_index is None:
        rows = s.execute(select(SymbolDirectory.symbol, SymbolDirectory.description, SymbolDirectory.type,
                                SymbolDirectory.exchange)).all()
        _name_index = build_name_index([tuple(r) for r in rows]) if rows else {}
    return _name_index


def match_company_names(title: str, index: dict[str, str]) -> set[str]:
    """Procura nomes de empresas (palavras com maiúscula inicial) no título."""
    if not index:
        return set()
    toks = [re.sub(r"(?:'s|’s)$", "", w) for w in re.findall(r"[A-Za-z][A-Za-z0-9&’'\-]*", title)]
    found: set[str] = set()
    for i in range(len(toks)):
        if not toks[i][:1].isupper():
            continue
        for n in (3, 2, 1):
            gram = toks[i:i + n]
            if len(gram) < n or not all(w[:1].isupper() or w == "&" for w in gram):
                continue
            sym = index.get(" ".join(gram).lower())
            if sym:
                found.add(sym)
                break
    return found


def _valid_symbols(s: Session, cands: set[str]) -> set[str]:
    crypto = cands & set(CRYPTO)
    others = cands - crypto
    if not others:
        return crypto
    has_dir = s.scalar(select(SymbolDirectory.symbol).limit(1)) is not None
    if not has_dir:
        return cands  # sem diretório: aceitar (validação posterior via cotação)
    ok = set(s.scalars(select(SymbolDirectory.symbol).where(SymbolDirectory.symbol.in_(others))))
    return crypto | ok


def store_articles(s: Session, items: list[dict], is_demo: bool = False) -> list[NewsArticle]:
    """Guarda artigos novos (sem duplicados) e associa-os a eventos. Devolve os artigos novos."""
    new: list[NewsArticle] = []
    for it in items:
        h = url_hash(it["url"])
        if s.scalar(select(NewsArticle.id).where(NewsArticle.url_hash == h)):
            continue
        title = sanitize(it["title"], 300)
        summary = sanitize(it.get("summary", ""), 800)
        tick = set(t.upper() for t in it.get("tickers", []) if t) | extract_tickers(f"{title} {summary}") \
            | match_company_names(title, _get_name_index(s))
        tick = _valid_symbols(s, tick)
        pub = it["published_at"]
        if pub > utcnow() + timedelta(minutes=10):  # timestamps no futuro: corrigir para o momento de recolha
            pub = utcnow()
        art = NewsArticle(url=it["url"][:2000], url_hash=h, title=title, publisher=sanitize(it.get("publisher", ""), 120),
                          summary=summary, published_at=pub, provider=it.get("provider", ""),
                          provider_id=str(it.get("provider_id", "")), tickers=sorted(tick), is_demo=is_demo)
        art.event_id = _assign_event(s, art).id
        s.add(art)
        s.flush()
        new.append(art)
    return new


def _assign_event(s: Session, art: NewsArticle) -> NewsEvent:
    toks = tokens(art.title)
    window_start = art.published_at - timedelta(hours=72)
    best, best_sim = None, 0.0
    for ev in s.scalars(select(NewsEvent).where(NewsEvent.last_published >= window_start)):
        sim = jaccard(toks, ev.tokens)
        shared = bool(set(ev.tickers) & set(art.tickers))
        if sim >= 0.5 or (shared and sim >= 0.3):
            if sim > best_sim:
                best, best_sim = ev, sim
    if best:
        best.article_count += 1
        best.tickers = sorted(set(best.tickers) | set(art.tickers))
        best.first_published = min(best.first_published, art.published_at)
        best.last_published = max(best.last_published, art.published_at)
        return best
    ev = NewsEvent(title=art.title, tokens=toks, tickers=list(art.tickers), first_published=art.published_at,
                   last_published=art.published_at, article_count=1, is_demo=art.is_demo)
    s.add(ev)
    s.flush()
    return ev


# ---------------------------------------------------------------- fontes gratuitas (sem chave)
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) HotAssetsAI/1.0"
FEEDS = [
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "CNBC"),
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664", "CNBC"),
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135", "CNBC"),
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910", "CNBC"),
    ("https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
    ("https://feeds.content.dowjones.io/public/rss/mw_marketpulse", "MarketWatch"),
    ("https://feeds.bloomberg.com/markets/news.rss", "Bloomberg"),
    ("https://www.ft.com/markets?format=rss", "Financial Times"),
    ("https://seekingalpha.com/market_currents.xml", "Seeking Alpha"),
    ("https://www.investing.com/rss/news_25.rss", "Investing.com"),
    ("https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss", "PR Newswire"),
    ("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk"),
    ("https://cointelegraph.com/rss", "Cointelegraph"),
    # fontes internacionais (EUA, Reino Unido, Ásia, Índia, Canadá, Austrália)
    ("https://feeds.a.dj.com/rss/RSSMarketsMain.xml", "Wall Street Journal"),
    ("https://feeds.a.dj.com/rss/WSJcomUSBusiness.xml", "Wall Street Journal"),
    ("https://feeds.bbci.co.uk/news/business/rss.xml", "BBC"),
    ("https://www.theguardian.com/business/rss", "The Guardian"),
    ("https://asia.nikkei.com/rss/feed/nar", "Nikkei Asia"),
    ("https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "Economic Times"),
    ("https://www.scmp.com/rss/92/feed", "South China Morning Post"),
    ("https://markets.businessinsider.com/rss/news", "Business Insider"),
    ("https://www.benzinga.com/feed", "Benzinga"),
    ("https://www.theglobeandmail.com/arc/outboundfeeds/rss/category/business/", "The Globe and Mail"),
    ("https://www.smh.com.au/rss/business.xml", "Sydney Morning Herald"),
    ("https://www.straitstimes.com/news/business/rss.xml", "The Straits Times"),
    ("https://www.nasdaq.com/feed/rssoutbound?category=Markets", "Nasdaq"),
    ("https://www.ft.com/companies?format=rss", "Financial Times"),
    ("https://www.economist.com/finance-and-economics/rss.xml", "The Economist"),
    ("https://www.investors.com/feed/", "Investor's Business Daily"),
    ("https://decrypt.co/feed", "Decrypt"),
    ("https://www.theblock.co/rss.xml", "The Block"),
    ("https://bitcoinmagazine.com/feed", "Bitcoin Magazine"),
    ("https://cryptoslate.com/feed/", "CryptoSlate"),
    ("https://cryptopotato.com/feed/", "CryptoPotato"),
    ("https://www.newsbtc.com/feed/", "NewsBTC"),
    ("https://www.fxstreet.com/rss/news", "FXStreet"),
    ("https://www.federalreserve.gov/feeds/press_all.xml", "Reserva Federal (EUA)"),
    # ações: o mesmo número de fontes dedicadas que as cripto (resultados, análises e notícias de empresas)
    ("https://www.cnbc.com/id/10001147/device/rss/rss.html", "CNBC"),
    ("https://www.cnbc.com/id/15839069/device/rss/rss.html", "CNBC"),
    ("https://www.nasdaq.com/feed/rssoutbound?category=Earnings", "Nasdaq"),
    ("https://www.nasdaq.com/feed/rssoutbound?category=Stocks", "Nasdaq"),
    ("https://www.investing.com/rss/stock.rss", "Investing.com"),
    ("https://www.investing.com/rss/news_356.rss", "Investing.com"),
    ("https://feeds.content.dowjones.io/public/rss/mw_bulletins", "MarketWatch"),
    ("https://seekingalpha.com/feed.xml", "Seeking Alpha"),
    ("https://www.kiplinger.com/feeds/all", "Kiplinger"),
]
# edições do Google Notícias usadas por empresa: notícias de vários países (em inglês, para a análise automática)
NEWS_REGIONS = [("US", "en-US"), ("GB", "en-GB"), ("IN", "en-IN"), ("SG", "en-SG")]
GOOGLE_QUERIES = [
    "stock market", "stocks earnings beat OR miss", "raises OR cuts guidance shares", "analyst upgrade OR downgrade stock",
    "price target raised OR cut", "merger OR acquisition OR takeover shares", "FDA approval OR rejection shares",
    "stock plunges OR soars", "bitcoin OR ethereum OR solana price",
]


def google_news_url(query: str, days: int = 1, region: str = "US", lang: str = "en-US") -> str:
    from urllib.parse import quote_plus

    return f"https://news.google.com/rss/search?q={quote_plus(query)}+when:{days}d&hl={lang}&gl={region}&ceid={region}:en"


def parse_rss(content: bytes, default_publisher: str = "") -> list[dict]:
    root = ET.fromstring(content)
    channel = (root.findtext("channel/title") or default_publisher or "RSS")[:120]
    out = []
    for item in root.iter("item"):
        link, title = (item.findtext("link") or "").strip(), (item.findtext("title") or "").strip()
        pub_raw = item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date")
        if not link or not title or not pub_raw:
            continue
        try:
            pub = parsedate_to_datetime(pub_raw).astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            try:
                pub = datetime.fromisoformat(pub_raw.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
            except ValueError:
                continue
        publisher = nice_publisher((item.findtext("source") or "").strip() or default_publisher or channel)
        if "news.google.com" in link and publisher and title.endswith(" - " + publisher):
            title = title[: -len(" - " + publisher)]  # o Google acrescenta " - Fonte" ao título
        desc = item.findtext("description") or ""
        if "news.google.com" in link:
            desc = ""  # a descrição do Google só repete o título
        out.append({"url": link, "title": title, "summary": desc, "published_at": pub,
                    "publisher": publisher[:120], "provider": "rss", "tickers": []})
    return out


async def _rss(url: str, publisher: str = "") -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=15, headers={"User-Agent": UA}, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
        items = parse_rss(r.content, publisher)
    except Exception as e:  # noqa: BLE001
        record_status("rss", False, f"{url[:80]}: {e}")
        return []
    record_status("rss", True)
    return items


async def _gather_feeds(specs: list[tuple[str, str]], limit: int = 8) -> list[list[dict]]:
    import asyncio

    sem = asyncio.Semaphore(limit)

    async def one(u, p):
        async with sem:
            return await _rss(u, p)
    return await asyncio.gather(*(one(u, p) for u, p in specs))


_collect_lock = None


async def collect_news() -> dict:
    """Centenas de notícias por atualização: Finnhub (se houver chave) + feeds RSS + Google Notícias."""
    import asyncio

    global _collect_lock
    _collect_lock = _collect_lock or asyncio.Lock()
    async with _collect_lock:  # o ciclo automático e o botão nunca recolhem em simultâneo
        return await _collect_news()


async def _collect_news() -> dict:
    items: list[dict] = []
    fh = registry.finnhub()
    with session_scope() as s:
        min_id = get_state(s, "finnhub_news").get("max_id")
    if fh.configured:
        try:
            got = await fh.general_news(min_id)
            items += got
            ids = [int(i["provider_id"]) for i in got if i["provider_id"].isdigit()]
            if ids:
                min_id = max(ids)
            for cat in ("merger", "crypto"):
                items += await fh.category_news(cat)
        except ProviderError as e:
            log.warning("notícias Finnhub: %s", e)
    specs = list(FEEDS) + [(google_news_url(q), "") for q in GOOGLE_QUERIES]
    specs += [(f.strip(), "") for f in get_settings().rss_feeds.split(",") if f.strip()]
    sources_ok = 0
    for batch in await _gather_feeds(specs):
        items += batch
        sources_ok += 1 if batch else 0
    cutoff = utcnow() - timedelta(days=4)
    items = [i for i in items if i["published_at"] >= cutoff]
    with session_scope() as s:
        new = store_articles(s, items)
        set_state(s, "finnhub_news", {"max_id": min_id})
        set_state(s, "last_news_update", {"at": utcnow().isoformat(), "new": len(new), "fetched": len(items),
                                          "sources": sources_ok + (1 if fh.configured else 0)})
        return {"fetched": len(items), "new": len(new), "sources": sources_ok}


async def collect_company_news(symbols: list[str], days: int = 3) -> int:
    """Notícias específicas de cada candidato: Finnhub + Yahoo Finance + Google Notícias (nome da empresa)."""
    from ..models import Asset

    fh = registry.finnhub()
    end = date.today()
    start = end - timedelta(days=days)
    n = 0
    names = {}
    with session_scope() as s:
        seen = get_state(s, "company_news")
        cutoff = (utcnow() - timedelta(minutes=20)).isoformat()
        symbols = [x for x in symbols if seen.get(x, "") < cutoff]
        seen.update({x: utcnow().isoformat() for x in symbols})
        set_state(s, "company_news", {k: v for k, v in seen.items() if v >= (utcnow() - timedelta(days=2)).isoformat()})
    with session_scope() as s:
        for sym in symbols:
            a = s.scalar(select(Asset).where(Asset.symbol == sym))
            d = s.get(SymbolDirectory, sym)
            raw = (a.name if a and a.name and a.name != sym else "") or (d.description if d else "")
            names[sym] = " ".join(w for w in _core(raw) if w not in DESCRIPTORS).title() or sym
    for sym in symbols:
        items: list[dict] = []
        if fh.configured and sym not in CRYPTO:
            try:
                items += await fh.company_news(sym, start, end)
            except ProviderError as e:
                log.warning("notícias %s: %s", sym, e)
        query = f"{CRYPTO[sym][0]} crypto" if sym in CRYPTO else f"{names[sym]} stock"
        specs = [(google_news_url(query, days, region, lang), "") for region, lang in NEWS_REGIONS]
        if sym not in CRYPTO:
            specs.append((f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={sym}&region=US&lang=en-US", "Yahoo Finance"))
            if "." not in sym:  # Seeking Alpha por empresa (só bolsas dos EUA)
                specs.append((f"https://seekingalpha.com/api/sa/combined/{sym}.xml", "Seeking Alpha"))
        else:
            specs.append((f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={sym}-USD&region=US&lang=en-US", "Yahoo Finance"))
        for batch in await _gather_feeds(specs):
            items += batch
        with session_scope() as s:
            keys = [k for k, v in _get_name_index(s).items() if v == sym] + [names[sym].lower()]
            if sym in CRYPTO:
                keys = [CRYPTO[sym][0].lower()]
            kept = []
            for it in items:
                if mentions(f"{it['title']} {it.get('summary', '')}", sym, keys):
                    it["tickers"] = sorted(set(it.get("tickers", [])) | {sym})
                    kept.append(it)
                else:
                    it["tickers"] = [x for x in it.get("tickers", []) if x != sym]  # genérica: não conta como evidência
            n += len(store_articles(s, kept[:300]))  # até 300 notícias por empresa e ciclo
    return n


def mentions(text: str, symbol: str, name_keys: list[str]) -> bool:
    """O texto refere mesmo a empresa (ticker ou nome), e não apenas a lista de 'relacionados' do fornecedor?"""
    if symbol in CRYPTO_PATTERNS:
        return bool(CRYPTO_PATTERNS[symbol].search(text))
    if len(symbol) >= 2 and re.search(rf"(?<![A-Za-z0-9$]){re.escape(symbol)}(?![A-Za-z0-9])", text):
        return True
    if re.search(rf"\${re.escape(symbol)}\b", text):
        return True
    low = text.lower()
    return any(re.search(rf"\b{re.escape(k)}\b", low) for k in name_keys if k and len(k) >= 3)


SEC_EXCHANGES = {"Nasdaq": "XNAS", "NYSE": "XNYS", "CBOE": "BATS", "OTC": "OOTC"}


async def _sec_directory() -> list[dict]:
    """Lista oficial e gratuita da SEC (sem chave): empresas cotadas nos EUA com ticker e bolsa."""
    try:
        async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "HotAssetsAI/1.0 hotassets-app@example.com"},
                                     follow_redirects=True) as c:
            r = await c.get("https://www.sec.gov/files/company_tickers_exchange.json")
            r.raise_for_status()
            d = r.json()
    except Exception as e:  # noqa: BLE001
        record_status("sec", False, str(e))
        return []
    record_status("sec", True)
    out = []
    for _cik, name, ticker, exch in d.get("data", []):
        if not ticker or not name:
            continue
        out.append({"symbol": ticker.upper(), "description": re.sub(r"\s*/[A-Z]{2,}/?\s*$", "", name.upper()),
                    "type": "Common Stock", "exchange": SEC_EXCHANGES.get(exch or "", ""), "currency": "USD"})
    return out


async def refresh_symbol_directory() -> int:
    """Diretório de empresas para reconhecer nomes nas notícias: Finnhub (se houver chave) ou SEC (gratuito)."""
    fh = registry.finnhub()
    with session_scope() as s:
        st = get_state(s, "symbol_directory")
        empty = s.scalar(select(SymbolDirectory.symbol).limit(1)) is None
    if not empty and st.get("at") and datetime.fromisoformat(st["at"]) > utcnow() - timedelta(days=7):
        return 0
    rows: list[dict] = []
    if fh.configured:
        try:
            rows = await fh.symbol_directory("US")
        except ProviderError as e:
            log.warning("diretório Finnhub: %s — a usar a lista da SEC", e)
    source = "finnhub" if rows else "sec"
    if not rows:
        rows = await _sec_directory()
    if not rows:
        return 0
    allowed = {"Common Stock", "ADR", "ETP", "REIT", ""}
    seen: set[str] = set()
    with session_scope() as s:
        s.query(SymbolDirectory).delete()
        for r in rows:
            if r["type"] in allowed and "." not in r["symbol"] and r["symbol"] not in seen:
                seen.add(r["symbol"])
                s.add(SymbolDirectory(**r))
        set_state(s, "symbol_directory", {"at": utcnow().isoformat(), "count": len(seen), "source": source})
    global _name_index
    _name_index = None
    return len(seen)
