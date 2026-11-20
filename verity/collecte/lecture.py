"""Texte d'une capture.

Le texte provient des octets capturés :
- HTML : décodé selon son jeu de caractères, puis envoyé à Jina Reader (champ
  « html ») précédé de <meta charset="utf-8"> ; sans cette balise, Jina lit
  l'UTF-8 comme du Latin-1 (vérifié le 19.11.2026) ;
- PDF : envoyé à Jina en base64 (champ « pdf ») ;
- texte brut : décodé directement, sans service tiers.
Si Jina refuse le document fourni, il lit l'URL lui-même : le texte n'est plus
celui de notre capture. Il est alors marqué `depuis_capture=False`, avec son
empreinte et sa date ; le rapport signale l'écart.
"""

from __future__ import annotations

import base64
import codecs
import gzip
import hashlib
import re
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from verity import USER_AGENT
from verity.collecte.capture import Capture

JINA_BASE = "https://r.jina.ai"
OUTIL_JINA = "jina-reader"
SELECTEURS_RETIRES = ("[id*=cookie],[class*=cookie],[id*=consent],[class*=consent],"
                      "[id*=gdpr],[class*=gdpr],nav,footer")
TEXTE_MIN = 40  # caractères ; en deçà, la page n'a pas de texte lisible


class EchecLecture(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Texte:
    contenu: str
    outil: str                 # « jina-reader:html-capture », « jina-reader:url »…
    depuis_capture: bool
    lu_a: datetime
    titre: str | None = None
    date_publication: str | None = None   # telle que Jina la renvoie

    @property
    def octets(self) -> bytes:
        return self.contenu.encode("utf-8")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.octets).hexdigest()


def nature(c: Capture) -> str:
    debut = corps_decode(c)[:1024].lstrip().lower()
    if debut.startswith(b"%pdf") or c.content_type == "application/pdf":
        return "pdf"
    if c.content_type in ("text/html", "application/xhtml+xml") or debut.startswith((b"<!doctype html", b"<html")):
        return "html"
    if c.content_type in ("text/plain", "text/markdown", "text/csv"):
        return "texte"
    return "autre"


def corps_decode(c: Capture) -> bytes:
    """Octets du document : la capture est stockée telle quelle, on ne décode que pour lire."""
    enc = c.http_headers.get("content-encoding", "identity").lower().strip()
    try:
        if enc in ("", "identity"):
            return c.corps
        if enc in ("gzip", "x-gzip"):
            return gzip.decompress(c.corps)
        if enc == "deflate":
            try:
                return zlib.decompress(c.corps)
            except zlib.error:
                return zlib.decompress(c.corps, -zlib.MAX_WBITS)
    except (OSError, zlib.error, EOFError):
        raise EchecLecture("encodage_invalide") from None
    raise EchecLecture("encodage_non_gere")


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-:.]+)""", re.I)


def jeu_caracteres(c: Capture, octets: bytes) -> str:
    candidats: list[str] = []
    m = re.search(r"charset\s*=\s*\"?([A-Za-z0-9_\-:.]+)", c.http_headers.get("content-type", ""), re.I)
    if m:
        candidats.append(m.group(1))
    m2 = _META_CHARSET.search(octets[:4096])
    if m2:
        candidats.append(m2.group(1).decode("ascii", "ignore"))
    candidats += ["utf-8", "cp1252"]
    for nom in candidats:
        try:
            codecs.lookup(nom)
        except LookupError:
            continue
        try:
            octets.decode(nom)
            return nom
        except UnicodeDecodeError:
            continue
    return "cp1252"


def html_utf8(c: Capture) -> str:
    octets = corps_decode(c)
    texte = octets.decode(jeu_caracteres(c, octets), errors="replace")
    return '<meta charset="utf-8">' + texte


class LecteurJina:
    def __init__(self, cle: str, base_url: str = JINA_BASE, transport: httpx.BaseTransport | None = None):
        if not cle:
            raise ValueError("JINA_API_KEY absent")
        self.base_url = base_url.rstrip("/")
        self.http = httpx.Client(
            transport=transport or httpx.HTTPTransport(retries=1), trust_env=False, timeout=90.0,
            follow_redirects=False,
            headers={"Authorization": f"Bearer {cle}", "Accept": "application/json",
                     "Content-Type": "application/json", "User-Agent": USER_AGENT,
                     "X-Retain-Images": "none",
                     # Liens retirés du texte (ils restent dans les octets bruts) ;
                     # bandeaux de cookies, navigation et pied de page ignorés.
                     "X-Md-Link-Style": "discarded",
                     "X-Remove-Selector": SELECTEURS_RETIRES},
        )

    def _appeler(self, corps: dict) -> tuple[dict | None, str]:
        """(données, code) : données None si Jina échoue ou ne rend aucun texte."""
        try:
            r = self.http.post(f"{self.base_url}/", json=corps)
        except httpx.HTTPError:
            return None, "jina_echec"
        if not r.is_success:
            return None, "jina_echec"
        try:
            d = r.json().get("data") or {}
        except ValueError:
            return None, "jina_echec"
        if len((d.get("content") or "").strip()) < TEXTE_MIN:
            return None, "texte_vide"
        return d, "ok"

    def lire(self, c: Capture) -> Texte:
        n = nature(c)
        if n == "texte":
            octets = corps_decode(c)
            contenu = octets.decode(jeu_caracteres(c, octets), errors="replace")
            return _texte(contenu, "decodage-direct", True, None)
        if n == "autre":
            raise EchecLecture("type_non_lisible")
        if n == "html":
            d, code = self._appeler({"url": c.final_url, "html": html_utf8(c)})
            outil = f"{OUTIL_JINA}:html-capture"
        else:
            d, code = self._appeler({"url": c.final_url, "pdf": base64.b64encode(corps_decode(c)).decode("ascii")})
            outil = f"{OUTIL_JINA}:pdf-capture"
        if d is not None:
            return _texte(d["content"], outil, True, d)
        # Repli : Jina relit l'URL (et exécute le JavaScript d'une page vide sans lui).
        # Le texte ne vient plus de nos octets : il est marqué comme tel.
        d, code_url = self._appeler({"url": c.final_url})
        if d is None:
            raise EchecLecture("texte_vide" if "texte_vide" in (code, code_url) else "jina_echec")
        return _texte(d["content"], f"{OUTIL_JINA}:url", False, d)


def _texte(contenu: str, outil: str, depuis_capture: bool, d: dict | None) -> Texte:
    # Postgres refuse le caractère NUL ; il n'a jamais de sens dans un texte lu.
    # Retiré avant découpage : texte[char_start:char_end] reste exact.
    contenu = contenu.replace("\x00", "").replace("\r\n", "\n").strip()
    if len(contenu) < TEXTE_MIN:
        raise EchecLecture("texte_vide")
    d = d or {}
    return Texte(contenu=contenu, outil=outil, depuis_capture=depuis_capture,
                 lu_a=datetime.now(timezone.utc), titre=(d.get("title") or "").replace("\x00", "") or None,
                 date_publication=d.get("publishedTime") or None)
