"""Contas técnicas simples, em Python puro. São exatamente as mesmas que foram usadas nos testes ao passado."""
from __future__ import annotations

from math import sqrt


def media(c: list[float], n: int) -> float | None:
    return sum(c[-n:]) / n if len(c) >= n else None


def limiar_media(c: list[float], n: int) -> float | None:
    """Preço a partir do qual o fecho de hoje fica acima da sua média de n dias (a média também inclui o dia de hoje)."""
    return sum(c[-n:-1]) / (n - 1) if len(c) >= n else None


def voto(c: list[float]) -> dict:
    """Tendência de fundo: acima de quantas das quatro médias (20, 50, 100 e 200 dias) está o preço."""
    m = {n: media(c, n) for n in (20, 50, 100, 200)}
    acima = [n for n, v in m.items() if v and c[-1] > v]
    lim = sorted(x for x in (limiar_media(c, n) for n in (20, 50, 100, 200)) if x)
    return {"n": len(acima), "favor": len(acima) >= 3, "medias": m, "acima": acima,
            "limiar": lim[2] if len(lim) == 4 else None}  # para ter 3 votos tem de passar o 3.º limiar


def _rsi2_partes(c: list[float]) -> tuple[float, float]:
    g = p = 0.0
    for a, b in zip(c[-60:-1], c[-59:]):
        d = b - a
        g += 0.5 * (max(d, 0) - g)
        p += 0.5 * (max(-d, 0) - p)
    return g, p


def rsi2(c: list[float]) -> float:
    g, p = _rsi2_partes(c)
    return 100.0 if p == 0 else 100 - 100 / (1 + g / p)


def preco_recuo(c: list[float], alvo: float = 10.0) -> float | None:
    """Preço de hoje que transforma isto num recuo de curto prazo (RSI de 2 dias abaixo do alvo)."""
    g, p = _rsi2_partes(c[:-1])
    k = (100 - alvo) / alvo
    x = c[-2] - (k * g - p)
    return min(x, c[-2]) if x > 0 else None


def atr_pct(rows: list[list], n: int = 14) -> float | None:
    """Oscilação normal de um dia, em fração do preço."""
    if len(rows) < n + 5:
        return None
    pc = rows[0][4]
    a = rows[0][2] - rows[0][3]
    for _, _o, h, l, c, *_ in rows[1:]:
        a += (max(h - l, abs(h - pc), abs(l - pc)) - a) / n
        pc = c
    return a / pc if pc else None


def atr_fechos(c: list[float], n: int = 20) -> float | None:
    """Estimativa da mesma oscilação só com fechos (antes de chegarem as velas completas)."""
    if len(c) < n + 2:
        return None
    return 1.87 * sum(abs(b / a - 1) for a, b in zip(c[-n - 1:-1], c[-n:])) / n


def ret(c: list[float], n: int) -> float | None:
    return c[-1] / c[-n - 1] - 1 if len(c) > n and c[-n - 1] else None


def desvio(c: list[float], n: int) -> float | None:
    if len(c) < n + 1:
        return None
    r = [b / a - 1 for a, b in zip(c[-n - 1:-1], c[-n:])]
    m = sum(r) / n
    return sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) or None


def forca_acao(c: list[float]) -> float | None:
    """Subida dos últimos 12 meses (sem contar o último) a dividir pela agitação: subir com calma vale mais."""
    v = desvio(c, 60)
    return (c[-22] / c[-251] - 1) / v if v and len(c) >= 251 else None


def forca_cripto(c: list[float]) -> float | None:
    v = desvio(c, 30)
    return (c[-1] / c[-31] - 1) / v if v and len(c) >= 31 else None


def percentis(d: dict[str, float | None]) -> dict[str, float]:
    xs = sorted((v, k) for k, v in d.items() if v is not None)
    n = max(1, len(xs) - 1)
    return {k: round(i / n * 100, 1) for i, (_, k) in enumerate(xs)}


def num(x: float | None, d: int | None = None) -> str:
    """Número à portuguesa: 1 234,56 (casas decimais conforme o tamanho do preço)."""
    if x is None:
        return "—"
    if d is None:
        import math

        a = abs(x)
        d = 2 if a >= 10 else 3 if a >= 1 else min(10, 3 - math.floor(math.log10(a))) if a > 0 else 2
    return f"{x:,.{d}f}".replace(",", "\u202f").replace(".", ",").replace("-", "−")


def pc(x: float | None, d: int = 1, sinal: bool = True) -> str:
    """Percentagem a partir de fração: 0.031 -> +3,1%."""
    if x is None:
        return "—"
    return ("+" if sinal and x > 0 else "") + num(x * 100, d) + "%"
