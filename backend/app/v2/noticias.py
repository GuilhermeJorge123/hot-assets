"""Motor de notícias da v2: lê centenas de fontes em paralelo, cobre os ~440 ativos um a um e guarda só o que interessa.

Passos de cada notícia: receber → deitar fora repetidas → deitar fora lixo (anúncios de advogados, relatórios comerciais,
previsões automáticas) → ver de que ativos fala mesmo → reconhecer o acontecimento. Tudo fica contado, para se poder mostrar.

Vive numa base de dados própria e leve (data/v2/noticias.db), para nunca travar o resto da app.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from ..services import news as N
from ..services.universe import CRYPTO_PATTERNS
from . import dados as D

log = logging.getLogger(__name__)
_tr = threading.Lock()
_con: dict = {}
DIAS = 7
PARALELO = 10
EN = "&hl=en-US&gl=US&ceid=US:en"
ESTADO: dict = {"cursor": 0, "volta": None, "em": None}

# fontes diretas, lidas a cada passagem (o Google acrescenta milhares de outras)
DIRETAS = [
    ("https://feeds.bloomberg.com/markets/news.rss", "Bloomberg"), ("https://feeds.bloomberg.com/economics/news.rss", "Bloomberg"), ("https://feeds.bloomberg.com/technology/news.rss", "Bloomberg"),
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "CNBC"), ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258", "CNBC"),
    ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135", "CNBC"), ("https://feeds.content.dowjones.io/public/rss/mw_bulletins", "MarketWatch"),
    ("https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines", "MarketWatch"), ("https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
    ("https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", "Wall Street Journal"), ("https://www.investing.com/rss/news_25.rss", "Investing.com"), ("https://www.investing.com/rss/news_301.rss", "Investing.com"),
    ("https://seekingalpha.com/market_currents.xml", "Seeking Alpha"), ("https://www.fxstreet.com/rss/news", "FXStreet"), ("https://www.prnewswire.com/rss/news-releases-list.rss", "PR Newswire"),
    ("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk"), ("https://cointelegraph.com/rss", "Cointelegraph"), ("https://www.theblock.co/rss.xml", "The Block"), ("https://decrypt.co/feed", "Decrypt"),
    ("https://www.federalreserve.gov/feeds/press_all.xml", "Reserva Federal (EUA)"), ("https://www.ecb.europa.eu/rss/press.html", "Banco Central Europeu"), ("https://www.sec.gov/news/pressreleases.rss", "SEC"),
]
TEMAS_Q = ["Federal Reserve interest rates", "inflation CPI", "jobs report unemployment", "tariffs trade", "China economy", "oil prices OPEC", "Ukraine Russia peace", "Middle East conflict oil", "AI chips data center spending",
           "treasury yields", "dollar index", "stock market today", "bitcoin price", "crypto regulation SEC", "bitcoin ETF flows", "ECB interest rates", "recession economy", "earnings results beat", "earnings miss guidance cut",
           "FDA approval", "merger acquisition announced", "stock downgrade analyst", "stock upgrade analyst", "chip export controls"]
SECOES = ["BUSINESS", "TECHNOLOGY", "WORLD"]

LIXO = [(re.compile(p, re.I), t) for p, t in [
    (r"(\bmarket cap [–-]|stock (price|quote)[ ,].*(quote|history|forecast|today in)|stock quote|holding history|etfs are buying|out?performs? competitors|underperforms? .*(competitors|market)|tokenized stock|what will it take|\bvs\.? |12.month price target|registers a bigger|moved (up|down) by [\d.]+%|\bGF (score|value)\b|^[A-Z]{1,5} holds \$|shares? (gap|cross)|52.week|new (1-year|12-month|one-year) (high|low)|hits new)", "páginas automáticas"),
    (r"\b(class action|shareholder alert|investor alert|investors? (who|with) (lost|losses|suffered)|law (firm|offices?)|LLP|lead plaintiff|rosen|levi & korsinsky|pomerantz|bronstein|hagens berman|encourages? investors|deadline (alert|reminder)|securities fraud (class|lawsuit)|faruqi|schall|halper sadeh)\b", "anúncios de advogados"),
    (r"\b(market (size|share|outlook|forecast|report|analysis|research)\b.*\b(20[2-9]\d|cagr|forecast|billion by)|cagr|global .* market (to|is|size)|industry report|market insights)\b", "relatórios comerciais"),
    (r"\b((shares?|stock) (position|holdings?|stake) (in|raised|lifted|lowered|trimmed|cut|increased|decreased)|(sells?|buys?|acquires?|purchases?|has \$[\d.,]+ \w+ (stake|position|holdings?)|takes? position|invests? \$|boosts? (stake|position|holdings?)|trims? (stake|position|holdings?)|raises? (stake|position|holdings?)|lowers? (stake|position|holdings?)|cuts? (stake|position|holdings?)|grows? (stake|position|holdings?)|reduces? (stake|position|holdings?)|increases? (stake|position|holdings?)|decreases? (stake|position|holdings?)|holdings? in)\b.*\b(shares of|advisors?|capital management|wealth|asset management|llc|l\.?p\.?|inc\.? /|partners|bank of|trust co|pension|investment management|stake in|shares sold|new position))\b", "mexidas de fundos"),
    (r"\b(stock forecasts?|price prediction|price forecast|price target \d{4}|resistance|support next|support level|technical analysis|chart (pattern|signals?)|moving average|crosse[sd] (above|below)|options? (activity|traders?|volume)|implied volatility|trading (range|signals?)|swing trad|day trad|elliott|fibonacci|short interest|zacks rank|relative strength|rs rating|golden cross|death cross)\b", "previsões automáticas"),
    (r"(\$1,?000|\$10,?000|\$100,?000|\$500)\b.*\b(invest|worth|today|years? ago)|\b(if you('d| had)? invested|\d+ (best|top|great|magnificent|unstoppable|no-brainer|monster|brilliant|cheap|stocks?|reasons|things|dividend)|better buy|best .*stocks?|should you (buy|invest|sell)|is it (too late|time)|(a|still a|is .* a) (buy|sell|screaming buy)\b|time to (buy|sell)|buy (now|the dip|right now|before|hand over fist)|prediction:|here('s| is) (why|what|how|where|the)|why (i|you|this|investors should|now)|my (top|favorite)|millionaire|retire|forget|move over|cathie wood|warren buffett|jim cramer|cramer|motley)", "opinião e listas"),
    (r"\b(insider (sells?|sold|selling|buys?|trading)|(ceo|cfo|director|evp|svp|vp|coo|officer) .*\b(sells?|sold|unloads?)\b.*\b(shares|stock|\$)|form (4|144|8-k|10-[kq]|13[dfg])|ex-dividend|declares? (quarterly|monthly|regular) (cash )?dividend|dividend (date|declared|payable)|to (present|participate|speak|attend|host|webcast) |conference call|earnings (date|preview|call transcript|transcript|calendar)|q[1-4] 20\d\d earnings call|annual meeting|reminder)\b", "rotina"),
    (r"\b(horoscope|recipe|deals? (on|of the day)|(black friday|cyber monday|christmas|holiday|boxing day) (deals?|sales?|gift)|review:|how to watch|best buy deals|coupon|promo code|giveaway|sweepstakes|obituary)\b", "consumo"),
]]


@dataclass(slots=True)
class Art:
    title: str
    publisher: str
    url: str
    published_at: datetime
    tickers: list


def db() -> sqlite3.Connection:
    p = str(D.pasta() / "noticias.db")
    if _con.get("p") != p:
        c = sqlite3.connect(p, check_same_thread=False, timeout=20)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("CREATE TABLE IF NOT EXISTS n(id TEXT PRIMARY KEY, titulo TEXT, fonte TEXT, url TEXT, em INTEGER, visto INTEGER, tickers TEXT, lixo TEXT)")
        c.execute("CREATE INDEX IF NOT EXISTS i_em ON n(em)")
        c.execute("CREATE TABLE IF NOT EXISTS t(sym TEXT, id TEXT, em INTEGER, PRIMARY KEY(sym,id))")
        c.execute("CREATE TABLE IF NOT EXISTS c(hora INTEGER, chave TEXT, n INTEGER, PRIMARY KEY(hora,chave))")
        c.commit()
        _con.update(p=p, c=c)
    return _con["c"]


# ------------------------------------------------------------------ de quem fala a notícia
_CH: dict[str, list] = {}
CURTAS = {"visa", "target", "block", "gap", "ford", "delta", "match", "carnival", "oracle", "snap", "unity", "corning", "progressive", "southern", "dominion", "chubb", "ross", "best buy", "discover", "public storage", "general", "monday", "toast", "root", "affirm", "opendoor", "okta", "box", "arm", "dow", "ball", "nucor", "crown", "emcor", "dover", "copart", "sea", "nu", "on", "arch", "allstate", "travelers", "constellation", "sandisk", "navan", "figma", "circle", "core", "hims", "hinge", "life time", "compass", "bumble", "peloton", "wolfspeed", "applied", "lucid", "lemonade", "upstart", "sprouts", "waters", "archer", "joby", "rocket", "summit", "guardant", "exact", "natera", "insulet", "gentex", "chart", "trade desk", "strategy", "gemini", "bullish", "sharplink", "mastercard"}
AMBIG = {"jacobs", "edison", "carrier", "planet", "nasdaq", "visa", "target", "block", "gap", "match", "carnival", "snap", "unity", "progressive", "southern", "discover", "general", "monday", "toast", "root", "affirm", "box", "ball", "crown", "sea", "nu", "on", "arch", "travelers", "constellation", "circle", "core", "hinge", "life time", "compass", "applied", "lucid", "lemonade", "upstart", "sprouts", "waters", "archer", "rocket", "summit", "exact", "chart", "strategy", "gemini", "bullish", "best buy", "dow", "delta", "oracle", "ford", "arm", "ross", "dover", "corning"}


def _primeiras() -> dict:
    """Quantas empresas do universo começam pela mesma palavra (Waste Management e Waste Connections, por exemplo)."""
    if "_" not in _PR:
        from collections import Counter

        from .cerebro import nome

        _PR["_"] = Counter(nome(s).split(" ")[0].strip(",.").lower() for s in D.UNIVERSO if s != "GOOG")
    return _PR["_"]


_PR: dict = {}


def chaves(sym: str) -> list:
    """Expressões que provam que um título fala mesmo deste ativo (e não de uma palavra igual)."""
    if sym in _CH:
        return _CH[sym]
    if sym in D.CRIPTO:
        r = [CRYPTO_PATTERNS[sym]] if sym in CRYPTO_PATTERNS else [re.compile(rf"\b{re.escape(D.CRIPTO[sym])}\b", re.I)]
        if len(sym) >= 3 and sym not in ("LINK", "JUP", "TRUMP", "DOT", "ADA", "BONK", "PEPE"):
            r.append(re.compile(rf"\b{sym}\b"))
        _CH[sym] = r
        return r
    from .cerebro import nome

    nm = nome(sym)
    base = re.sub(r"[,.]", "", nm).strip()
    r = [re.compile(rf"\((?:[A-Za-z ]+:\s*)?{re.escape(sym)}\)|\${re.escape(sym)}\b" + (rf"|\b{re.escape(sym)}\b" if len(sym) >= 3 and sym not in PALAVRAS else ""))]
    partes = base.split(" ")
    cand = {base}
    if len(partes[0]) >= 4 and _primeiras()[partes[0].lower()] < 2 and partes[0].lower() not in N.GENERIC and partes[0].lower() not in AMBIG:
        cand.add(partes[0])
    if len(partes) >= 3:
        cand.add(" ".join(partes[:2]))
    if sym in ALCUNHAS:
        cand |= set(ALCUNHAS[sym])
    for x in cand:
        if x.lower() in AMBIG:
            r.append(re.compile(rf"(?<!Price )(?<!price )\b{re.escape(x)}(?:'s|’s)?\s+(?:stock|shares?|Corp|Inc|Co\b|CEO|stores?|earnings|Motor|Air|Lines|sales|quarterly|says|to |and |will |beats|misses|raises|cuts|reports|posts|jumps|falls|drops|rises|surges|plunges)|(?:^|of |at |by |from )\s*{re.escape(x)}(?:'s|’s)\b"))
        else:
            r.append(re.compile(rf"(?<![A-Za-z]){re.escape(x)}(?![A-Za-z])"))
    _CH[sym] = r
    return r


PALAVRAS = {"ALL", "ARE", "BIG", "CAT", "COST", "FAST", "HAS", "KEY", "LOW", "NOW", "ON", "ONE", "OUT", "SO", "WELL", "ICE", "PATH", "DASH", "HOOD", "SNOW", "NET", "ELF", "BILL", "TEAM", "CARR", "HUM", "MOD", "PM", "IT", "EAT", "WING", "CAVA", "SHOP", "ACM", "FIX", "EME", "CMS", "AXON", "APP", "DOW", "GAP", "COIN", "RIOT", "MARA", "HUT", "SITM", "ALAB", "BRO", "WAT", "RUN", "SUN", "GAS", "CEG", "USA", "WAR", "TECH", "GOLD", "FUN", "CAR", "REAL", "OPEN", "PLAY", "GRAB", "LITE", "TOST", "PEN", "NEW", "FOX", "SEE", "AIR", "LUNR", "HAS", "ALLE", "DECK", "MAT", "POOL", "ROOT", "FIG", "BE", "ASTS", "VERA", "CDE", "EGO"}
ALCUNHAS = {"GOOGL": ["Google", "Alphabet"], "GOOG": ["Google", "Alphabet"], "META": ["Meta", "Facebook", "Instagram"], "MSFT": ["Microsoft"], "AMZN": ["Amazon"], "BRK-B": ["Berkshire"], "GS": ["Goldman Sachs", "Goldman"], "JPM": ["JPMorgan", "JP Morgan"], "KO": ["Coca-Cola"], "PG": ["Procter & Gamble", "P&G"], "JNJ": ["Johnson & Johnson", "J&J"], "LLY": ["Eli Lilly", "Lilly"], "MRK": ["Merck"], "BMY": ["Bristol Myers", "Bristol-Myers"], "UNH": ["UnitedHealth"], "MSTR": ["MicroStrategy", "Strategy Inc", "Saylor"], "TSM": ["TSMC"], "AMD": ["AMD"], "NVDA": ["Nvidia", "NVIDIA"], "TMUS": ["T-Mobile"], "XOM": ["Exxon"], "CVX": ["Chevron"], "HD": ["Home Depot"], "MCD": ["McDonald's", "McDonald’s"], "WMT": ["Walmart"], "DIS": ["Disney"], "BA": ["Boeing"], "LOW": ["Lowe's", "Lowe’s"], "MS": ["Morgan Stanley"], "BAC": ["Bank of America"], "C": ["Citigroup", "Citi"], "WFC": ["Wells Fargo"], "NFLX": ["Netflix"], "TSLA": ["Tesla"], "AAPL": ["Apple"], "MU": ["Micron"], "PLTR": ["Palantir"], "SIG": ["Signet"], "CRM": ["Salesforce"], "NOW": ["ServiceNow"], "ABNB": ["Airbnb"], "UBER": ["Uber"], "HOOD": ["Robinhood"], "COIN": ["Coinbase"], "PYPL": ["PayPal"], "XYZ": ["Block Inc", "Cash App"], "INTC": ["Intel"], "QCOM": ["Qualcomm"], "AVGO": ["Broadcom"], "T": ["AT&T"], "VZ": ["Verizon"], "F": ["Ford Motor"], "GM": ["General Motors", "GM"], "GE": ["GE Aerospace"], "LMT": ["Lockheed"], "RTX": ["RTX", "Raytheon"], "CAT": ["Caterpillar"], "DE": ["John Deere", "Deere"], "UPS": ["UPS"], "FDX": ["FedEx"], "PEP": ["PepsiCo"], "MO": ["Altria"], "PM": ["Philip Morris"], "ORCL": ["Oracle Corp", "Oracle stock", "Oracle's"], "HUM": ["Humana"], "ELV": ["Elevance"], "CI": ["Cigna"], "CVS": ["CVS"], "MRNA": ["Moderna"], "PFE": ["Pfizer"], "GILD": ["Gilead"], "NKE": ["Nike"], "SBUX": ["Starbucks"]}
_RE_RAPIDO: dict = {}


def de_quem(titulo: str, so: list[str] | None = None) -> list[str]:
    """Ativos de que o título fala. Pré-filtro por primeira letra/palavra para aguentar milhares de títulos."""
    if so is not None:
        r = [s for s in so if any(p.search(titulo) for p in chaves(s))]
        return [s for s in r if not _so_opina(titulo, s, r)]
    if not _RE_RAPIDO:
        idx: dict[str, set] = defaultdict(set)
        for s in D.UNIVERSO:
            from .cerebro import nome

            nm = re.sub(r"[,.]", "", nome(s)).split(" ")
            for w in {nm[0], s, *(a.split(" ")[0] for a in ALCUNHAS.get(s, []))}:
                idx[re.sub(r"[^a-z0-9]", "", w.lower())].add(s)
        _RE_RAPIDO.update(idx)
    out = []
    pal = {re.sub(r"[^a-z0-9]", "", re.sub(r"(['’]s)$", "", w.lower())) for w in re.split(r"[\s\-(:/]+", titulo)}
    cand = set().union(*(_RE_RAPIDO.get(w, ()) for w in pal)) if pal else set()
    for s in cand:
        if any(p.search(titulo) for p in chaves(s)):
            out.append(s)
    for s in D.CRIPTO:
        if any(p.search(titulo) for p in chaves(s)):
            out.append(s)
    return [s for s in out if not _so_opina(titulo, s, out)]


CORRETORAS = {"GS", "MS", "JPM", "C", "BAC", "WFC", "TFC", "KEY", "RJF", "SF", "EVR", "PIPR", "JEF", "NTRS", "STT", "BLK", "USB", "PNC", "HBAN", "CFG", "FITB", "RF", "MTB"}
_OPINA = re.compile(r"\b(price target|targets?|rating|upgrades?|downgrades?|analysts?|says?|sees?|warns?|forecasts?|expects?|predicts?|strategists?|economists?|reiterat\w+|initiat\w+|coverage|top picks?|conviction|recommends?|names?|bets?)\b", re.I)


def _so_opina(titulo: str, s: str, todos: list[str]) -> bool:
    """O banco aparece como analista (\"Citigroup corta a Intuit\") e não como assunto da notícia."""
    if s == "NDAQ":
        return not re.search(r"\bNasdaq,? Inc|NASDAQ:\s*NDAQ|\bNDAQ\b", titulo)
    if s not in CORRETORAS or not _OPINA.search(titulo):
        return False
    if any(x not in CORRETORAS for x in todos):
        return True
    for p in chaves(s):
        for m in p.finditer(titulo):
            if re.search(r"\b(at|by|from|to)\s+$", titulo[:m.start()], re.I) and not re.search(r"\b(upgraded?|downgraded?)\b.*$", titulo[m.end():], re.I) or re.match(r"(['’]s \w+)?\s+(says?|sees?|warns?|forecasts?|expects?|predicts?|strategists?|economists?|analysts?|recommends?|names?|bets?|upgrades?|downgrades?|raises? .*target|cuts? .*target)", titulo[m.end():], re.I):
                return True
    return False


def lixo(titulo: str) -> str | None:
    return next((t for p, t in LIXO if p.search(titulo)), None)


def _norma(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def guardar(itens: list[dict]) -> dict:
    """Mete as notícias novas na base de dados. Devolve quantas entraram, repetidas, lixo e com ativo."""
    agora = int(time.time())
    lim = agora - DIAS * 86400
    r = defaultdict(int)
    with _tr:
        c = db()
        ids = {}
        for i in itens:
            em = int(i["published_at"].replace(tzinfo=timezone.utc).timestamp())
            if em < lim or em > agora + 900:
                continue
            t = N.sanitize(i["title"], 300)
            if len(t) < 15:
                continue
            ids.setdefault(hashlib.sha1(f"{_norma(t)}|{i['publisher'].lower()}".encode()).hexdigest()[:20], (t, i, em))
        r["lidas"] = len(itens)
        ja = set()
        ks = list(ids)
        for k in range(0, len(ks), 800):
            q = ks[k:k + 800]
            ja |= {x[0] for x in c.execute(f"SELECT id FROM n WHERE id IN ({','.join('?' * len(q))})", q)}
        r["repetidas"] = len(itens) - (len(ids) - len(ja))
        linhas, tags = [], []
        for h, (t, i, em) in ids.items():
            if h in ja:
                continue
            lx = lixo(t)
            tk = de_quem(t)
            if len(tk) > 5:  # listas com muitas ações não dizem nada de cada uma
                tk, lx = [], lx or "opinião e listas"
            r["lixo" if lx else "uteis"] += 1
            if lx:
                r["lixo:" + lx] += 1
            linhas.append((h, t, (i["publisher"] or "")[:80], i["url"][:900], em, agora, json.dumps(tk), lx))
            tags += [(s, h, em) for s in tk]
        c.executemany("INSERT OR IGNORE INTO n VALUES(?,?,?,?,?,?,?,?)", linhas)
        c.executemany("INSERT OR IGNORE INTO t VALUES(?,?,?)", tags)
        hora = agora // 3600
        c.executemany("INSERT INTO c VALUES(?,?,?) ON CONFLICT(hora,chave) DO UPDATE SET n=n+excluded.n", [(hora, k, v) for k, v in r.items() if v])
        c.commit()
    r["novas"] = len(linhas)
    return dict(r)


def limpar() -> None:
    lim = int(time.time()) - DIAS * 86400
    with _tr:
        c = db()
        c.execute("DELETE FROM n WHERE em<?", (lim,))
        c.execute("DELETE FROM t WHERE em<?", (lim,))
        c.execute("DELETE FROM c WHERE hora<?", (lim // 3600,))
        c.commit()


def rever() -> int:
    """Volta a arrumar o que está guardado (usado quando as regras de leitura mudam)."""
    with _tr:
        c = db()
        rows = c.execute("SELECT id,titulo,em FROM n").fetchall()
        c.execute("DELETE FROM t")
        for h, t, em in rows:
            tk, lx = de_quem(t), lixo(t)
            if len(tk) > 5:
                tk, lx = [], lx or "opinião e listas"
            c.execute("UPDATE n SET tickers=?,lixo=? WHERE id=?", (json.dumps(tk), lx, h))
            c.executemany("INSERT OR IGNORE INTO t VALUES(?,?,?)", [(s, h, em) for s in tk])
        c.commit()
    return len(rows)


def _art(x) -> Art:
    return Art(x[0], x[1], x[2], datetime.fromtimestamp(x[3], timezone.utc).replace(tzinfo=None), json.loads(x[4]))


def _q(sql: str, a=()) -> list:
    with _tr:
        return db().execute(sql, a).fetchall()


def recentes(horas: float = 24, limite: int = 20000) -> list[Art]:
    return [_art(x) for x in _q("SELECT titulo,fonte,url,em,tickers FROM n WHERE em>=? AND lixo IS NULL ORDER BY em DESC LIMIT ?", (int(time.time() - horas * 3600), limite))]


def indice(dias: float = 4) -> dict[str, list[Art]]:
    out: dict[str, list] = defaultdict(list)
    for x in _q("SELECT n.titulo,n.fonte,n.url,n.em,n.tickers,t.sym FROM t JOIN n ON n.id=t.id WHERE t.em>=? AND n.lixo IS NULL ORDER BY t.em DESC", (int(time.time() - dias * 86400),)):
        out[x[5]].append(_art(x[:5]))
    return out


def do_ativo(sym: str, dias: float = 4) -> tuple[list[Art], dict[str, int]]:
    """Notícias úteis do ativo e quantas foram postas de parte, por motivo."""
    lim = int(time.time() - dias * 86400)
    rows = _q("SELECT n.titulo,n.fonte,n.url,n.em,n.tickers,n.lixo FROM t JOIN n ON n.id=t.id WHERE t.sym=? AND t.em>=? ORDER BY t.em DESC LIMIT 600", (sym, lim))
    fora: dict[str, int] = defaultdict(int)
    for x in rows:
        if x[5]:
            fora[x[5]] += 1
    return [_art(x[:5]) for x in rows if not x[5]], dict(fora)


def contas() -> dict:
    """Números de quanto foi lido, para mostrar de onde vem a análise."""
    h = int(time.time())
    a = _q("SELECT COUNT(*),COUNT(DISTINCT fonte),SUM(lixo IS NOT NULL) FROM n WHERE visto>=?", (h - 86400,))[0]
    b = _q("SELECT COUNT(*),COUNT(DISTINCT fonte) FROM n")[0]
    hora = _q("SELECT COUNT(*) FROM n WHERE visto>=?", (h - 3600,))[0][0]
    cob = _q("SELECT COUNT(DISTINCT sym) FROM t WHERE em>=?", (h - 4 * 86400,))[0][0]
    motivos = {x[0][5:]: x[1] for x in _q("SELECT chave,SUM(n) FROM c WHERE hora>=? AND chave LIKE 'lixo:%' GROUP BY chave ORDER BY 2 DESC", (h // 3600 - 24,))}
    rep = (_q("SELECT SUM(n) FROM c WHERE hora>=? AND chave='repetidas'", (h // 3600 - 24,))[0][0]) or 0
    return {"dia": a[0], "fontes": a[1], "lixo": a[2] or 0, "total": b[0], "fontes_total": b[1], "hora": hora, "ativos": cob, "motivos": motivos, "repetidas": rep, "em": ESTADO["em"], "volta": ESTADO["volta"]}


# ------------------------------------------------------------------ recolha em paralelo
def _bing(txt: str) -> list[dict]:
    """O Bing diz a fonte e o endereço verdadeiro noutros campos."""
    from email.utils import parsedate_to_datetime
    from html import unescape
    from urllib.parse import parse_qs, urlparse

    out = []
    for b in re.findall(r"<item>(.*?)</item>", txt, re.S):
        g = lambda k: unescape((re.search(rf"<{k}[^>]*>(.*?)</{k}>", b, re.S) or [None, ""])[1]).strip()  # noqa: E731
        try:
            em = parsedate_to_datetime(g("pubDate")).astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            continue
        link = g("link")
        real = (parse_qs(urlparse(unescape(link)).query).get("url") or [link])[0]
        if g("title") and real.startswith("http"):
            out.append({"title": g("title"), "publisher": re.sub(r" on MSN(\.com)?$", "", g("News:Source")) or urlparse(real).netloc.removeprefix("www."), "url": real, "published_at": em, "summary": "", "tickers": []})
    return out


async def _um(c: httpx.AsyncClient, sem: asyncio.Semaphore, url: str, pub: str) -> list[dict]:
    async with sem:
        try:
            r = await c.get(url)
            if r.status_code == 429:
                log.info("notícias: %s pediu para abrandar", url[:60])
                if "news.google.com" in url:
                    ESTADO["pausa"] = time.time() + 300
                return []
            if r.status_code != 200:
                return []
            return _bing(r.text) if "bing.com" in url else N.parse_rss(r.content, pub)
        except Exception:  # noqa: BLE001 — uma fonte em baixo não trava as outras
            return []


async def recolher(prioridade: list[str] = (), google: int = 14, bing: int = 26) -> dict:
    """Uma passagem: fontes diretas, temas do mundo, ativos em destaque e mais um bloco de ativos (roda por todos).

    Reparte os pedidos por dois motores de busca, para cobrir tudo sem abusar de nenhum."""
    g, bg = "https://news.google.com/rss/", "https://www.bing.com/news/search?format=rss&q="
    from urllib.parse import quote_plus

    from .cerebro import nome

    todos = [*D.UNIVERSO, *D.CRIPTO]
    k, n = ESTADO["cursor"], ESTADO.setdefault("passo", 0)
    ok_g = time.time() > ESTADO.get("pausa", 0)
    if not ok_g:
        google, bing = 0, 40
    bloco = [todos[(k + i) % len(todos)] for i in range(google + bing)]
    q = lambda s: quote_plus(f'"{nome(s)}" crypto' if s in D.CRIPTO else f'"{nome(s)}" {s} stock')  # noqa: E731
    specs, lento = list(DIRETAS), []
    if ok_g:
        if n % 4 == 0:
            lento += [(g + f"headlines/section/topic/{s}?{EN[1:]}", "") for s in SECOES]
        lento += [(g + f"search?q={quote_plus(x)}+when:1d{EN}", "") for x in (TEMAS_Q[(n * 4 + i) % len(TEMAS_Q)] for i in range(4))]
        lento += [(g + f"search?q={q(s)}+when:{2 if s in prioridade else 4}d{EN}", "") for s in dict.fromkeys([*prioridade, *bloco[:google]])]
    else:
        specs += [(bg + quote_plus(x) + "&qft=interval%3d%227%22", "") for x in (TEMAS_Q[(n * 6 + i) % len(TEMAS_Q)] for i in range(6))]
        specs += [(bg + q(s), "") for s in prioridade]
    specs += [(bg + q(s), "") for s in bloco[google:]]
    if k + len(bloco) >= len(todos):
        ESTADO["volta"] = D.agora()
    ESTADO.update(passo=n + 1, cursor=(k + len(bloco)) % len(todos))
    sem, sg = asyncio.Semaphore(PARALELO), asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=15, headers=D.UA, follow_redirects=True) as c:
        lotes = await asyncio.gather(*(_um(c, sem, u, p) for u, p in specs), *(_um(c, sg, u, p) for u, p in lento))
    itens = [x for b in lotes for x in b]
    r = await asyncio.to_thread(guardar, itens)
    ESTADO["em"] = D.agora()
    if n % 60 == 1:
        await asyncio.to_thread(limpar)
    return {**r, "pedidos": len(specs) + len(lento), "fontes_ok": sum(bool(b) for b in lotes)}
