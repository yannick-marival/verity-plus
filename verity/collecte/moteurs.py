"""Moteurs de recherche : Tavily, Exa, OpenAlex.

Les URL renvoyées sont des données non fiables : elles passent ensuite par le
filtrage et la capture. Les adresses des API viennent de config/modeles.yaml
(règle 6). Une erreur ne cite jamais de valeur de secret (règle 21).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

from verity import USER_AGENT
from verity.config import ConfigModeles

FAMILLE = {"tavily": "presse", "exa": "presse", "openalex": "academique"}
TYPE_SOURCE = {"tavily": "autre", "exa": "autre", "openalex": "academique"}


class EchecRecherche(Exception):
    def __init__(self, moteur: str, code: str):
        super().__init__(f"{moteur} : {code}")
        self.moteur = moteur
        self.code = code


@dataclass
class Resultat:
    moteur: str
    url: str
    rang: int
    titre: str | None = None
    date: str | None = None


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(transport=transport or httpx.HTTPTransport(retries=1), trust_env=False,
                        timeout=30.0, follow_redirects=False, headers={"User-Agent": USER_AGENT})


def _json(moteur: str, r: httpx.Response) -> dict:
    if not r.is_success:
        raise EchecRecherche(moteur, f"http_{r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise EchecRecherche(moteur, "json_invalide") from None


class Moteurs:
    def __init__(self, cfg: ConfigModeles, env: Mapping[str, str] = os.environ,
                 transport: httpx.BaseTransport | None = None):
        self.cfg = cfg
        self.cles = {m: (env.get(cfg.fournisseurs[m].secrets[0]) or "").strip() for m in FAMILLE}
        self.http = _client(transport)

    def _base(self, m: str) -> str:
        return self.cfg.fournisseurs[m].base_url or ""

    def chercher(self, moteur: str, requete: str, n: int) -> list[Resultat]:
        if not self.cles.get(moteur):
            raise EchecRecherche(moteur, "cle_absente")
        try:
            return getattr(self, f"_{moteur}")(requete, n)
        except httpx.HTTPError as e:
            raise EchecRecherche(moteur, f"reseau_{type(e).__name__}") from None

    def _tavily(self, q: str, n: int) -> list[Resultat]:
        r = self.http.post(f"{self._base('tavily')}/search",
                           headers={"Authorization": f"Bearer {self.cles['tavily']}"},
                           json={"query": q, "max_results": n, "search_depth": "basic",
                                 "include_answer": False, "include_raw_content": False})
        d = _json("tavily", r)
        return [Resultat("tavily", x["url"], i, x.get("title"), x.get("published_date"))
                for i, x in enumerate(d.get("results", [])[:n], 1) if x.get("url")]

    def _exa(self, q: str, n: int) -> list[Resultat]:
        r = self.http.post(f"{self._base('exa')}/search", headers={"x-api-key": self.cles["exa"]},
                           json={"query": q, "numResults": n, "type": "auto"})
        d = _json("exa", r)
        return [Resultat("exa", x["url"], i, x.get("title"), x.get("publishedDate"))
                for i, x in enumerate(d.get("results", [])[:n], 1) if x.get("url")]

    def _openalex(self, q: str, n: int) -> list[Resultat]:
        r = self.http.get(f"{self._base('openalex')}/works", params={
            "search": q, "per_page": n, "api_key": self.cles["openalex"],
            "select": "id,doi,title,publication_date,primary_location,best_oa_location",
        })
        d = _json("openalex", r)
        res = []
        for i, w in enumerate(d.get("results", [])[:n], 1):
            oa = w.get("best_oa_location") or {}
            prim = w.get("primary_location") or {}
            url = oa.get("pdf_url") or oa.get("landing_page_url") or prim.get("landing_page_url") or w.get("doi")
            if url:
                res.append(Resultat("openalex", url, i, w.get("title"), w.get("publication_date")))
        return res
