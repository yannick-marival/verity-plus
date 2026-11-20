"""Stockage R2 (API S3, signature V4).

Clés rangées par enquête, pour que la purge efface tout d'un préfixe :
  brut/<investigation_id>/<sha256>    octets capturés
  texte/<investigation_id>/<sha256>   texte extrait (empreinte du texte)
Aucune valeur de secret n'apparaît dans une erreur (règle 21).
"""

from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx

from verity import USER_AGENT
from verity.doctor import hote_r2, signer_sigv4, verifier_secrets_r2

SECRETS_R2 = ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_ACCESS_KEY_ID", "CLOUDFLARE_SECRET_ACCESS_KEY",
              "CLOUDFLARE_BUCKET_NAME", "CLOUDFLARE_ENDPOINT_URL")
PREFIXES = ("brut", "texte")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


class ErreurR2(RuntimeError):
    pass


def cle(prefixe: str, investigation_id: UUID | str, sha256: str) -> str:
    if prefixe not in PREFIXES:
        raise ValueError("préfixe R2 inconnu")
    inv = str(UUID(str(investigation_id)))
    if not _SHA.match(sha256):
        raise ValueError("empreinte SHA-256 invalide")
    return f"{prefixe}/{inv}/{sha256}"


def prefixes_enquete(investigation_id: UUID | str) -> list[str]:
    inv = str(UUID(str(investigation_id)))
    return [f"{p}/{inv}/" for p in PREFIXES]


def _q(v: str) -> str:
    return quote(v, safe="-_.~")


class R2:
    def __init__(self, secrets: Mapping[str, str], transport: httpx.BaseTransport | None = None):
        self.s = {k: (secrets.get(k) or "").strip() for k in SECRETS_R2}
        manquants = [k for k, v in self.s.items() if not v]
        if manquants:
            raise ErreurR2(f"secrets R2 absents : {', '.join(manquants)}")
        verifier_secrets_r2(self.s)
        self.base = hote_r2(self.s["CLOUDFLARE_ENDPOINT_URL"], self.s["CLOUDFLARE_ACCOUNT_ID"])
        self.bucket = self.s["CLOUDFLARE_BUCKET_NAME"]
        self.http = httpx.Client(transport=transport or httpx.HTTPTransport(retries=2), trust_env=False,
                                 timeout=60.0, follow_redirects=False, headers={"User-Agent": USER_AGENT})

    @classmethod
    def depuis_env(cls, env: Mapping[str, str] = os.environ) -> "R2":
        return cls(env)

    def _requete(self, methode: str, cle_objet: str | None, *, query: dict[str, str] | None = None,
                 corps: bytes = b"", entetes: dict[str, str] | None = None) -> httpx.Response:
        chemin = f"/{_q(self.bucket)}" + (f"/{quote(cle_objet, safe='/-_.~')}" if cle_objet else "")
        qs = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted((query or {}).items()))
        url = f"{self.base}{chemin}" + (f"?{qs}" if qs else "")
        instant = datetime.now(timezone.utc)
        empreinte = hashlib.sha256(corps).hexdigest()
        h = {"host": urlsplit(self.base).hostname, "x-amz-date": instant.strftime("%Y%m%dT%H%M%SZ"),
             "x-amz-content-sha256": empreinte, **(entetes or {})}
        h["authorization"] = signer_sigv4(methode, url, h, self.s["CLOUDFLARE_ACCESS_KEY_ID"],
                                          self.s["CLOUDFLARE_SECRET_ACCESS_KEY"], "auto", "s3", instant, empreinte)
        try:
            r = self.http.request(methode, httpx.URL(url), content=corps or None, headers=h)
        except httpx.HTTPError as e:
            raise ErreurR2(f"R2 {methode} : {type(e).__name__}") from None
        return r

    def _ok(self, r: httpx.Response, methode: str, admis: tuple[int, ...] = (200,)) -> httpx.Response:
        if r.status_code not in admis:
            raise ErreurR2(f"R2 {methode} : HTTP {r.status_code}")
        return r

    def deposer(self, cle_objet: str, corps: bytes, content_type: str) -> None:
        self._ok(self._requete("PUT", cle_objet, corps=corps, entetes={"content-type": content_type}), "PUT")

    def lire(self, cle_objet: str) -> bytes:
        return self._ok(self._requete("GET", cle_objet), "GET").content

    def supprimer(self, cle_objet: str) -> None:
        self._ok(self._requete("DELETE", cle_objet), "DELETE", (200, 204))

    def lister(self, prefixe: str) -> list[str]:
        cles: list[str] = []
        jeton: str | None = None
        while True:
            q = {"list-type": "2", "prefix": prefixe, "max-keys": "1000"}
            if jeton:
                q["continuation-token"] = jeton
            r = self._ok(self._requete("GET", None, query=q), "LIST")
            racine = ET.fromstring(r.content)
            cles += [e.text or "" for e in racine.iter(f"{_NS}Key")]
            tronque = (racine.findtext(f"{_NS}IsTruncated") or "false") == "true"
            jeton = racine.findtext(f"{_NS}NextContinuationToken")
            if not tronque or not jeton:
                return cles
