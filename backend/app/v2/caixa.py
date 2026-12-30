"""Cifra os segredos para o GitHub (a "sealed box" do libsodium), só com a biblioteca padrão.

O GitHub só aceita segredos já cifrados com a chave pública do repositório: X25519 + XSalsa20-Poly1305, com o nonce tirado das duas chaves.
Serve apenas para enviar; ninguém, nem a app, os consegue voltar a ler. Confirmado contra o PyNaCl nos testes.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import struct

_P = 2**255 - 19


def _x25519(k: bytes, u: bytes) -> bytes:
    e = bytearray(k)
    e[0] &= 248
    e[31] = e[31] & 127 | 64
    n, x1 = int.from_bytes(e, "little"), int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, troca = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        b = n >> t & 1
        if troca ^ b:
            x2, x3, z2, z3 = x3, x2, z3, z2
        troca = b
        a, c = x2 + z2, x2 - z2
        aa, cc = a * a % _P, c * c % _P
        e_, d, f = aa - cc, (x3 - z3) * a % _P, (x3 + z3) * c % _P
        x3, z3 = (d + f) ** 2 % _P, x1 * (d - f) ** 2 % _P
        x2, z2 = aa * cc % _P, e_ * (aa + 121665 * e_) % _P
    if troca:
        x2, z2 = x3, z3
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def _rondas(s: list[int]) -> list[int]:
    x = list(s)
    r = lambda v, n: (v << n | v >> 32 - n) & 0xFFFFFFFF  # noqa: E731
    for _ in range(10):
        for a, b, c, d in ((0, 4, 8, 12), (5, 9, 13, 1), (10, 14, 2, 6), (15, 3, 7, 11), (0, 1, 2, 3), (5, 6, 7, 4), (10, 11, 8, 9), (15, 12, 13, 14)):
            x[b] ^= r((x[a] + x[d]) & 0xFFFFFFFF, 7)
            x[c] ^= r((x[b] + x[a]) & 0xFFFFFFFF, 9)
            x[d] ^= r((x[c] + x[b]) & 0xFFFFFFFF, 13)
            x[a] ^= r((x[d] + x[c]) & 0xFFFFFFFF, 18)
    return x


_S = struct.unpack("<4I", b"expand 32-byte k")


def _estado(k: bytes, n: bytes) -> list[int]:
    a, b = struct.unpack("<8I", k), struct.unpack("<4I", n)
    return [_S[0], *a[:4], _S[1], *b, _S[2], *a[4:], _S[3]]


def _hsalsa(k: bytes, n: bytes) -> bytes:
    x = _rondas(_estado(k, n))
    return struct.pack("<8I", *(x[i] for i in (0, 5, 10, 15, 6, 7, 8, 9)))


def _fluxo(k: bytes, n: bytes, tam: int) -> bytes:
    k, out, i = _hsalsa(k, n[:16]), b"", 0
    while len(out) < tam:
        s = _estado(k, n[16:] + struct.pack("<Q", i))
        out += struct.pack("<16I", *((a + b) & 0xFFFFFFFF for a, b in zip(s, _rondas(s))))
        i += 1
    return out[:tam]


def _poly1305(m: bytes, k: bytes) -> bytes:
    r, s, a = int.from_bytes(k[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF, int.from_bytes(k[16:], "little"), 0
    for i in range(0, len(m), 16):
        a = (a + int.from_bytes(m[i:i + 16] + b"\x01", "little")) * r % (2**130 - 5)
    return ((a + s) % 2**128).to_bytes(16, "little")


def fechar(chave_publica: str, texto: str) -> str:
    """Texto cifrado em base64, pronto para o GitHub."""
    pk, m = base64.b64decode(chave_publica), texto.encode()
    sk = secrets.token_bytes(32)
    epk = _x25519(sk, (9).to_bytes(32, "little"))
    n = hashlib.blake2b(epk + pk, digest_size=24).digest()
    k = _hsalsa(_x25519(sk, pk), bytes(16))
    f = _fluxo(k, n, 32 + len(m))
    c = bytes(a ^ b for a, b in zip(m, f[32:]))
    return base64.b64encode(epk + _poly1305(c, f[:32]) + c).decode()
