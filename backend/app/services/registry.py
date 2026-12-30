"""Instâncias partilhadas dos adaptadores (substituíveis nos testes)."""
from __future__ import annotations

from ..providers.coinbase import CoinbaseProvider
from ..providers.finnhub import FinnhubProvider
from ..providers.fx import FrankfurterProvider
from ..providers.llm import FallbackLLM, build as build_llm
from ..providers.twelvedata import TwelveDataProvider
from ..providers.yahoo import YahooProvider

_instances: dict = {}


def _get(key, factory):
    if key not in _instances:
        _instances[key] = factory()
    return _instances[key]


def finnhub() -> FinnhubProvider:
    return _get("finnhub", FinnhubProvider)


def twelvedata() -> TwelveDataProvider:
    return _get("twelvedata", TwelveDataProvider)


def coinbase() -> CoinbaseProvider:
    return _get("coinbase", CoinbaseProvider)


def yahoo() -> YahooProvider:
    return _get("yahoo", YahooProvider)


def yahoo_fund():
    from ..providers.yahoo import YahooFundamentals

    return _get("yahoo_fund", YahooFundamentals)


def lstc():
    from ..providers.lstc import LSTCProvider

    return _get("lstc", LSTCProvider)


def coingecko():
    from ..providers.coingecko import CoinGeckoProvider

    return _get("coingecko", CoinGeckoProvider)


def fx() -> FrankfurterProvider:
    return _get("fx", FrankfurterProvider)


def llm() -> FallbackLLM:
    """IA principal (ex.: Gemini) com reserva automática (ex.: Groq) quando a principal falha."""
    return _get("llm", build_llm)


def override(key: str, instance) -> None:
    _instances[key] = instance


def reset() -> None:
    _instances.clear()
