"""Universo de ativos: criptomoedas seguidas e listas Top 10 fixas (configuráveis em Definições)."""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

# símbolo -> (nome, produto na Coinbase, padrão de reconhecimento nas notícias)
# Os padrões distinguem maiúsculas para evitar falsos positivos ("Stellar" a moeda vs "stellar" o adjetivo).
_C = [
    ("BTC", "Bitcoin", r"\b(Bitcoin|bitcoin|BTC)\b(?! Cash)"),
    ("ETH", "Ethereum", r"\b(Ethereum|ethereum|Ether|ETH)\b"),
    ("XRP", "XRP", r"\b(XRP|Ripple)\b"),
    ("BNB", "BNB", r"\b(BNB|Binance Coin)\b"),
    ("SOL", "Solana", r"\b(Solana|SOL)\b"),
    ("DOGE", "Dogecoin", r"\b(Dogecoin|DOGE)\b"),
    ("ADA", "Cardano", r"\b(Cardano)\b"),
    ("LINK", "Chainlink", r"\b(Chainlink)\b"),
    ("AVAX", "Avalanche", r"\b(AVAX|Avalanche(?= (network|blockchain|token|price|crypto)))\b"),
    ("LTC", "Litecoin", r"\b(Litecoin|LTC)\b"),
    ("DOT", "Polkadot", r"\b(Polkadot)\b"),
    ("BCH", "Bitcoin Cash", r"\b(Bitcoin Cash|BCH)\b"),
    ("XLM", "Stellar", r"\b(XLM|Stellar(?= (Lumens|network|price|XLM)))\b"),
    ("HBAR", "Hedera", r"\b(Hedera|HBAR)\b"),
    ("SHIB", "Shiba Inu", r"\b(Shiba Inu|SHIB)\b"),
    ("SUI", "Sui", r"\b(SUI|Sui(?= (network|blockchain|token|price|crypto|ecosystem)))\b"),
    ("UNI", "Uniswap", r"\b(Uniswap)\b"),
    ("AAVE", "Aave", r"\b(Aave|AAVE)\b"),
    ("NEAR", "NEAR Protocol", r"\b(NEAR Protocol|Near Protocol)\b"),
    ("APT", "Aptos", r"\b(Aptos)\b"),
    ("ICP", "Internet Computer", r"\b(Internet Computer|ICP)\b"),
    ("ATOM", "Cosmos", r"\b(Cosmos(?= (Hub|network|ATOM))|ATOM)\b"),
    ("FIL", "Filecoin", r"\b(Filecoin)\b"),
    ("ARB", "Arbitrum", r"\b(Arbitrum)\b"),
    ("PEPE", "Pepe", r"\b(PEPE|Pepe(?= (coin|token|memecoin)))\b"),
    ("TON", "Toncoin", r"\b(Toncoin|TON(?= (blockchain|network|token|price)))\b"),
    ("ONDO", "Ondo", r"\b(Ondo)\b"),
    ("RENDER", "Render", r"\b(Render Network|RENDER)\b"),
    ("INJ", "Injective", r"\b(Injective)\b"),
]
CRYPTO: dict[str, tuple[str, str]] = {s: (n, f"{s}-USD") for s, n, _ in _C}
CRYPTO_PATTERNS: dict[str, re.Pattern] = {s: re.compile(p) for s, _, p in _C}

DEFAULT_LISTS = {
    "stocks": ["NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "AVGO", "TSLA", "JPM", "NFLX"],
    "cryptos": ["BTC", "ETH", "XRP", "BNB", "SOL", "DOGE", "ADA", "LINK", "AVAX", "LTC"],
}


def crypto_in(text: str) -> set[str]:
    return {s for s, p in CRYPTO_PATTERNS.items() if p.search(text)}


def get_lists(s: Session) -> dict:
    from .prices import get_state

    import os

    if os.environ.get("HOT_ASSETS_NO_FIXED_LISTS") == "1":  # usado nos testes
        return {"stocks": [], "cryptos": []}
    st = get_state(s, "fixed_lists")
    return {"stocks": st["stocks"] if "stocks" in st else DEFAULT_LISTS["stocks"],
            "cryptos": st["cryptos"] if "cryptos" in st else DEFAULT_LISTS["cryptos"]}


def set_lists(s: Session, stocks: list[str], cryptos: list[str]) -> dict:
    from .prices import set_state

    clean = lambda xs: list(dict.fromkeys(x.strip().upper() for x in xs if x.strip()))[:10]  # noqa: E731
    lists = {"stocks": clean(stocks), "cryptos": [c for c in clean(cryptos) if c in CRYPTO]}
    set_state(s, "fixed_lists", lists)
    return lists
