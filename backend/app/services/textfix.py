"""Acabamento dos textos gerados: nomes de empresas e fontes limpos, pontuação certa e frases bem terminadas.

Aplicado a tudo o que a análise guarda (resumos, pontos de cada agente, relatório), para que nada apareça
com ".." , espaços antes da vírgula, "etfs" em minúsculas ou "Coreweave -Cl A".
"""
from __future__ import annotations

import re

_CLASS = [
    (re.compile(r"\s*-\s*(?:ADR|ADS|Sponsored ADR)\b\.?", re.I), ""),          # "Tenaris Sa-Adr"
    (re.compile(r"\s*-\s*Cl(?:ass)?\.?\s*[A-C]\b\.?", re.I), ""),        # "Coreweave -Cl A"
    (re.compile(r"\s+Cl(?:ass)?\.?\s+[A-C]\b\.?", re.I), ""),            # "Alphabet Cl A"
    (re.compile(r"\s+Class\s+[A-C]\s+(?:Common\s+)?(?:Stock|Shares)?\b", re.I), ""),
    (re.compile(r"(Inc|Corp|Ltd)\.?\s*-\s*[A-C]\b", re.I), r"\1."),      # "Klaviyo Inc.-A", "Bloom Energy Corp.- A"
    (re.compile(r"\s+-\s*[A-C]$"), ""),
    (re.compile(r"\s+(?:Common\s+Stock|Ordinary\s+Shares|American\s+Depositary\s+Shares?|ADR)\b.*$", re.I), ""),
]
_SUFFIX = re.compile(r",?\s+(Inc|Incorporated|Corp|Corporation|Co|Company|Ltd|Limited|Plc|N\.?V|S\.?A|AG|SE|Holdings?|Group)\.?$", re.I)
ACRONYMS = ("ETFs", "ETF", "IA", "EUA", "BCE", "FDA", "SEC", "CEO", "IPO", "PIB", "UE", "OPEP", "NFT", "DeFi")


# palavras com maiúsculas próprias (quando só há o nome em "Title Case")
CASE = {w.lower(): w for w in (
    "NVIDIA", "JPMorgan", "CoreWeave", "UiPath", "PayPal", "eBay", "iRobot", "AMD", "IBM", "ASML", "SAP", "AT&T", "HP", "HSBC",
    "ING", "BNP", "UBS", "BP", "3M", "ExxonMobil", "PepsiCo", "McDonald's", "AbbVie", "GoDaddy", "DoorDash", "CrowdStrike",
    "MongoDB", "HubSpot", "DocuSign", "ServiceNow", "SoFi", "SoundHound", "IonQ", "GitLab", "AppLovin", "MicroStrategy",
    "BlackRock", "BlackBerry", "FedEx", "NextEra", "LyondellBasell", "TJX", "CVS", "UPS", "AMC", "GE", "ADR", "ETF", "USA",
)}

def fix_case(name: str) -> str:
    """'Jpmorgan Chase & Co.' -> 'JPMorgan Chase & Co.'; 'Amazon.Com Inc.' -> 'Amazon.com Inc.'."""
    n = re.sub(r"\.Com\b", ".com", name or "")
    return re.sub(r"[A-Za-z0-9&']+", lambda m: CASE.get(m.group(0).lower(), m.group(0)), n)


def nice_name(name: str | None, keep_suffix: bool = False) -> str:
    """'Klaviyo Inc.-A' -> 'Klaviyo'; 'Coreweave -Cl A' -> 'Coreweave'; 'Alphabet Inc Class A' -> 'Alphabet'."""
    n = fix_case(re.sub(r"\s{2,}", " ", (name or "").replace(",", " ").strip()))
    for rx, rep in _CLASS:
        n = rx.sub(rep, n).strip()
    if not keep_suffix:
        for _ in range(2):
            n = _SUFFIX.sub("", n).strip()
    n = re.sub(r"\.{2,}", ".", n).rstrip(" -&,")
    return n or (name or "").strip()


def nice_publisher(p: str | None) -> str:
    """'www.tmgm.com' -> 'tmgm.com'; tira espaços a mais."""
    p = re.sub(r"\s{2,}", " ", (p or "").strip())
    return re.sub(r"^(https?://)?(www\.)", "", p, flags=re.I)


def lower_first(s: str) -> str:
    """Minúscula só na primeira letra e só se não for uma sigla ('ETFs', 'IA' ficam)."""
    if not s or s[:2].isupper() or any(s.startswith(a) for a in ACRONYMS):
        return s
    return s[:1].lower() + s[1:]


def polish(t: str | None) -> str:
    if not t:
        return t or ""
    s = re.sub(r"\s+", " ", t).strip()
    s = re.sub(r"\s+([,.;:!?%)])", r"\1", s)        # sem espaço antes da pontuação
    s = re.sub(r"([(])\s+", r"\1", s)
    s = re.sub(r"\.{2,}(?!\.)", ".", s.replace("…", "\u0000")).replace("\u0000", "…")  # ".." -> "."
    s = re.sub(r"([,;:])(?=[^\s\d])", r"\1 ", s)      # espaço depois da vírgula (não em números)
    s = re.sub(r",\.", ".", s)
    s = re.sub(r"\b(etfs?)\b", lambda m: "ETFs" if m.group(1).lower() == "etfs" else "ETF", s, flags=re.I)
    s = re.sub(r"(\d)\.(\d+)\s?%", lambda m: f"{m.group(1)},{m.group(2)}%", s)  # decimais à portuguesa
    s = re.sub(r"\(\s*\)", "", s)
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    if s and s[-1] not in ".!?…:)»\"”":
        s += "."
    return s


def polish_tree(x):
    """Aplica polish aos campos de texto de agentes e relatório (summary, points, text)."""
    if isinstance(x, list):
        return [polish_tree(v) for v in x]
    if isinstance(x, dict):
        out = {}
        for k, v in x.items():
            if k in ("summary", "text") and isinstance(v, str):
                out[k] = polish(v)
            elif k == "points" and isinstance(v, list):
                out[k] = [polish(p) if isinstance(p, str) else p for p in v]
            elif isinstance(v, (dict, list)):
                out[k] = polish_tree(v)
            else:
                out[k] = v
        return out
    return x
