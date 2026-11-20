"""SHA-256 (copies exactes) et SimHash 64 bits (reformulations, distance ≤ 3)."""

from __future__ import annotations

import hashlib
import re
import unicodedata

DISTANCE_MAX = 3
_MOT = re.compile(r"\w+", re.UNICODE)


def sha256(octets: bytes) -> str:
    return hashlib.sha256(octets).hexdigest()


def _mots(texte: str) -> list[str]:
    t = unicodedata.normalize("NFKD", texte.lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return _MOT.findall(t)


def simhash(texte: str, k: int = 3) -> int:
    """SimHash 64 bits non signé sur les k-grammes de mots normalisés."""
    mots = _mots(texte)
    grammes = [" ".join(mots[i:i + k]) for i in range(max(1, len(mots) - k + 1))] if mots else [""]
    v = [0] * 64
    for g in grammes:
        h = int.from_bytes(hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest(), "big")
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    return sum(1 << i for i in range(64) if v[i] > 0)


def signe(h: int) -> int:
    """64 bits non signés -> bigint Postgres (signé)."""
    return h - (1 << 64) if h >= (1 << 63) else h


def non_signe(h: int) -> int:
    return h + (1 << 64) if h < 0 else h


def distance(a: int, b: int) -> int:
    return (non_signe(a) ^ non_signe(b)).bit_count()
