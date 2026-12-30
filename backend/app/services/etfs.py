"""ETFs: cabazes de muitas empresas (índices e setores). O sinal vem do ETF americano (20 anos de histórico),
a compra faz-se no ETF europeu equivalente (UCITS), em euros na Xetra: sem câmbio e sem o risco de uma só empresa.

Nota: na União Europeia os investidores particulares não podem comprar ETFs americanos (como o SPY); por isso a app
indica sempre a versão europeia, que segue o mesmo índice.
"""
from __future__ import annotations

import logging

from ..db import session_scope
from ..models import utcnow
from .prices import ensure_asset, ensure_history, get_asset, get_state, set_state

log = logging.getLogger(__name__)

# ETF americano (sinal) -> (ETF europeu em euros para comprar, nome simples)
MAP: dict[str, tuple[str, str]] = {
    "SPY": ("SXR8.DE", "S&P 500 (as 500 maiores dos EUA)"),
    "QQQ": ("SXRV.DE", "Nasdaq 100 (tecnológicas dos EUA)"),
    "IWM": ("ZPRR.DE", "Russell 2000 (pequenas empresas dos EUA)"),
    "XLF": ("ZPDF.DE", "Setor financeiro dos EUA"),
    "XLK": ("ZPDT.DE", "Setor tecnológico dos EUA"),
    "XLE": ("ZPDE.DE", "Setor da energia dos EUA"),
    "XLV": ("ZPDH.DE", "Setor da saúde dos EUA"),
    "XLY": ("ZPDD.DE", "Consumo não essencial dos EUA"),
    "XLP": ("ZPDS.DE", "Consumo essencial dos EUA"),
    "XLI": ("ZPDI.DE", "Setor industrial dos EUA"),
    "XLU": ("ZPDU.DE", "Eletricidade, água e gás dos EUA"),
    "XLC": ("ZPDK.DE", "Comunicações dos EUA"),
    "SMH": ("VVSM.DE", "Semicondutores (chips)"),
    "GLD": ("4GLD.DE", "Ouro"),
    "EEM": ("IS3N.DE", "Mercados emergentes"),
    "VGK": ("EUNK.DE", "Europa (grandes empresas)"),
    "EWG": ("EXS1.DE", "Alemanha (DAX)"),
}
KEY = "etf_ucits"


def name_of(sym: str) -> str | None:
    v = MAP.get(sym)
    return v[1] if v else None


def ucits_of(sym: str) -> str | None:
    v = MAP.get(sym)
    return v[0] if v else None


async def sync() -> dict:
    """Garante que os ETFs (americanos e europeus) existem, têm histórico diário e cotação atualizada."""
    new = []
    with session_scope() as s:
        for us, (eu, nm) in MAP.items():
            a = get_asset(s, us)
            if a is None:
                a = ensure_asset(s, us, "etf", name=nm)
                new.append(a.id)
            if a.asset_type != "etf":
                a.asset_type = "etf"
            a.last_tracked_at = utcnow()  # mantém a cotação ao segundo
            b = get_asset(s, eu)
            if b is None:
                b = ensure_asset(s, eu, "etf", name=f"{nm} (UCITS, €)", currency="EUR", provider_symbol=eu)
                new.append(b.id)
            b.asset_type, b.currency, b.provider_symbol = "etf", "EUR", eu
            b.last_tracked_at = utcnow()
        ids = [x for x in new]
        all_ids = [get_asset(s, us).id for us in MAP]
    for i in all_ids + ids:
        try:
            await ensure_history(i, "1day", 400)
        except Exception as e:  # noqa: BLE001
            log.info("histórico ETF %s: %s", i, e)
    return {"etfs": len(MAP), "new": len(new)}


def ucits_quotes(s) -> dict:
    """{ETF americano: {"symbol": europeu, "price": €, "ts"}} a partir das cotações guardadas."""
    from sqlalchemy import select

    from ..models import Asset, Quote

    eus = {v[0]: k for k, v in MAP.items()}
    rows = s.execute(select(Asset.symbol, Quote.price, Quote.provider_ts).join(Quote, Quote.asset_id == Asset.id)
                     .where(Asset.symbol.in_(list(eus)))).all()
    out = {}
    for sym, px, ts in rows:
        if px:
            out[eus[sym]] = {"symbol": sym, "price": px, "ts": ts}
    set_state(s, KEY, {k: {"symbol": v["symbol"], "price": v["price"]} for k, v in out.items()})
    return out


def cached(s) -> dict:
    return get_state(s, KEY) or {}
