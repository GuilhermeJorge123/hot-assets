"""Notificações da própria app (Web Push), só com a biblioteca padrão.

A página instalada no telemóvel pede ao sistema (Apple, Google, Mozilla) um endereço para receber avisos. A app cifra cada aviso para esse
telemóvel (RFC 8291) e assina-o com a chave dela (VAPID, RFC 8292): quem o transporta não o consegue ler. Também abre a mensagem com que o
telemóvel entrega o endereço. Confirmado nos testes contra a biblioteca `cryptography`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import struct
import time
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)
# só se envia para os serviços de notificações conhecidos
HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def de64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ------------------------------------------------------------------ curva P-256
P = 2**256 - 2**224 + 2**192 + 2**96 - 1
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B_ = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _dobro(q):
    x, y, z = q
    if not y:
        return 0, 1, 0
    a = 3 * (x - z * z) * (x + z * z) % P
    s = 4 * x * y * y % P
    x3 = (a * a - 2 * s) % P
    return x3, (a * (s - x3) - 8 * pow(y, 4, P)) % P, 2 * y * z % P


def _soma(q, r):
    if not q[2]:
        return r
    if not r[2]:
        return q
    x1, y1, z1 = q
    x2, y2, z2 = r
    zz1, zz2 = z1 * z1 % P, z2 * z2 % P
    u1, u2, s1, s2 = x1 * zz2 % P, x2 * zz1 % P, y1 * zz2 * z2 % P, y2 * zz1 * z1 % P
    if u1 == u2:
        return _dobro(q) if s1 == s2 else (0, 1, 0)
    h, r_ = u2 - u1, s2 - s1
    h2 = h * h % P
    h3, v = h * h2 % P, u1 * h2 % P
    x3 = (r_ * r_ - h3 - 2 * v) % P
    return x3, (r_ * (v - x3) - s1 * h3) % P, h * z1 * z2 % P


def _vezes(k: int, p) -> tuple[int, int]:
    q, r = (0, 1, 0), (p[0], p[1], 1)
    for b in bin(k)[2:]:
        q = _dobro(q)
        if b == "1":
            q = _soma(q, r)
    zi = pow(q[2], P - 2, P)
    return q[0] * zi * zi % P, q[1] * zi * zi * zi % P


def _bytes(p) -> bytes:
    return b"\x04" + p[0].to_bytes(32, "big") + p[1].to_bytes(32, "big")


def _ponto(b: bytes) -> tuple[int, int]:
    if len(b) != 65 or b[0] != 4:
        raise ValueError("chave")
    x, y = int.from_bytes(b[1:33], "big"), int.from_bytes(b[33:], "big")
    if x >= P or y >= P or (y * y - x * x * x + 3 * x - B_) % P:
        raise ValueError("ponto fora da curva")
    return x, y


def par() -> tuple[str, str]:
    """Um par de chaves novo: (privada, pública)."""
    k = secrets.randbelow(N - 1) + 1
    return b64(k.to_bytes(32, "big")), b64(_bytes(_vezes(k, G)))


def _segredo(priv: bytes, pub: bytes) -> bytes:
    return _vezes(int.from_bytes(priv, "big"), _ponto(pub))[0].to_bytes(32, "big")


def assina(priv: bytes, m: bytes) -> bytes:
    d, e = int.from_bytes(priv, "big"), int.from_bytes(hashlib.sha256(m).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        r = _vezes(k, G)[0] % N
        s = pow(k, -1, N) * (e + r * d) % N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


# ------------------------------------------------------------------ AES-128-GCM
def _sbox() -> list[int]:
    p = q = 1
    s = [0x63] + [0] * 255
    while True:
        p = (p ^ p << 1 ^ (0x11B if p & 0x80 else 0)) & 0xFF
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q = (q ^ (0x09 if q & 0x80 else 0)) & 0xFF
        r = lambda n: (q << n | q >> 8 - n) & 0xFF  # noqa: B023, E731
        s[p] = q ^ r(1) ^ r(2) ^ r(3) ^ r(4) ^ 0x63
        if p == 1:
            return s


S = _sbox()
_x2 = [(i << 1 ^ (0x1B if i & 0x80 else 0)) & 0xFF for i in range(256)]


class _Aes:
    def __init__(self, k: bytes):
        w = [list(k[i:i + 4]) for i in range(0, 16, 4)]
        c = 1
        for i in range(4, 44):
            t = list(w[i - 1])
            if i % 4 == 0:
                t = [S[x] for x in t[1:] + t[:1]]
                t[0] ^= c
                c = _x2[c]
            w.append([a ^ b for a, b in zip(w[i - 4], t)])
        self.k = [sum(w[i:i + 4], []) for i in range(0, 44, 4)]

    def bloco(self, b: bytes) -> bytes:
        s = [a ^ c for a, c in zip(b, self.k[0])]
        for n in range(1, 11):
            s = [S[s[(i + 4 * (i % 4)) % 16]] for i in range(16)]
            if n < 10:
                o = []
                for c in range(0, 16, 4):
                    a = s[c:c + 4]
                    t = a[0] ^ a[1] ^ a[2] ^ a[3]
                    o += [a[i] ^ t ^ _x2[a[i] ^ a[(i + 1) % 4]] for i in range(4)]
                s = o
            s = [a ^ c for a, c in zip(s, self.k[n])]
        return bytes(s)


def _ctr(a: _Aes, iv: bytes, m: bytes, n: int = 2) -> bytes:
    out = bytearray()
    for i in range(0, len(m), 16):
        out += bytes(x ^ y for x, y in zip(m[i:i + 16], a.bloco(iv + struct.pack(">I", n))))
        n += 1
    return bytes(out)


def _marca(a: _Aes, iv: bytes, c: bytes) -> bytes:
    h, y = int.from_bytes(a.bloco(bytes(16)), "big"), 0
    for b in [c[i:i + 16].ljust(16, b"\0") for i in range(0, len(c), 16)] + [struct.pack(">QQ", 0, len(c) * 8)]:
        y ^= int.from_bytes(b, "big")
        z, v = 0, h
        for i in range(127, -1, -1):
            if y >> i & 1:
                z ^= v
            v = v >> 1 ^ (0xE1 << 120 if v & 1 else 0)
        y = z
    return bytes(p ^ q for p, q in zip(y.to_bytes(16, "big"), a.bloco(iv + b"\0\0\0\1")))


def gcm(k: bytes, iv: bytes, m: bytes) -> bytes:
    a = _Aes(k)
    c = _ctr(a, iv, m)
    return c + _marca(a, iv, c)


def gcm_abre(k: bytes, iv: bytes, c: bytes) -> bytes:
    a, t, c = _Aes(k), c[-16:], c[:-16]
    if not hmac.compare_digest(_marca(a, iv, c), t):
        raise ValueError("mensagem estragada")
    return _ctr(a, iv, c)


# ------------------------------------------------------------------ avisos
def _hkdf(sal: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
    return hmac.new(hmac.new(sal, ikm, hashlib.sha256).digest(), info + b"\1", hashlib.sha256).digest()[:n]


def cifra(sub: dict, m: bytes) -> bytes:
    """RFC 8291: só o telemóvel com aquele endereço consegue abrir."""
    ua, auth = de64(sub["p256dh"]), de64(sub["auth"])
    priv, pub = (de64(x) for x in par())
    ikm = _hkdf(auth, _segredo(priv, ua), b"WebPush: info\0" + ua + pub, 32)
    sal = secrets.token_bytes(16)
    c = gcm(_hkdf(sal, ikm, b"Content-Encoding: aes128gcm\0", 16), _hkdf(sal, ikm, b"Content-Encoding: nonce\0", 12), m + b"\2")
    return sal + struct.pack(">IB", 4096, 65) + pub + c


def _vapid(priv: str, pub: str, endpoint: str, dono: str) -> str:
    u = urlsplit(endpoint)
    j = lambda x: b64(json.dumps(x, separators=(",", ":")).encode())  # noqa: E731
    t = f"{j({'typ': 'JWT', 'alg': 'ES256'})}.{j({'aud': f'{u.scheme}://{u.netloc}', 'exp': int(time.time()) + 12 * 3600, 'sub': dono})}"
    return f"vapid t={t}.{b64(assina(de64(priv), t.encode()))}, k={pub}"


def endereco(sub) -> dict | None:
    """O endereço de um telemóvel, se for mesmo um."""
    try:
        e, k = sub["endpoint"], sub.get("keys") or sub
        u = urlsplit(e)
        if u.scheme != "https" or u.port or u.username or not any(u.hostname == h or u.hostname.endswith("." + h) for h in HOSTS) or len(e) > 1200:
            return None
        _ponto(de64(k["p256dh"]))
        if len(de64(k["auth"])) != 16:
            return None
        return {"endpoint": e, "p256dh": k["p256dh"], "auth": k["auth"]}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def marca(sub: dict) -> str:
    return hashlib.sha256(sub["endpoint"].encode()).hexdigest()[:12]


def envia(sub: dict, priv: str, pub: str, dono: str, aviso: dict, urgente: bool = True) -> str:
    """"ok", "morto" (o telemóvel desligou os avisos) ou "falhou"."""
    try:
        with httpx.Client(timeout=12) as c:
            r = c.post(sub["endpoint"], content=cifra(sub, json.dumps(aviso, ensure_ascii=False).encode()),
                       headers={"Authorization": _vapid(priv, pub, sub["endpoint"], dono), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": "14400", "Urgency": "high" if urgente else "normal"})
    except httpx.HTTPError as e:
        log.info("aviso: %s", type(e).__name__)
        return "falhou"
    if r.status_code in (404, 410):
        return "morto"
    if r.status_code >= 300:
        log.info("aviso recusado: %s %s", r.status_code, r.text[:80])
        return "falhou"
    return "ok"


def abre_pedido(priv: str, m: str) -> dict:
    """A mensagem do telemóvel: chave dele (65), iv (12) e o resto cifrado."""
    b = de64(m)
    x = json.loads(gcm_abre(hashlib.sha256(_segredo(de64(priv), b[:65])).digest()[:16], b[65:77], b[77:]))
    if not isinstance(x, dict):
        raise ValueError("pedido")
    return x
