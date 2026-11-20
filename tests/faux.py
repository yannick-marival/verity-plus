"""Faux services sans réseau : R2 (S3), Jina Reader, sites web, moteurs, DNS."""

from __future__ import annotations

import base64
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

import httpx

COMPTE = "compte0test0r2"
BUCKET = "bucket-test-verity"


def env_r2() -> dict[str, str]:
    # Valeurs factices construites à l'exécution.
    return {
        "CLOUDFLARE_ACCOUNT_ID": COMPTE,
        "CLOUDFLARE_ACCESS_KEY_ID": "id-test-" + "a" * 8,
        "CLOUDFLARE_SECRET_ACCESS_KEY": "secret-test-" + "b" * 8,
        "CLOUDFLARE_BUCKET_NAME": BUCKET,
        "CLOUDFLARE_ENDPOINT_URL": f"https://{COMPTE}.r2.cloudflarestorage.com",
    }


class FauxR2:
    """Bucket S3 en mémoire : PUT, GET, DELETE, ListObjectsV2."""

    def __init__(self):
        self.objets: dict[str, bytes] = {}
        self.types: dict[str, str] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=")
        assert req.headers["user-agent"] == "verity-plus/0.1"
        chemin = unquote(req.url.path).lstrip("/")
        bucket, _, cle = chemin.partition("/")
        if bucket != BUCKET:
            return httpx.Response(404)
        if req.method == "PUT":
            self.objets[cle] = req.content
            self.types[cle] = req.headers.get("content-type", "")
            return httpx.Response(200)
        if req.method == "DELETE":
            self.objets.pop(cle, None)
            return httpx.Response(204)
        if req.method == "GET" and cle:
            return httpx.Response(200, content=self.objets[cle]) if cle in self.objets else httpx.Response(404)
        if req.method == "GET":
            q = parse_qs(urlsplit(str(req.url)).query)
            prefixe = q.get("prefix", [""])[0]
            cles = sorted(k for k in self.objets if k.startswith(prefixe))
            xml = ('<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                   + "".join(f"<Contents><Key>{escape(k)}</Key></Contents>" for k in cles)
                   + "<IsTruncated>false</IsTruncated></ListBucketResult>")
            return httpx.Response(200, content=xml.encode())
        return httpx.Response(405)


def _sans_balises(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", html)
    html = re.sub(r"(?i)<meta[^>]*>", " ", html)
    html = re.sub(r"(?i)</p>|<br\s*/?>", "\n\n", html)
    return re.sub(r"<[^>]+>", "", html).strip()


class FauxJina:
    """Convertit le HTML fourni ; `refuse_fourni` simule un refus du document fourni."""

    def __init__(self, refuse_fourni: set[str] | None = None, pages_url: dict[str, str] | None = None):
        self.refuse_fourni = refuse_fourni or set()
        self.pages_url = pages_url or {}
        self.requetes: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.headers["user-agent"] == "verity-plus/0.1"
        d = json.loads(req.content)
        self.requetes.append(d)
        url = d["url"]
        if ("html" in d or "pdf" in d) and url in self.refuse_fourni:
            return httpx.Response(422, json={"code": 422})
        if "html" in d:
            assert d["html"].startswith('<meta charset="utf-8">')
            contenu = _sans_balises(d["html"])
        elif "pdf" in d:
            contenu = base64.b64decode(d["pdf"]).decode("latin-1").split("(", 1)[-1].split(")", 1)[0]
        else:
            contenu = self.pages_url.get(url, "")
        return httpx.Response(200, json={"code": 200, "data": {"content": contenu, "title": "t", "url": url}})


class FauxWeb:
    """Sites web : url -> (statut, en-têtes, corps) ; une redirection a un en-tête location."""

    def __init__(self, pages: dict[str, tuple[int, dict[str, str], bytes]]):
        self.pages = pages
        self.vus: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.headers["user-agent"] == "verity-plus/0.1"
        u = str(req.url)
        self.vus.append(u)
        if u not in self.pages:
            return httpx.Response(404, content=b"absent")
        statut, entetes, corps = self.pages[u]
        return httpx.Response(statut, headers=entetes, content=corps)


def resolveur(table: dict[str, list[str]] | None = None, defaut: str = "93.184.215.14"):
    """Faux DNS : tout nom est public sauf ceux de la table."""
    table = table or {}

    def r(hote: str, port: int) -> list[str]:
        if re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", hote) and (hote.count(".") == 3 or ":" in hote):
            return [hote]
        return table.get(hote, [defaut])

    return r


class FauxMoteurs:
    """Remplace verity.collecte.moteurs.Moteurs."""

    def __init__(self, resultats: dict[str, list], echecs: dict[str, str] | None = None):
        self.resultats = resultats
        self.echecs = echecs or {}

    def chercher(self, moteur, requete, n):
        from verity.collecte.moteurs import EchecRecherche, Resultat
        if moteur in self.echecs:
            raise EchecRecherche(moteur, self.echecs[moteur])
        return [Resultat(moteur, u, i, None, d) for i, (u, d) in enumerate(self.resultats.get(moteur, [])[:n], 1)]
