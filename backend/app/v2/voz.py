"""A voz da app: um modelo que corre no próprio computador e fala português de Portugal (Sopro V2). Grátis, sem chaves, e nada sai daqui.

- Instala-se sozinha em segundo plano (cerca de 800 MB, uma só vez). Até lá, a página avisa e fica calada.
- As vozes são inventadas por computador. Cada uma tem uma gravação de referência em vozes/, feita já com sotaque de Portugal: é ela que segura o sotaque.
- Os números vão sempre por extenso: com algarismos, o modelo por vezes lia preços errados.
- Para cada frase devolve o som e o instante de cada palavra, para o ecrã acender o que está a ser dito.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

from . import dados as D

log = logging.getLogger(__name__)
PACOTE = "sopro>=2.2,<3"
MODELO = "sopro-v2-turbo"
FICHEIROS = ("config.json", "model.safetensors", "semantic_encoder.safetensors", "speaker_encoder.safetensors", "vocoder.safetensors", "tokenizer.model")
TAMANHO = 634_000_000
HZ = 24000
PADRAO = "M5"
VOZES = {"M5": ("Simão", "homem"), "M4": ("Vasco", "homem"), "M2": ("Duarte", "homem"), "F5": ("Leonor", "mulher")}
ESTADO: dict = {"fase": "por instalar", "parte": 0.0, "erro": None}
_tr, _uso = threading.Lock(), threading.Lock()
_m: dict = {}


# ------------------------------------------------------------------ números por extenso, em português de Portugal
_U = "zero um dois três quatro cinco seis sete oito nove dez onze doze treze catorze quinze dezasseis dezassete dezoito dezanove".split()
_D = ["", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa"]
_C = ["", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos", "seiscentos", "setecentos", "oitocentos", "novecentos"]
_FEM = re.compile(r"^(aç|notíci|font|compr|moed|vez|hor|sess|seman|condi|perd|vend|pess|empres|partes?$|média|situa|estão|mais$|criptomoed|libr)", re.I)


def _ate999(n: int, f: bool) -> str:
    if n == 100:
        return "cem"
    p = []
    if n >= 100:
        c = _C[n // 100]
        p.append(c[:-2] + "as" if f and n >= 200 else c)
    r = n % 100
    if r >= 20:
        p.append(_D[r // 10])
        r %= 10
    if r:
        p.append({1: "uma", 2: "duas"}.get(r, _U[r]) if f else _U[r])
    return " e ".join(p)


def extenso(n: int, f: bool = False) -> str:
    if n < 0:
        return "menos " + extenso(-n, f)
    if n == 0:
        return "zero"
    out = []
    for v, um, mais in ((10**9, "mil milhões", "mil milhões"), (10**6, "um milhão", "milhões"), (1000, "mil", "mil")):
        if n >= v:
            q, n = divmod(n, v)
            out.append(um if q == 1 else f"{_ate999(q, f and v == 1000) if q < 1000 else extenso(q)} {mais}")
    if n:
        liga = " e " if out and (n < 100 or n % 100 == 0) else " " if out else ""
        return " ".join(out) + liga + _ate999(n, f)
    return " ".join(out)


def _numero(t: str, f: bool) -> str:
    i, _, d = t.partition(",")
    s = extenso(int(i), f and not d)
    if d:
        z = len(d) - len(d.lstrip("0"))
        s += " vírgula " + " ".join(["zero"] * z + ([extenso(int(d))] if d.strip("0") else []))
    return s


SIGLAS = {"ETF": "é tê éfe", "IA": "i á", "EUA": "Estados Unidos", "VIX": "víx", "SEC": "sék", "NVIDIA": "Envídia", "Nvidia": "Envídia", "AMD": "á éme dê", "IBM": "i bê éme", "CEO": "cê é ó",
          "Ethereum": "Itírium", "cripto": "cripto", "stop": "stóp", "chips": "chipes"}


def palavras(texto: str) -> list[tuple[str, str]]:
    """Cada palavra do ecrã e a forma como se diz: [('96', 'noventa e seis'), ('dólares', 'dólares'), …]."""
    v = texto.split()
    out = []
    for i, w in enumerate(v):
        seg = re.sub(r"^[^\wÀ-ÿ]+", "", v[i + 1]) if i + 1 < len(v) else ""
        m = re.fullmatch(r"([^\w]*)(\d+(?:,\d+)?)([^\w]*)", w)
        if m:
            out.append((w, m[1] + _numero(m[2], bool(_FEM.match(seg))) + m[3]))
            continue
        m = re.fullmatch(r"([^\w]*)([\wÀ-ÿ]+)([^\w]*)", w)
        if m and m[2] in SIGLAS:
            out.append((w, m[1] + SIGLAS[m[2]] + m[3]))
        else:  # algarismos no meio de uma palavra: 24h, S1, 9.ª
            out.append((w, re.sub(r"\d+", lambda z: " " + extenso(int(z[0])) + " ", w).strip()))
    return out


def dito(texto: str) -> str:
    return re.sub(r"\s+", " ", " ".join(p for _, p in palavras(texto)))


# ------------------------------------------------------------------ instalar e carregar
def _pasta() -> Path:
    p = D.pasta().parent / "voz"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _tem_modelo() -> bool:
    p = _pasta() / "modelo-pt"
    return (p / "pronto").exists() and all((p / f).exists() for f in FICHEIROS)


def _tem_pacote() -> bool:
    try:
        importlib.invalidate_caches()
        return importlib.util.find_spec("sopro") is not None
    except (ImportError, ValueError):
        return False


def _instala() -> None:
    p = _pasta() / "modelo-pt"
    try:
        if not _tem_pacote():
            ESTADO.update(fase="a instalar", parte=0.02, erro=None)
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", PACOTE], capture_output=True, text=True, timeout=1800)
            if r.returncode or not _tem_pacote():
                raise RuntimeError("pip: " + (r.stderr or r.stdout)[-300:])
        if not _tem_modelo():
            ESTADO.update(fase="a descarregar", parte=0.1, erro=None)
            fim = threading.Event()

            def mede():
                while not fim.wait(1.0):
                    n = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0
                    ESTADO["parte"] = min(0.98, 0.1 + 0.88 * n / TAMANHO)
            threading.Thread(target=mede, daemon=True).start()
            try:
                from huggingface_hub import snapshot_download

                snapshot_download("samuel-vitorino/sopro-v2-turbo", local_dir=str(p), allow_patterns=list(FICHEIROS))
            finally:
                fim.set()
            (p / "pronto").write_text("ok")
            shutil.rmtree(_pasta() / "modelo", ignore_errors=True)  # a voz anterior, que tinha sotaque do Brasil
        ESTADO.update(fase="pronta", parte=1.0, erro=None)
        log.info("voz natural: pronta")
    except Exception as e:  # noqa: BLE001 — sem ela, a página avisa e fica calada
        log.warning("voz natural: %s", e)
        ESTADO.update(fase="erro", erro="Não consegui instalar a voz natural. Vê a ligação à internet e tenta outra vez.", em=time.time())


def prepara(forca: bool = False) -> dict:
    """Chama-se no arranque e quando a página pergunta: começa a instalação uma só vez."""
    with _tr:
        if ESTADO["fase"] in ("a instalar", "a descarregar"):
            return ESTADO
        if _tem_pacote() and _tem_modelo():
            ESTADO.update(fase="pronta", parte=1.0, erro=None)
        elif forca or ESTADO["fase"] == "por instalar" or ESTADO["fase"] == "erro" and time.time() - ESTADO.get("em", 0) > 1800:
            ESTADO.update(fase="a instalar", parte=0.01, erro=None)
            threading.Thread(target=_instala, daemon=True, name="voz").start()
    return ESTADO


def _motor():
    if "tts" not in _m:
        import torch
        from sopro import SoproTTS

        torch.set_num_threads(max(1, min(4, (os.cpu_count() or 2) - 1)))
        _m.update(tts=SoproTTS.from_pretrained(str(_pasta() / "modelo-pt"), device="cpu"), refs={})
    _m["uso"] = time.time()
    return _m["tts"]


def descansa() -> None:
    """Liberta a memória do modelo quando ninguém o usa há um quarto de hora."""
    with _uso:
        if "tts" in _m and time.time() - _m["uso"] > 900:
            _m.clear()


# ------------------------------------------------------------------ falar
def _tempos(som, pal: list[tuple[str, str]], dur: float) -> list[float]:
    """Instante em que começa cada palavra: pelo tamanho do que se diz, acertado pelas pausas verdadeiras do som."""
    import numpy as np

    pausa = lambda w: 7.0 if w[-1:] in ",;" else 11.0 if w[-1:] in ".:!?" else 0.0  # noqa: E731
    q = int(HZ * 0.02)
    e = np.sqrt(np.mean(som[: len(som) // q * q].reshape(-1, q) ** 2, axis=1)) if len(som) >= q else np.zeros(1)
    alto = e > max(1e-4, float(np.percentile(e, 90)) * 0.08)
    ini = float(np.argmax(alto)) * 0.02 if alto.any() else 0.0
    fim = float(len(alto) - np.argmax(alto[::-1])) * 0.02 if alto.any() else dur
    pesos = [sum(2.2 if c in "aeiouáéíóúâêôãõà" else 1.0 for c in re.sub(r"[^\wÀ-ÿ]", "", f).lower()) + 0.4 for _, f in pal]  # afinado contra 85 palavras medidas
    tot = sum(pesos) + sum(pausa(w) for w, _ in pal[:-1])
    esc = (fim - ini) / max(1, tot)
    t, ts = ini, []
    for (w, _), p in zip(pal, pesos):
        ts.append(t)
        t += (p + pausa(w)) * esc
    # as pausas reais (silêncios de mais de 90 ms) acertam o relógio em cada vírgula e ponto
    sil, k = [], 0
    while k < len(alto):
        if not alto[k]:
            j = k
            while j < len(alto) and not alto[j]:
                j += 1
            if j - k >= 5 and k and j < len(alto):
                sil.append((k * 0.02, j * 0.02))
            k = j
        k += 1
    anc = [(0, ini)]
    for i, (w, _) in enumerate(pal[:-1]):
        if pausa(w):
            c = [s for s in sil if abs(s[1] - ts[i + 1]) < 0.9 and s[1] > anc[-1][1] + 0.1]
            if c:
                anc.append((i + 1, min(c, key=lambda s: abs(s[1] - ts[i + 1]))[1]))
    anc.append((len(pal), fim))
    out = []
    for (a, ta), (b, tb) in zip(anc, anc[1:]):
        pp = pesos[a:b]
        s, x = sum(pp) + sum(pausa(w) for w, _ in pal[a:b - 1]), 0.0
        for j in range(a, b):
            out.append(round(ta + (tb - ta) * x / max(1e-6, s), 3))
            x += pesos[j] + (pausa(pal[j][0]) if j < b - 1 else 0)
    return out


def _chave(texto: str, voz: str) -> str:
    return hashlib.sha1(f"{MODELO}|2|{voz}|{texto}".encode()).hexdigest()[:20]


def ficheiro(ch: str) -> Path | None:
    f = _pasta() / "som" / f"{ch}.wav"
    return f if re.fullmatch(r"[0-9a-f]{20}", ch) and f.exists() else None


def _gera(m, ref, dizer: str):
    """O som de uma frase. O modelo às vezes engole ou repete palavras: se a duração não bate com o tamanho do texto, tenta outra vez."""
    import numpy as np
    import torch

    letras, melhor = len(re.sub(r"[^\wÀ-ÿ]", "", dizer)), None
    for semente in (2, 5, 11):
        torch.manual_seed(semente)
        w = m.synthesize(dizer, ref=ref, lang="pt")
        w = np.asarray(w.detach().cpu().numpy() if hasattr(w, "detach") else w, dtype=np.float32).squeeze()
        ritmo = letras / max(0.1, len(w) / HZ)  # letras por segundo: medido entre 9 e 17 nas frases boas
        desvio = abs(ritmo - 13)
        if melhor is None or desvio < melhor[0]:
            melhor = (desvio, w)
        if 7 <= ritmo <= 20 or letras < 12:
            break
    return melhor[1]


def fala(texto: str, voz: str = PADRAO) -> dict:
    """Faz (ou vai buscar) o som de uma frase. Corre fora do ciclo principal."""
    import numpy as np

    texto = re.sub(r"\s+", " ", texto).strip()[:600]
    voz = voz if voz in VOZES else PADRAO
    pal = palavras(texto)
    if not pal:
        raise ValueError("frase vazia")
    ch = _chave(texto, voz)
    som = _pasta() / "som"
    som.mkdir(exist_ok=True)
    f, j = som / f"{ch}.wav", som / f"{ch}.json"
    if f.exists() and j.exists():
        try:
            f.touch()
            return json.loads(j.read_text())
        except (OSError, ValueError):
            pass
    with _uso:
        m = _motor()
        if voz not in _m["refs"]:
            _m["refs"][voz] = m.prepare_reference(ref_audio_path=str(Path(__file__).parent / "vozes" / f"{voz}.flac"))
        w = _gera(m, _m["refs"][voz], " ".join(p for _, p in pal))
        _m["uso"] = time.time()
    pico = float(np.max(np.abs(w))) or 1.0
    w = w * min(3.0, 0.89 / pico)
    dur = len(w) / HZ
    r = {"id": ch, "dur": round(dur, 3), "t": _tempos(w, pal, dur)}
    tmp = f.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as x:
        x.setnchannels(1)
        x.setsampwidth(2)
        x.setframerate(HZ)
        x.writeframes((np.clip(w, -1, 1) * 32767).astype("<i2").tobytes())
    tmp.replace(f)
    j.write_text(json.dumps(r))
    _arruma(som)
    return r


def _arruma(som: Path, limite: int = 150_000_000) -> None:
    v = sorted(som.glob("*.wav"), key=lambda f: f.stat().st_mtime, reverse=True)
    tot = 0
    for f in v:
        tot += f.stat().st_size
        if tot > limite:
            f.unlink(missing_ok=True)
            f.with_suffix(".json").unlink(missing_ok=True)
