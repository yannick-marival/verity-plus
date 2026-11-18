"""python -m verity doctor : teste les clés, les quotas et les routes ZDR.

Garanties :
- aucune sonde n'appelle un point d'accès facturé (génération, embeddings…) :
  seules des lectures gratuites, plus trois sondes qui consomment une part
  infime d'une offre gratuite (Exa, Jina, OpenAlex ; désactivables par
  --sans-quota-gratuit) ;
- aucune valeur de secret n'est affichée ni écrite : les messages sont masqués ;
- aucune redirection n'est suivie, aucune clé ne part ailleurs qu'à la
  base_url https déclarée dans config/modeles.yaml.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from verity.config import ConfigModeles, Fournisseur, decouper

DELAI_S = 15.0
URL_TEST_JINA = "https://example.com"

# Requêtes autorisées pour une sonde : (méthode, fin du chemin). Tout le reste
# est refusé avant envoi, ce qui empêche un appel de génération par erreur.
CHEMINS_AUTORISES: tuple[tuple[str, str], ...] = (
    ("GET", "/models"),
    ("GET", "/key"),
    ("GET", "/endpoints/zdr"),
    ("GET", "/usage"),
    ("GET", "/works"),
    ("GET", "/r2/buckets"),
    ("GET", "/" + URL_TEST_JINA),
    ("POST", "/search"),
)


class SondeErreur(Exception):
    def __init__(self, etat: str, detail: str):
        super().__init__(detail)
        self.etat = etat
        self.detail = detail


@dataclass
class Resultat:
    fournisseur: str
    phase: int
    exige: bool
    etat: str  # ok | absent | non_configure | cle_refusee | limite | erreur | ignore
    detail: str = ""
    quota: str = ""
    cout_sonde: str = "nul"
    modeles: dict[str, bool | None] = field(default_factory=dict)

    @property
    def repond(self) -> bool:
        return self.etat == "ok"


@dataclass
class Route:
    role: str
    modele: str
    existe: bool | None
    hebergeurs_zdr: int
    etat: str  # autorisee | refusee | inconnue
    detail: str = ""


@dataclass
class Rapport:
    resultats: list[Resultat]
    routes: list[Route]

    @property
    def exiges(self) -> list[Resultat]:
        return [r for r in self.resultats if r.exige]

    @property
    def phase0_ok(self) -> bool:
        return bool(self.exiges) and all(r.repond for r in self.exiges)

    def en_dict(self) -> dict[str, Any]:
        return {
            "fournisseurs": [asdict(r) | {"repond": r.repond} for r in self.resultats],
            "routes_zdr": [asdict(r) for r in self.routes],
            "exiges_repondent": sum(r.repond for r in self.exiges),
            "exiges_total": len(self.exiges),
            "phase0_ok": self.phase0_ok,
        }


# --------------------------------------------------------------------------
# Transport gardé : refuse toute requête hors de la liste blanche.


class TransportGarde(httpx.BaseTransport):
    def __init__(self, interne: httpx.BaseTransport):
        self.interne = interne

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https":
            raise SondeErreur("erreur", "requête non https refusée")
        chemin = request.url.path
        if not any(request.method == m and chemin.endswith(c) for m, c in CHEMINS_AUTORISES):
            raise SondeErreur("erreur", f"requête hors liste blanche refusée : {request.method} {chemin}")
        return self.interne.handle_request(request)


def client_http(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        transport=TransportGarde(transport or httpx.HTTPTransport(retries=0)),
        timeout=DELAI_S,
        follow_redirects=False,
        headers={"User-Agent": "verity-doctor/0.1"},
    )


# --------------------------------------------------------------------------
# Outils


def masquer(texte: str, secrets: Mapping[str, str]) -> str:
    for v in secrets.values():
        if v and len(v) >= 4:
            texte = texte.replace(v, "***")
    return texte


def _verifier_statut(r: httpx.Response) -> None:
    if r.is_success:
        return
    if r.status_code in (401, 403):
        raise SondeErreur("cle_refusee", f"HTTP {r.status_code}")
    if r.status_code == 429:
        raise SondeErreur("limite", "HTTP 429 : limite ou quota atteint")
    if r.is_redirect:
        raise SondeErreur("erreur", f"HTTP {r.status_code} : redirection non suivie")
    raise SondeErreur("erreur", f"HTTP {r.status_code}")


def _json(r: httpx.Response) -> Any:
    _verifier_statut(r)
    try:
        return r.json()
    except ValueError as e:
        raise SondeErreur("erreur", "réponse non JSON") from e


def quota_entetes(r: httpx.Response) -> str:
    """Résume les en-têtes de limite de débit, quand le fournisseur en envoie."""
    morceaux = []
    for k, v in sorted(r.headers.items()):
        k = k.lower()
        if "ratelimit" in k and ("remaining" in k or "limit" in k):
            court = k.replace("x-ratelimit-", "").replace("anthropic-ratelimit-", "")
            morceaux.append(f"{court}={v}")
    return ", ".join(morceaux[:6])


# --------------------------------------------------------------------------
# Sondes : (client, fournisseur, secrets) -> (identifiants de modèles | None, quota)

Sonde = Callable[[httpx.Client, Fournisseur, Mapping[str, str]], tuple[set[str] | None, str]]


def _cle(f: Fournisseur, s: Mapping[str, str]) -> str:
    return s[f.secrets[0]]


def sonde_openai_modeles(c, f, s):
    r = c.get(f"{f.base_url}/models", headers={"Authorization": f"Bearer {_cle(f, s)}"})
    d = _json(r)
    ids: set[str] = set()
    for m in d.get("data", []):
        ids.add(m.get("id", ""))
        ids.update(m.get("aliases") or [])  # Mistral publie ses alias « -latest »
    return ids, quota_entetes(r) or "non exposé par l'API : à relever dans la console"


def sonde_anthropic_modeles(c, f, s):
    ids: set[str] = set()
    params: dict[str, Any] = {"limit": 1000}
    quota = ""
    for _ in range(10):
        r = c.get(
            f"{f.base_url}/models",
            params=params,
            headers={"x-api-key": _cle(f, s), "anthropic-version": "2023-06-01"},
        )
        d = _json(r)
        ids.update(m["id"] for m in d.get("data", []))
        quota = quota or quota_entetes(r)
        if not d.get("has_more"):
            break
        params["after_id"] = d.get("last_id")
    return ids, quota or "crédit prépayé : à relever dans la console Anthropic"


def sonde_gemini_modeles(c, f, s):
    ids: set[str] = set()
    params: dict[str, Any] = {"pageSize": 1000}
    for _ in range(10):
        r = c.get(f"{f.base_url}/models", params=params, headers={"x-goog-api-key": _cle(f, s)})
        d = _json(r)
        ids.update(m["name"].removeprefix("models/") for m in d.get("models", []))
        if not d.get("nextPageToken"):
            break
        params["pageToken"] = d["nextPageToken"]
    return ids, "non exposé par l'API : à relever dans AI Studio"


def sonde_openrouter(c, f, s):
    r = c.get(f"{f.base_url}/key", headers={"Authorization": f"Bearer {_cle(f, s)}"})
    d = _json(r).get("data", {})
    quota = (
        f"usage={d.get('usage')} $, limite={d.get('limit')}, "
        f"restant={d.get('limit_remaining')}, offre_gratuite={d.get('is_free_tier')}"
    )
    return modeles_openrouter(c, f.base_url), quota


def sonde_tavily(c, f, s):
    r = c.get(f"{f.base_url}/usage", headers={"Authorization": f"Bearer {_cle(f, s)}"})
    d = _json(r)
    cle, compte = d.get("key", {}), d.get("account", {})
    quota = f"clé : {cle.get('usage')}/{cle.get('limit')}"
    if compte:
        quota += f" ; compte {compte.get('current_plan')} : {compte.get('plan_usage')}/{compte.get('plan_limit')}"
    return None, quota


def sonde_exa(c, f, s):
    r = c.post(
        f"{f.base_url}/search",
        headers={"x-api-key": _cle(f, s)},
        json={"query": "verity doctor", "numResults": 1},
    )
    d = _json(r)
    cout = (d.get("costDollars") or {}).get("total")
    return None, f"coût de la sonde : {cout} $ (crédit offert)" if cout is not None else quota_entetes(r)


def sonde_jina(c, f, s):
    r = c.get(
        f"{f.base_url}/{URL_TEST_JINA}",
        headers={"Authorization": f"Bearer {_cle(f, s)}", "Accept": "application/json"},
    )
    d = _json(r)
    jetons = ((d.get("data") or {}).get("usage") or {}).get("tokens")
    return None, f"sonde : {jetons} tokens" if jetons is not None else quota_entetes(r)


def sonde_openalex(c, f, s):
    r = c.get(f"{f.base_url}/works", params={"per_page": 1, "select": "id", "api_key": _cle(f, s)})
    _json(r)
    return None, quota_entetes(r) or "1 $ d'usage offert par jour"


def sonde_postgres(c, f, s):
    try:
        import psycopg
    except ImportError as e:  # pragma: no cover
        raise SondeErreur("erreur", "psycopg non installé") from e
    try:
        with psycopg.connect(_cle(f, s), connect_timeout=int(DELAI_S)) as cx:
            version = cx.execute("show server_version").fetchone()[0]
    except psycopg.OperationalError as e:
        msg = str(e).lower()
        etat = "cle_refusee" if "password" in msg or "authentication" in msg else "erreur"
        raise SondeErreur(etat, f"connexion refusée : {str(e).splitlines()[0]}") from e
    return None, f"Postgres {version} ; quota : 1 Go par projet (console Neon)"


def sonde_cloudflare_r2(c, f, s):
    jeton, compte = s[f.secrets[0]], s[f.secrets[1]]
    r = c.get(f"{f.base_url}/accounts/{compte}/r2/buckets", headers={"Authorization": f"Bearer {jeton}"})
    d = _json(r)
    if not d.get("success"):
        raise SondeErreur("erreur", "R2 : " + "; ".join(str(e.get("message")) for e in d.get("errors", [])))
    n = len((d.get("result") or {}).get("buckets", []))
    return None, f"{n} bucket(s) R2 ; quota : 10 Go gratuits (console Cloudflare)"


SONDES: dict[str, Sonde] = {
    "openai_modeles": sonde_openai_modeles,
    "anthropic_modeles": sonde_anthropic_modeles,
    "gemini_modeles": sonde_gemini_modeles,
    "openrouter": sonde_openrouter,
    "tavily_usage": sonde_tavily,
    "exa_recherche": sonde_exa,
    "jina_lecture": sonde_jina,
    "openalex": sonde_openalex,
    "postgres": sonde_postgres,
    "cloudflare_r2": sonde_cloudflare_r2,
}


# --------------------------------------------------------------------------
# OpenRouter public : liste des modèles et des hébergeurs ZDR (sans clé)


def modeles_openrouter(c: httpx.Client, base_url: str) -> set[str]:
    return {m["id"] for m in _json(c.get(f"{base_url}/models")).get("data", [])}


def hebergeurs_zdr(c: httpx.Client, base_url: str) -> dict[str, set[str]]:
    z: dict[str, set[str]] = {}
    for e in _json(c.get(f"{base_url}/endpoints/zdr")).get("data", []):
        z.setdefault(e.get("model_id", ""), set()).add(e.get("provider_name", ""))
    return z


def verifier_routes(c: httpx.Client, cfg: ConfigModeles) -> list[Route]:
    mc = cfg.mode_confidentiel
    base = cfg.fournisseurs[mc.via].base_url
    routes: list[Route] = []
    try:
        existants = modeles_openrouter(c, base)
        zdr = hebergeurs_zdr(c, base)
    except (SondeErreur, httpx.HTTPError) as e:
        detail = e.detail if isinstance(e, SondeErreur) else type(e).__name__
        return [
            Route(role, m, None, 0, "inconnue", f"liste ZDR inaccessible : {detail}")
            for role, m in mc.routes.toutes().items()
        ]
    for role, m in mc.routes.toutes().items():
        existe = m in existants
        n = len(zdr.get(m, ()))
        if not existe:
            routes.append(Route(role, m, False, 0, "refusee", "identifiant inconnu d'OpenRouter"))
        elif n == 0:
            routes.append(Route(role, m, True, 0, "refusee", "aucun hébergeur ZDR"))
        else:
            noms = sorted(zdr[m])
            routes.append(Route(role, m, True, n, "autorisee", ", ".join(noms[:5]) + (" …" if n > 5 else "")))
    routes.append(
        Route(
            "ablitere",
            mc.ablitere,
            None,
            0,
            "refusee",
            "hors OpenRouter : ZDR non vérifiable par API, contrat à consigner "
            "dans config/conformite.yaml (phase 8)",
        )
    )
    return routes


# --------------------------------------------------------------------------


def tester_fournisseur(
    c: httpx.Client,
    nom: str,
    f: Fournisseur,
    cfg: ConfigModeles,
    env: Mapping[str, str],
    quota_gratuit: bool = True,
) -> Resultat:
    res = Resultat(nom, f.phase, f.phase == 0, "ok", cout_sonde=f.cout_sonde)
    attendus = {m for ref in cfg.modeles().values() for fo, m in [decouper(ref)] if fo == nom}
    res.modeles = {m: None for m in sorted(attendus)}

    manquants = [s for s in f.secrets if not env.get(s)]
    if manquants:
        res.etat, res.detail = "absent", "secret(s) absent(s) : " + ", ".join(manquants)
        if f.base_url is None and f.sonde != "postgres":
            res.detail += " ; base_url à renseigner dans config/modeles.yaml"
        return res
    if f.base_url is None and f.sonde != "postgres":
        res.etat, res.detail = "non_configure", "base_url à renseigner dans config/modeles.yaml"
        return res
    if f.cout_sonde == "quota_gratuit" and not quota_gratuit:
        res.etat, res.detail = "ignore", "sonde sur quota gratuit désactivée"
        return res

    secrets = {s: env[s] for s in f.secrets}
    try:
        ids, quota = SONDES[f.sonde](c, f, secrets)
        res.quota = masquer(quota, secrets)
        if ids is not None:
            res.modeles = {m: (m in ids) for m in sorted(attendus)}
            absents = [m for m, ok in res.modeles.items() if not ok]
            res.detail = (
                f"{len(ids)} modèles listés"
                + (f" ; identifiant(s) introuvable(s) : {', '.join(absents)}" if absents else "")
            )
    except SondeErreur as e:
        res.etat, res.detail = e.etat, masquer(e.detail, secrets)
    except httpx.HTTPError as e:
        res.etat, res.detail = "erreur", masquer(f"{type(e).__name__} : {e}", secrets)
    return res


def diagnostiquer(
    cfg: ConfigModeles,
    env: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    quota_gratuit: bool = True,
) -> Rapport:
    env = os.environ if env is None else env
    with client_http(transport) as c:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futurs = [
                pool.submit(tester_fournisseur, c, nom, f, cfg, env, quota_gratuit)
                for nom, f in cfg.fournisseurs.items()
            ]
            resultats = [fu.result() for fu in futurs]
        routes = verifier_routes(c, cfg)
    resultats.sort(key=lambda r: (not r.exige, r.phase, r.fournisseur))
    return Rapport(resultats, routes)


# --------------------------------------------------------------------------
# Affichage

_SYMBOLE = {
    "ok": "OK",
    "absent": "ABSENT",
    "non_configure": "À CONFIGURER",
    "cle_refusee": "CLÉ REFUSÉE",
    "limite": "LIMITE",
    "erreur": "ERREUR",
    "ignore": "IGNORÉ",
}


def afficher(rapport: Rapport) -> str:
    lignes = ["VERITY+ doctor", "", "Fournisseurs"]
    for r in rapport.resultats:
        statut = "exigé phase 0" if r.exige else f"plus tard (phase {r.phase})"
        modeles = ""
        if r.modeles and all(v is None for v in r.modeles.values()):
            modeles = f" · {len(r.modeles)} identifiant(s) non testé(s)"
        elif r.modeles:
            ok = sum(v is True for v in r.modeles.values())
            modeles = f" · identifiants {ok}/{len(r.modeles)} vérifiés"
        lignes.append(f"  [{_SYMBOLE[r.etat]:>12}] {r.fournisseur:<12} {statut:<22}{modeles}")
        if r.detail:
            lignes.append(f"  {'':>14} {r.detail}")
        if r.quota:
            lignes.append(f"  {'':>14} quota : {r.quota}")
    lignes += ["", "Routes du mode Confidentiel (OpenRouter, zdr: true, data_collection: deny)"]
    for rt in rapport.routes:
        lignes.append(f"  [{rt.etat.upper():>12}] {rt.role:<22} {rt.modele}")
        if rt.detail:
            lignes.append(f"  {'':>14} {rt.hebergeurs_zdr} hébergeur(s) ZDR : {rt.detail}"
                          if rt.etat == "autorisee" else f"  {'':>14} {rt.detail}")
    n_ok, n = sum(r.repond for r in rapport.exiges), len(rapport.exiges)
    autorisees = sum(rt.etat == "autorisee" for rt in rapport.routes)
    lignes += [
        "",
        f"Fournisseurs exigés en phase 0 qui répondent : {n_ok}/{n} ({100 * n_ok // max(n, 1)} %)",
        f"Routes confidentielles autorisées : {autorisees}/{len(rapport.routes)}",
        "Rappel : double authentification à cocher à la main (docs/phases.md).",
    ]
    return "\n".join(lignes)
