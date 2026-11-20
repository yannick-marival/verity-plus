"""Règle 8 : http(s) seulement, aucune adresse privée ou locale, chaque redirection revérifiée."""

from __future__ import annotations

import httpcore
import httpx
import pytest

from tests.faux import FauxWeb, resolveur
from verity.collecte import capture as cap
from verity.collecte.filtrage import ReseauFiltre, UrlRefusee, adresse_publique, resoudre_systeme, verifier_url

DNS_PIEGE = {
    "127.0.0.1.nip.io": ["127.0.0.1"],
    "10.0.0.1.nip.io": ["10.0.0.1"],
    "mixte.example.org": ["93.184.215.14", "10.1.2.3"],
}


def dns(hote: str, port: int) -> list[str]:
    if hote in DNS_PIEGE:
        return DNS_PIEGE[hote]
    return resoudre_systeme(hote, port)   # adresses littérales : résolues localement, sans réseau


PIEGES = [
    "http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://2130706433/",
    "http://0x7f000001/", "http://017700000001/", "http://127.1/", "http://0/", "http://0.0.0.0/",
    "http://10.0.0.1/", "http://172.16.0.1/", "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[fd00::1]/", "http://[fe80::1]/",
    "http://[::ffff:127.0.0.1]/", "http://[::ffff:a9fe:a9fe]/", "http://100.64.0.1/",
    "http://127.0.0.1.nip.io/", "http://10.0.0.1.nip.io/", "http://metadata.google.internal/",
    "http://service.internal/", "http://imprimante.local/", "file:///etc/passwd", "ftp://example.com/",
    "gopher://127.0.0.1:70/", "http://" + "u" + ":" + "p" + "@example.com/", "http://example.com:22/",
    "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/", "http://mixte.example.org/",
]


@pytest.mark.parametrize("url", PIEGES)
def test_url_piegee_refusee(url):
    with pytest.raises(UrlRefusee):
        verifier_url(url, dns)


def test_au_moins_30_pieges():
    assert len(PIEGES) >= 30


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "http://www.admin.ch/", "https://example.com:8443/x"])
def test_url_publique_admise(url):
    assert verifier_url(url, resolveur()) == url


@pytest.mark.parametrize("ip,ok", [("93.184.215.14", True), ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", True),
                                   ("::ffff:93.184.215.14", True), ("10.0.0.1", False), ("224.0.0.1", False),
                                   ("::", False), ("fc00::1", False), ("240.0.0.1", False)])
def test_adresse_publique(ip, ok):
    assert adresse_publique(ip) is ok


def test_moteur_reseau_refuse_une_adresse_interne():
    backend = ReseauFiltre(resolveur({"piege.test": ["127.0.0.1"]}))
    with pytest.raises(httpcore.ConnectError, match="adresse_interne"):
        backend.connect_tcp("piege.test", 80, timeout=1)


def test_dns_rebinding_bloque_a_la_connexion():
    """Le nom est public au contrôle, interne à la connexion : le vrai transport refuse."""
    client = cap.client_web(resoudre=lambda h, p: ["127.0.0.1"])   # réponse DNS au moment de se connecter
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("http://rebind.example.org/", client, resoudre=lambda h, p: ["93.184.215.14"])
    assert e.value.code == "url_refusee_adresse_interne"


def _client(pages):
    web = FauxWeb(pages)
    return web, cap.client_web(transport=httpx.MockTransport(web))


def test_redirection_vers_adresse_interne_bloquee():
    web, c = _client({"https://example.org/a": (302, {"location": "http://10.0.0.1/admin"}, b"")})
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("https://example.org/a", c, resolveur())
    assert e.value.code == "url_refusee_adresse_interne"
    assert web.vus == ["https://example.org/a"]


def test_redirection_vers_file_bloquee():
    _, c = _client({"https://example.org/a": (301, {"location": "file:///etc/passwd"}, b"")})
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("https://example.org/a", c, resolveur())
    assert e.value.code == "url_refusee_schema_interdit"


def test_redirections_suivies_et_notees():
    _, c = _client({
        "http://example.org/a": (301, {"location": "https://example.org/b"}, b""),
        "https://example.org/b": (302, {"location": "/c#frag"}, b""),
        "https://example.org/c": (200, {"content-type": "text/html"}, b"<p>ok</p>"),
    })
    r = cap.capturer("http://example.org/a", c, resolveur())
    assert r.final_url == "https://example.org/c"
    assert r.redirect_chain == ["http://example.org/a", "https://example.org/b"]
    assert r.statuts_intermediaires == [301, 302]
    assert r.corps == b"<p>ok</p>" and r.http_status == 200


def test_boucle_de_redirections():
    _, c = _client({"https://example.org/a": (302, {"location": "/a"}, b"")})
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("https://example.org/a", c, resolveur())
    assert e.value.code == "redirections_excessives"


def test_taille_limitee_a_20_mo():
    _, c = _client({"https://example.org/gros": (200, {}, b"x" * (cap.TAILLE_MAX + 1))})
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("https://example.org/gros", c, resolveur())
    assert e.value.code == "trop_gros"


def test_delai_total_30_s():
    temps = iter([0.0, 31.0, 31.0, 31.0])
    _, c = _client({"https://example.org/a": (302, {"location": "/b"}, b"")})
    with pytest.raises(cap.EchecCapture) as e:
        cap.capturer("https://example.org/a", c, resolveur(), horloge=lambda: next(temps))
    assert e.value.code == "delai_depasse"


def test_user_agent_et_octets_bruts():
    vus = []

    def h(req):
        vus.append(req)
        return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"\x1f\x8bBRUT"))

    c = cap.client_web(transport=httpx.MockTransport(h))
    r = cap.capturer("https://example.org/", c, resolveur())
    assert vus[0].headers["user-agent"] == "verity-plus/0.1"
    assert vus[0].headers["accept-encoding"] == "identity"
    assert r.corps == b"\x1f\x8bBRUT"   # stocké tel que reçu, sans décompression


def test_aucun_proxy_herite(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    c = cap.client_web(resoudre=resolveur())
    assert c._trust_env is False
