import json

import httpx
import pytest

from tests.conftest import PHASE0, FauxFournisseurs
from verity import __main__ as cli
from verity import config, doctor

GENERATION = ("completions", "/messages", "generateContent", "embeddings", "/chat", "/responses")


def _diag(cfg, env, faux, **kw):
    return doctor.diagnostiquer(cfg, env=env, transport=httpx.MockTransport(faux), **kw)


def test_tous_les_fournisseurs_repondent(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    r = _diag(cfg_complete, env_complet, faux)
    assert {x.fournisseur for x in r.exiges} == PHASE0
    assert r.phase0_ok, [(x.fournisseur, x.etat, x.detail) for x in r.resultats]
    assert all(x.repond for x in r.resultats)
    for x in r.resultats:
        assert all(v is True for v in x.modeles.values()), x


def test_identifiants_verifies_y_compris_alias_mistral(cfg_complete, env_complet, sans_postgres):
    r = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete))
    par_nom = {x.fournisseur: x for x in r.resultats}
    assert par_nom["mistral"].modeles == {"mistral-medium-latest": True}
    assert par_nom["deepinfra"].modeles == {"deepseek-ai/DeepSeek-V4.1-Flash-1017": True}


def test_identifiant_introuvable_signale(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    faux.attendus["groq"] = ["autre-modele"]
    r = _diag(cfg_complete, env_complet, faux)
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert groq.modeles == {"qwen3.8-27b": False}
    assert "introuvable" in groq.detail


def test_secret_absent(cfg_complete, env_complet, sans_postgres):
    env = dict(env_complet)
    del env["GROQ_API_KEY"]
    r = _diag(cfg_complete, env, FauxFournisseurs(cfg_complete))
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert groq.etat == "absent" and not r.phase0_ok


def test_base_url_inconnue_bloque_la_phase(brut, env_complet, sans_postgres):
    cfg = config.ConfigModeles.model_validate(brut)  # refuseless sans base_url
    r = _diag(cfg, env_complet, FauxFournisseurs(cfg))
    ref = next(x for x in r.resultats if x.fournisseur == "refuseless")
    assert ref.etat == "non_configure" and not r.phase0_ok


@pytest.mark.parametrize("code,etat", [(401, "cle_refusee"), (403, "cle_refusee"), (429, "limite"), (500, "erreur"), (302, "erreur")])
def test_statuts_http(cfg_complete, env_complet, sans_postgres, code, etat):
    r = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete, {"api.groq.com": code}))
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert groq.etat == etat and not r.phase0_ok


def test_aucun_secret_affiche(cfg_complete, env_complet, sans_postgres):
    def panne(req):  # message d'erreur qui contient l'URL, donc la clé OpenAlex
        raise httpx.ConnectError(f"échec vers {req.url} avec {req.headers.get('authorization')}")

    r = doctor.diagnostiquer(cfg_complete, env=env_complet, transport=httpx.MockTransport(panne))
    sortie = doctor.afficher(r) + json.dumps(r.en_dict(), ensure_ascii=False)
    for v in env_complet.values():
        assert v not in sortie
    assert "***" in sortie


def test_aucun_appel_de_generation(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    _diag(cfg_complete, env_complet, faux)
    assert faux.requetes
    for req in faux.requetes:
        assert req.url.scheme == "https"
        assert not any(g in req.url.path for g in GENERATION), req.url
        assert req.method == "GET" or (req.method, req.url.host) == ("POST", "api.exa.ai")


@pytest.mark.parametrize("methode,url", [
    ("POST", "https://api.anthropic.com/v1/messages"),
    ("POST", "https://api.groq.com/openai/v1/chat/completions"),
    ("POST", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"),
    ("GET", "http://api.groq.com/openai/v1/models"),
])
def test_transport_garde_refuse(methode, url):
    with doctor.client_http(httpx.MockTransport(lambda r: httpx.Response(200))) as c:
        with pytest.raises(doctor.SondeErreur):
            c.request(methode, url)


def test_sans_quota_gratuit(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    r = _diag(cfg_complete, env_complet, faux, quota_gratuit=False)
    ignores = {x.fournisseur for x in r.resultats if x.etat == "ignore"}
    assert ignores == {"exa", "jina", "openalex"}
    assert not r.phase0_ok
    assert not any(h in {q.url.host for q in faux.requetes} for h in ("api.exa.ai", "r.jina.ai", "api.openalex.org"))


def test_routes_zdr(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    routes_cfg = cfg_complete.mode_confidentiel.routes.toutes()
    sans_zdr = routes_cfg["auditor"]

    def handler(req):
        if req.url.path.endswith("/endpoints/zdr"):
            faux.requetes.append(req)
            return httpx.Response(200, json={"data": [
                {"model_id": m, "provider_name": "H"} for m in routes_cfg.values() if m != sans_zdr]})
        return faux(req)

    r = _diag(cfg_complete, env_complet, handler)
    etats = {rt.role: rt.etat for rt in r.routes}
    assert etats["auditor"] == "refusee"
    assert etats["analyst"] == "autorisee"
    assert etats["ablitere"] == "refusee"  # ZDR non vérifiable hors OpenRouter


def test_route_inconnue_refusee(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)

    def handler(req):
        if req.url.host == "openrouter.ai" and req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        return faux(req)

    r = _diag(cfg_complete, env_complet, handler)
    assert all(rt.etat == "refusee" for rt in r.routes)


def test_cli_code_de_sortie(monkeypatch, capsys, cfg_complete, env_complet, sans_postgres):
    # Les deux rapports sont calculés avant de remplacer doctor.diagnostiquer.
    rapport_ok = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete))
    env = dict(env_complet)
    env.pop("TAVILY_API_KEY")
    rapport_ko = _diag(cfg_complete, env, FauxFournisseurs(cfg_complete))
    monkeypatch.setattr(doctor, "diagnostiquer", lambda cfg, quota_gratuit=True: rapport_ok)
    assert cli.main(["doctor", "--json"]) == 0
    sortie = json.loads(capsys.readouterr().out)
    assert sortie["exiges_repondent"] == sortie["exiges_total"] == 12
    monkeypatch.setattr(doctor, "diagnostiquer", lambda cfg, quota_gratuit=True: rapport_ko)
    assert cli.main(["doctor"]) == 1
