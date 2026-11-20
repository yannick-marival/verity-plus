"""Garde de la base de test, faux fournisseurs et faux services (R2, Jina, web).

Les tests refusent de démarrer si NEON_TEST_DATABASE_URL est vide ou désigne la
même base que NEON_DATABASE_URL.
"""

from __future__ import annotations

import copy
import json
import os
import secrets

import httpx
import pytest
import yaml

from verity import config, db


def pytest_sessionstart(session):
    try:
        db.url_base_de_test(os.environ)
    except db.BaseIntrouvable as e:
        pytest.exit(str(e), returncode=4)


@pytest.fixture
def base():
    """Connexion à la base de test, dans un schéma neuf détruit après le test."""
    url = db.url_base_de_test(os.environ)
    schema = "t_" + secrets.token_hex(6)
    cx = db.connecter(url)
    cx.execute(f"create schema {schema}")
    cx.execute(f"set search_path to {schema}")
    cx.commit()
    db.preparer(cx)
    try:
        yield cx
    finally:
        cx.rollback()
        cx.execute(f"drop schema {schema} cascade")
        cx.commit()
        cx.close()

PHASE0 = {
    "anthropic", "gemini", "groq", "openrouter", "deepinfra", "refuseless",
    "tavily", "exa", "jina", "openalex", "neon", "cloudflare",
}


@pytest.fixture
def brut() -> dict:
    with open(config.CHEMIN_MODELES, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture
def cfg_complete(brut) -> config.ConfigModeles:
    """La vraie configuration, avec les base_url encore inconnues remplies."""
    d = copy.deepcopy(brut)
    d["fournisseurs"]["refuseless"]["base_url"] = "https://api.refuseless.test/v1"
    d["fournisseurs"]["abliteration"]["base_url"] = "https://api.abliteration.test/v1"
    return config.ConfigModeles.model_validate(d)


@pytest.fixture
def env_complet(cfg_complete) -> dict[str, str]:
    # Valeurs factices construites à l'exécution : rien qui ressemble à une clé dans le dépôt.
    env = {s: f"valeur-test-{s.lower()}" for f in cfg_complete.fournisseurs.values() for s in f.secrets}
    # R2 exige un point d'accès cohérent avec le compte ; il se termine ici par le
    # nom du bucket, que doctor doit retirer.
    env["CLOUDFLARE_ACCOUNT_ID"] = "compte0test0r2"
    env["CLOUDFLARE_BUCKET_NAME"] = "bucket-test-verity"
    env["CLOUDFLARE_ENDPOINT_URL"] = "https://compte0test0r2.r2.cloudflarestorage.com/bucket-test-verity"
    return env


class FauxFournisseurs:
    """Répond comme les vraies API, et note chaque requête reçue."""

    def __init__(self, cfg: config.ConfigModeles, statut_force: dict[str, int] | None = None):
        self.cfg = cfg
        self.requetes: list[httpx.Request] = []
        self.statut_force = statut_force or {}
        self.attendus: dict[str, list[str]] = {}
        for ref in cfg.modeles().values():
            f, m = config.decouper(ref)
            self.attendus.setdefault(f, []).append(m)

    def ids(self, f: str) -> list[dict]:
        return [{"id": m} for m in self.attendus.get(f, [])]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requetes.append(req)
        h, p = req.url.host, req.url.path
        for hote, code in self.statut_force.items():
            if hote in h:
                return httpx.Response(code, json={"error": "forcé"})
        j = lambda d, **kw: httpx.Response(200, content=json.dumps(d), headers={"content-type": "application/json", **kw})  # noqa: E731
        if h == "api.anthropic.com":
            return j({"data": self.ids("anthropic"), "has_more": False},
                     **{"anthropic-ratelimit-requests-remaining": "49"})
        if h == "generativelanguage.googleapis.com":
            return j({"models": [{"name": f"models/{m}"} for m in self.attendus["gemini"]]})
        if h == "openrouter.ai":
            routes = list(self.cfg.mode_confidentiel.routes.toutes().values())
            if p.endswith("/key"):
                return j({"data": {"usage": 0, "limit": None, "limit_remaining": None, "is_free_tier": True}})
            if p.endswith("/models"):
                return j({"data": self.ids("openrouter") + [{"id": r} for r in routes]})
            if p.endswith("/endpoints/zdr"):
                return j({"data": [{"model_id": r, "provider_name": "Hôte"} for r in routes]})
        if h == "api.groq.com":
            return j({"data": self.ids("groq")}, **{"x-ratelimit-remaining-requests": "999"})
        if h == "api.deepinfra.com":
            return j({"data": self.ids("deepinfra")})
        if h == "api.refuseless.test":
            return j({"data": self.ids("refuseless")})
        if h == "api.abliteration.test":
            return j({"data": self.ids("abliteration")})
        if h == "api.mistral.ai":
            return j({"data": [{"id": "mistral-medium-2611", "aliases": self.attendus["mistral"]}]})
        if h == "api.z.ai":
            return j({"data": self.ids("zai")})
        if h == "api.openai.com":
            return j({"data": self.ids("openai")})
        if h == "api.tavily.com":
            return j({"key": {"usage": 3, "limit": 1000}, "account": {"current_plan": "Researcher", "plan_usage": 3, "plan_limit": 1000}})
        if h == "api.exa.ai":
            return j({"results": [{}], "costDollars": {"total": 0.005}})
        if h == "r.jina.ai":
            return j({"data": {"usage": {"tokens": 120}}})
        if h == "api.openalex.org":
            return j({"results": [{"id": "W1"}]})
        if h == "api.cloudflare.com" and p.endswith("/user/tokens/verify"):
            return j({"success": True, "result": {"id": "t", "status": "active"}, "errors": []})
        if h.endswith(".r2.cloudflarestorage.com") and req.method == "HEAD":
            auth = req.headers.get("authorization", "")
            ok = auth.startswith("AWS4-HMAC-SHA256 Credential=") and "/auto/s3/aws4_request" in auth
            return httpx.Response(200 if ok else 403)
        return httpx.Response(404)


@pytest.fixture
def sans_postgres(monkeypatch):
    from verity import doctor
    monkeypatch.setitem(doctor.SONDES, "postgres", lambda c, f, s: (None, "Postgres 17 (factice)"))
