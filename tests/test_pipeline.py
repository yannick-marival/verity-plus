"""Collecte de bout en bout (faux web, faux Jina, faux R2, vraie base de test) et purge."""

from __future__ import annotations

import hashlib
import uuid

import httpx
import pytest

from tests.faux import BUCKET, FauxJina, FauxMoteurs, FauxR2, FauxWeb, env_r2, resolveur
from verity.collecte import r2 as r2mod
from verity.collecte.capture import client_web
from verity.collecte.lecture import LecteurJina
from verity.collecte.pipeline import DRAPEAU_HORS_CAPTURE, collecter
from verity.conformite.purge import purger
from verity.securite import journal

H = {"content-type": "text/html; charset=utf-8", "date": "Thu, 19 Nov 2026 10:00:00 GMT"}


def page(titre: str, phrases: list[str], meta: str = "") -> bytes:
    corps = "".join(f"<p>{p}</p>" for p in phrases)
    return f"<html><head>{meta}<title>{titre}</title></head><body>{corps}</body></html>".encode()


ARTICLE = page("Gothard", ["Le tunnel de base du Saint-Gothard a été mis en service le 11 décembre 2016.",
                           "Il mesure 57 kilomètres. Sa construction a duré dix-sept ans."],
               '<meta property="article:published_time" content="2016-06-01">')
AUTRE = page("Rail", ["Les CFF exploitent le réseau ferroviaire suisse depuis 1902.",
                      "Le réseau compte plus de trois mille kilomètres de lignes."])

PAGES = {
    "https://news.example.org/gothard": (200, H, ARTICLE),
    "https://copie.example.net/gothard": (200, H, ARTICLE),                    # copie exacte
    "https://rail.example.com/a": (301, {"location": "https://rail.example.com/b"}, b""),
    "https://rail.example.com/b": (200, H, AUTRE),
    "https://paywall.example.org/x": (403, H, b"interdit"),
    "https://js.example.org/app": (200, H, b"<html><body><div id=app></div></body></html>"),
    "https://image.example.org/i.png": (200, {"content-type": "image/png"}, b"\x89PNG"),
}
JS_TEXTE = "Contenu rendu par JavaScript sur la page de l'application. Deuxième phrase du contenu rendu."


@pytest.fixture
def services():
    faux_r2 = FauxR2()
    r2 = r2mod.R2(env_r2(), transport=httpx.MockTransport(faux_r2))
    web = FauxWeb(PAGES)
    jina = FauxJina(pages_url={"https://js.example.org/app": JS_TEXTE})
    lecteur = LecteurJina("cle-test", transport=httpx.MockTransport(jina))
    moteurs = FauxMoteurs({
        "tavily": [("https://news.example.org/gothard#haut", None), ("https://paywall.example.org/x", None),
                   ("http://10.0.0.1/admin", None), ("https://js.example.org/app", None)],
        "exa": [("https://news.example.org/gothard", "2016-06-02"), ("https://copie.example.net/gothard", None),
                ("https://rail.example.com/a", None), ("https://image.example.org/i.png", None)],
    }, echecs={"openalex": "http_503"})
    return faux_r2, r2, lecteur, moteurs, client_web(transport=httpx.MockTransport(web))


def _collecter(base, services, question="Quand le tunnel du Gothard a-t-il ouvert ?"):
    faux_r2, r2, lecteur, moteurs, web = services
    return collecter(base, r2, lecteur, moteurs, web, question,
                     n_par_moteur={"tavily": 5, "exa": 5, "openalex": 3}, paralleles=2, resoudre=resolveur())


def test_collecte_complete(base, services):
    faux_r2 = services[0]
    b = _collecter(base, services)
    inv = b.investigation_id
    codes = {t.url: t.code for t in b.tentatives}
    assert codes == {
        "https://news.example.org/gothard": "ok",
        "https://copie.example.net/gothard": "doublon",
        "https://rail.example.com/a": "ok",
        "https://js.example.org/app": "ok",
        "https://paywall.example.org/x": "http_403",
        "http://10.0.0.1/admin": "url_refusee_adresse_interne",
        "https://image.example.org/i.png": "type_non_lisible",
    }

    sources = base.execute("""select id, url, final_url, redirect_chain, retrieved_at, http_status, http_headers,
                                     sha256, r2_key, published_at, flags, server_ip
                              from sources where investigation_id = %s order by id""", (inv,)).fetchall()
    assert len(sources) == 3
    for sid, url, final, chaine, quand, statut, entetes, sha, cle, pub, flags, ip in sources:
        assert url and final and quand and statut == 200 and entetes and len(sha) == 64
        assert cle == f"brut/{inv}/{sha}" and hashlib.sha256(faux_r2.objets[cle]).hexdigest() == sha
        n = base.execute("select count(*) from passages where source_id = %s", (sid,)).fetchone()[0]
        assert n >= 1
    news = next(s for s in sources if "news" in s[1])
    assert str(news[9]) == "2016-06-01"                      # meta article:published_time avant Exa
    rail = next(s for s in sources if "rail" in s[1])
    assert rail[2] == "https://rail.example.com/b" and rail[3] == ["https://rail.example.com/a"]
    js = next(s for s in sources if "js." in s[1])
    assert js[10] == [DRAPEAU_HORS_CAPTURE]                  # texte relu par Jina, écart signalé


def test_extraits_issus_du_texte_stocke(base, services):
    faux_r2 = services[0]
    b = _collecter(base, services)
    rows = base.execute("""select p.text, p.char_start, p.char_end, c.location, c.sha256
                           from passages p join sources s on s.id = p.source_id
                           join captures c on c.source_id = s.id and c.kind = 'texte'
                           where s.investigation_id = %s""", (b.investigation_id,)).fetchall()
    assert rows
    for texte, a, z, cle, sha in rows:
        assert cle.startswith(f"texte/{b.investigation_id}/")
        stocke = faux_r2.objets[cle]
        assert hashlib.sha256(stocke).hexdigest() == sha
        assert stocke.decode("utf-8")[a:z] == texte


def test_echecs_dans_coverage_et_audit(base, services):
    b = _collecter(base, services)
    inv = b.investigation_id
    cov = dict((f, (e, n)) for f, e, n in base.execute(
        "select source_family, state, note from coverage where investigation_id = %s", (inv,)))
    assert cov["presse"][0] == "trouve"
    for code in ("paywall.example.org http_403", "10.0.0.1 url_refusee_adresse_interne",
                 "image.example.org type_non_lisible"):
        assert code in cov["presse"][1]
    assert cov["academique"] == ("inaccessible", "1 échec(s) : moteur openalex")

    echecs = base.execute("select object_id, detail from audit_log where action = 'lecture_echec' "
                          "and investigation_id = %s", (inv,)).fetchall()
    assert len(echecs) == 3
    for oid, detail in echecs:
        assert len(oid) == 64 and set(detail) == {"code", "moteur"}   # empreinte de l'URL, jamais l'URL
    assert base.execute("select count(*) from audit_log where action = 'recherche_echec'").fetchone()[0] == 1
    assert journal.verifier(base).ok


def test_doublon_rattache_au_moteur(base, services):
    b = _collecter(base, services)
    n = base.execute("""select count(distinct q.engine) from search_hits h join search_queries q on q.id = h.query_id
                        join sources s on s.id = h.source_id where s.url = 'https://news.example.org/gothard'
                        and s.investigation_id = %s""", (b.investigation_id,)).fetchone()[0]
    assert n == 2


def test_purge_efface_les_objets_r2_de_l_enquete_seulement(base, services):
    faux_r2, r2 = services[0], services[1]
    b1 = _collecter(base, services)
    b2 = _collecter(base, services, "Autre question sur le Gothard ?")
    p1 = [k for k in faux_r2.objets if f"/{b1.investigation_id}/" in k]
    p2 = [k for k in faux_r2.objets if f"/{b2.investigation_id}/" in k]
    assert p1 and p2 and {k.split("/")[0] for k in p1} == {"brut", "texte"}

    bilan = purger(base, r2, b1.investigation_id)
    assert bilan.objets_r2 == len(p1) and bilan.sources == 3
    assert not any(f"/{b1.investigation_id}/" in k for k in faux_r2.objets)
    assert sorted(k for k in faux_r2.objets if f"/{b2.investigation_id}/" in k) == sorted(p2)
    assert base.execute("select count(*) from sources where investigation_id = %s",
                        (b1.investigation_id,)).fetchone()[0] == 0
    assert base.execute("select count(*) from audit_log where investigation_id = %s and action = 'enquete_purgee'",
                        (b1.investigation_id,)).fetchone()[0] == 1
    assert journal.verifier(base).ok


def test_cles_r2_validees():
    inv = uuid.uuid4()
    assert r2mod.cle("brut", inv, "a" * 64) == f"brut/{inv}/{'a' * 64}"
    for args in (("autre", inv, "a" * 64), ("brut", "pas-un-uuid", "a" * 64), ("brut", inv, "../x")):
        with pytest.raises(ValueError):
            r2mod.cle(*args)
    assert BUCKET


@pytest.mark.skipif(not all(__import__("os").environ.get(k) for k in r2mod.SECRETS_R2),
                    reason="secrets R2 absents (CI)")
def test_purge_sur_le_vrai_r2(base):
    """Même preuve sur le vrai bucket R2, sous un identifiant d'enquête neuf."""
    import os
    r2 = r2mod.R2.depuis_env(os.environ)
    inv = base.execute("insert into investigations (question, level, mode) values ('test purge', 1, 'public') "
                       "returning id").fetchone()[0]
    autre = uuid.uuid4()
    base.commit()
    cles = [r2mod.cle("brut", inv, hashlib.sha256(b"a").hexdigest()),
            r2mod.cle("texte", inv, hashlib.sha256(b"b").hexdigest())]
    temoin = r2mod.cle("brut", autre, hashlib.sha256(b"c").hexdigest())
    for k in cles + [temoin]:
        r2.deposer(k, b"essai", "text/plain")
    try:
        assert purger(base, r2, inv).objets_r2 == 2
        assert all(r2.lister(p) == [] for p in r2mod.prefixes_enquete(inv))
        assert r2.lister(r2mod.prefixes_enquete(autre)[0]) == [temoin]
    finally:
        r2.supprimer(temoin)
