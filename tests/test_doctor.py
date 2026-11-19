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
    attendu = config.decouper(cfg_complete.auditor.principal)[1]
    assert groq.modeles == {attendu: False}
    assert "introuvable" in groq.detail


def test_secret_absent(cfg_complete, env_complet, sans_postgres):
    env = dict(env_complet)
    del env["GROQ_API_KEY"]
    r = _diag(cfg_complete, env, FauxFournisseurs(cfg_complete))
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert groq.etat == "absent" and not r.phase0_ok


def test_base_url_inconnue_bloque_la_phase(brut, env_complet, sans_postgres):
    brut["fournisseurs"]["refuseless"]["base_url"] = None
    cfg = config.ConfigModeles.model_validate(brut)
    r = _diag(cfg, env_complet, FauxFournisseurs(cfg))
    ref = next(x for x in r.resultats if x.fournisseur == "refuseless")
    assert ref.etat == "non_configure" and not r.phase0_ok


@pytest.mark.parametrize("code,etat", [(401, "cle_refusee"), (403, "cle_refusee"), (429, "limite"), (500, "erreur"), (302, "erreur")])
def test_statuts_http(cfg_complete, env_complet, sans_postgres, code, etat):
    r = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete, {"api.groq.com": code}))
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert groq.etat == etat and not r.phase0_ok


def _sortie(r):
    return doctor.afficher(r) + json.dumps(r.en_dict(), ensure_ascii=False)


def _formes(v):
    """Toutes les façons dont une valeur de secret peut apparaître dans un texte."""
    return {v, v.strip(), repr(v)[1:-1], repr(v.strip())[1:-1]} - {""}


def test_aucun_secret_affiche(cfg_complete, env_complet, sans_postgres):
    def panne(req):  # message d'erreur qui contient l'URL, donc la clé OpenAlex
        raise httpx.ConnectError(f"échec vers {req.url} avec {req.headers.get('authorization')}")

    r = doctor.diagnostiquer(cfg_complete, env=env_complet, transport=httpx.MockTransport(panne))
    sortie = _sortie(r)
    for v in env_complet.values():
        assert v not in sortie
    assert "ConnectError" in sortie


def test_local_protocol_error_n_affiche_pas_la_cle(cfg_complete, env_complet, sans_postgres):
    """Régression : une clé suivie d'un retour à la ligne faisait lever par h11 une
    LocalProtocolError dont le texte recopiait l'en-tête Authorization."""
    env = {k: f"  {v}\n" for k, v in env_complet.items()}  # espaces et retour à la ligne

    def h11_refuse(req):
        auth = req.headers.get("authorization") or req.headers.get("x-api-key") or ""
        raise httpx.LocalProtocolError(f"Illegal header value b{auth!r} ; url={req.url}")

    r = doctor.diagnostiquer(cfg_complete, env=env, transport=httpx.MockTransport(h11_refuse))
    sortie = _sortie(r)
    for v in env.values():
        for forme in _formes(v):
            assert forme not in sortie, forme
    erreurs = [x for x in r.resultats if x.etat == "erreur"]
    assert erreurs and all(x.detail == "LocalProtocolError" for x in erreurs)


def test_exception_quelconque_type_seul(cfg_complete, env_complet, sans_postgres):
    secret = env_complet["GROQ_API_KEY"]

    def handler(req):
        if req.url.host == "api.groq.com":
            raise RuntimeError(f"fuite {secret} {secret.upper()} {secret[::-1]}")
        return FauxFournisseurs(cfg_complete)(req)

    r = _diag(cfg_complete, env_complet, handler)
    groq = next(x for x in r.resultats if x.fournisseur == "groq")
    assert (groq.etat, groq.detail) == ("erreur", "RuntimeError")
    sortie = _sortie(r)
    assert secret not in sortie and secret.upper() not in sortie and secret[::-1] not in sortie


def test_code_http_seul_dans_l_erreur(cfg_complete, env_complet, sans_postgres):
    r = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete, {"r2.cloudflarestorage.com": 403}))
    cf = next(x for x in r.resultats if x.fournisseur == "cloudflare")
    assert (cf.etat, cf.detail) == ("cle_refusee", "R2 : HTTP 403")


def test_secrets_lus_sans_espaces(cfg_complete, env_complet, sans_postgres):
    env = {k: f" \t{v}\r\n" for k, v in env_complet.items()}
    faux = FauxFournisseurs(cfg_complete)
    r = _diag(cfg_complete, env, faux)
    assert r.phase0_ok, [(x.fournisseur, x.etat, x.detail) for x in r.resultats]
    groq = next(q for q in faux.requetes if q.url.host == "api.groq.com")
    assert groq.headers["authorization"] == f"Bearer {env_complet['GROQ_API_KEY']}"


def test_secret_fait_d_espaces_est_absent(cfg_complete, env_complet, sans_postgres):
    env = dict(env_complet, GROQ_API_KEY=" \n ")
    r = _diag(cfg_complete, env, FauxFournisseurs(cfg_complete))
    assert next(x for x in r.resultats if x.fournisseur == "groq").etat == "absent"


# --------------------------------------------------------------------------
# Cloudflare


def test_cloudflare_jeton_utilisateur_et_head_r2(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    r = _diag(cfg_complete, env_complet, faux)
    cf = next(x for x in r.resultats if x.fournisseur == "cloudflare")
    assert cf.etat == "ok", cf
    reqs = [q for q in faux.requetes if "cloudflare" in q.url.host]
    assert [(q.method, str(q.url)) for q in reqs] == [
        ("GET", "https://api.cloudflare.com/client/v4/user/tokens/verify"),
        # le nom du bucket en fin de CLOUDFLARE_ENDPOINT_URL n'est pas doublé
        ("HEAD", "https://compte0test0r2.r2.cloudflarestorage.com/bucket-test-verity"),
    ]
    head = reqs[1]
    assert head.headers["authorization"].startswith(
        f"AWS4-HMAC-SHA256 Credential={env_complet['CLOUDFLARE_ACCESS_KEY_ID']}/")
    assert env_complet["CLOUDFLARE_SECRET_ACCESS_KEY"] not in str(head.headers)


def test_cloudflare_jeton_inactif(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)

    def handler(req):
        if req.url.host == "api.cloudflare.com":
            return httpx.Response(200, json={"success": True, "result": {"status": "disabled"}, "errors": []})
        return faux(req)

    cf = next(x for x in _diag(cfg_complete, env_complet, handler).resultats if x.fournisseur == "cloudflare")
    assert cf.etat == "cle_refusee" and "disabled" in cf.detail


@pytest.mark.parametrize("modif,etat,mot", [
    (lambda e: e["CLOUDFLARE_ACCESS_KEY_ID"], "cle_refusee", "identique"),
    (None, "erreur", "minuscules"),
])
def test_cloudflare_saisie_incorrecte(cfg_complete, env_complet, sans_postgres, modif, etat, mot):
    env = dict(env_complet)
    if modif:
        env["CLOUDFLARE_SECRET_ACCESS_KEY"] = modif(env)
    else:
        env["CLOUDFLARE_BUCKET_NAME"] = "Bucket-Verity"
    faux = FauxFournisseurs(cfg_complete)
    cf = next(x for x in _diag(cfg_complete, env, faux).resultats if x.fournisseur == "cloudflare")
    assert cf.etat == etat and mot in cf.detail
    assert not any(q.method == "HEAD" for q in faux.requetes)  # rien n'est envoyé à R2
    for v in env.values():
        assert v not in cf.detail


def test_cloudflare_bucket_introuvable(cfg_complete, env_complet, sans_postgres):
    r = _diag(cfg_complete, env_complet, FauxFournisseurs(cfg_complete, {"r2.cloudflarestorage.com": 404}))
    cf = next(x for x in r.resultats if x.fournisseur == "cloudflare")
    assert cf.etat == "erreur" and "introuvable" in cf.detail


@pytest.mark.parametrize("endpoint,attendu", [
    ("https://abc123.r2.cloudflarestorage.com", "https://abc123.r2.cloudflarestorage.com"),
    ("https://abc123.r2.cloudflarestorage.com/", "https://abc123.r2.cloudflarestorage.com"),
    ("https://abc123.r2.cloudflarestorage.com/mon-bucket", "https://abc123.r2.cloudflarestorage.com"),
    ("https://ABC123.eu.r2.cloudflarestorage.com/mon-bucket/", "https://abc123.eu.r2.cloudflarestorage.com"),
])
def test_hote_r2(endpoint, attendu):
    assert doctor.hote_r2(endpoint, "abc123") == attendu


@pytest.mark.parametrize("endpoint", [
    "http://abc123.r2.cloudflarestorage.com",
    "https://autre.r2.cloudflarestorage.com",
    "https://abc123.r2.cloudflarestorage.com.exemple.net",
    "https://exemple.net/abc123.r2.cloudflarestorage.com",
])
def test_hote_r2_refuse(endpoint):
    with pytest.raises(doctor.SondeErreur):
        doctor.hote_r2(endpoint, "abc123")


def test_sigv4_vecteur_aws():
    """Vecteur « get-vanilla » de la suite de tests publique AWS Signature V4."""
    from datetime import datetime, timezone
    instant = datetime(2015, 8, 30, 12, 36, tzinfo=timezone.utc)
    auth = doctor.signer_sigv4(
        "GET", "https://example.amazonaws.com/",
        {"host": "example.amazonaws.com", "x-amz-date": "20150830T123600Z"},
        "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "us-east-1", "service", instant,
    )
    assert auth == (
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )


def test_aucun_appel_de_generation(cfg_complete, env_complet, sans_postgres):
    faux = FauxFournisseurs(cfg_complete)
    _diag(cfg_complete, env_complet, faux)
    assert faux.requetes
    for req in faux.requetes:
        assert req.url.scheme == "https"
        assert not any(g in req.url.path for g in GENERATION), req.url
        assert (req.method == "GET" or (req.method, req.url.host) == ("POST", "api.exa.ai")
                or (req.method == "HEAD" and req.url.host.endswith(".r2.cloudflarestorage.com")))


@pytest.mark.parametrize("methode,url", [
    ("POST", "https://api.anthropic.com/v1/messages"),
    ("POST", "https://api.groq.com/openai/v1/chat/completions"),
    ("POST", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"),
    ("GET", "http://api.groq.com/openai/v1/models"),
    ("HEAD", "https://exemple.net/bucket"),
    ("HEAD", "https://compte.r2.cloudflarestorage.com/bucket/objet"),
    ("PUT", "https://compte.r2.cloudflarestorage.com/bucket"),
    ("GET", "https://api.cloudflare.com/client/v4/accounts/x/r2/buckets"),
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
