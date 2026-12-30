"""CoinGecko (sem chave): dimensão, oferta de moedas, liquidez e atividade dos programadores das criptomoedas."""
from __future__ import annotations

from .base import BaseProvider, RateLimiter

# símbolo → id do CoinGecko (as criptomoedas acompanhadas pela app)
IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "XRP": "ripple", "BNB": "binancecoin", "SOL": "solana", "DOGE": "dogecoin",
    "ADA": "cardano", "LINK": "chainlink", "AVAX": "avalanche-2", "LTC": "litecoin", "BCH": "bitcoin-cash",
    "DOT": "polkadot", "TRX": "tron", "TON": "the-open-network", "SHIB": "shiba-inu", "XLM": "stellar",
    "ATOM": "cosmos", "UNI": "uniswap", "NEAR": "near", "APT": "aptos", "ARB": "arbitrum", "OP": "optimism",
    "SUI": "sui", "PEPE": "pepe", "HBAR": "hedera-hashgraph", "ETC": "ethereum-classic", "FIL": "filecoin",
    "ICP": "internet-computer", "AAVE": "aave", "MATIC": "matic-network", "POL": "polygon-ecosystem-token",
}


class CoinGeckoProvider(BaseProvider):
    name = "coingecko"
    base_url = "https://api.coingecko.com/api/v3"

    def __init__(self, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(10, 60)), **kw)

    async def coin(self, symbol: str) -> dict | None:
        cid = IDS.get(symbol)
        if not cid:
            return None
        return await self.get_json(f"/coins/{cid}", {"localization": "false", "tickers": "false", "market_data": "true",
                                                     "community_data": "false", "developer_data": "true", "sparkline": "false"},
                                   cache_ttl=3600)
