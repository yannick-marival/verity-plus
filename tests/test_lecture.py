"""Le texte provient des octets capturés ; sinon l'écart est marqué."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from tests.faux import FauxJina
from verity.collecte.capture import Capture
from verity.collecte.lecture import EchecLecture, LecteurJina, html_utf8, nature

PHRASE = "Le tunnel de base du Saint-Gothard a été mis en service en décembre 2016."


def cap(corps: bytes, ct: str, url="https://example.org/a", **h) -> Capture:
    return Capture(url=url, final_url=url, redirect_chain=[], http_status=200,
                   http_headers={"content-type": ct, **h}, corps=corps, server_ip="93.184.215.14",
                   retrieved_at=datetime.now(timezone.utc))


def lecteur(j: FauxJina) -> LecteurJina:
    return LecteurJina("cle-test", transport=httpx.MockTransport(j))


def test_html_capture_envoye_a_jina():
    j = FauxJina()
    t = lecteur(j).lire(cap(f"<html><body><p>{PHRASE}</p></body></html>".encode(), "text/html; charset=utf-8"))
    assert t.depuis_capture and t.outil == "jina-reader:html-capture"
    assert PHRASE in t.contenu
    assert "html" in j.requetes[0] and len(j.requetes) == 1


def test_html_latin1_redecode_en_utf8():
    corps = f'<html><head><meta charset="iso-8859-1"></head><body><p>{PHRASE}</p></body></html>'.encode("latin-1")
    h = html_utf8(cap(corps, "text/html"))
    assert h.startswith('<meta charset="utf-8">') and "été" in h and "décembre" in h


def test_pdf_envoye_en_base64():
    j = FauxJina()
    t = lecteur(j).lire(cap(b"%PDF-1.4 BT (" + PHRASE.encode("latin-1") + b") Tj ET", "application/pdf"))
    assert t.outil == "jina-reader:pdf-capture" and "pdf" in j.requetes[0]
    assert "Saint-Gothard" in t.contenu


def test_repli_url_marque_hors_capture():
    url = "https://example.org/refus"
    j = FauxJina(refuse_fourni={url}, pages_url={url: PHRASE + " Texte relu par Jina."})
    t = lecteur(j).lire(cap(b"<html><p>x</p></html>", "text/html", url=url))
    assert t.depuis_capture is False and t.outil == "jina-reader:url"
    assert len(t.sha256) == 64 and t.lu_a.tzinfo is not None
    assert [list(r) for r in j.requetes] == [["url", "html"], ["url"]]


def test_texte_brut_sans_service_tiers():
    j = FauxJina()
    t = lecteur(j).lire(cap(PHRASE.encode(), "text/plain; charset=utf-8"))
    assert t.outil == "decodage-direct" and j.requetes == []


def test_image_illisible():
    with pytest.raises(EchecLecture) as e:
        lecteur(FauxJina()).lire(cap(b"\x89PNG....", "image/png"))
    assert e.value.code == "type_non_lisible"


def test_page_vide():
    with pytest.raises(EchecLecture) as e:
        lecteur(FauxJina()).lire(cap(b"<html><body></body></html>", "text/html"))
    assert e.value.code == "texte_vide"


def test_nature_par_signature():
    assert nature(cap(b"%PDF-1.7", "application/octet-stream")) == "pdf"
    assert nature(cap(b"<!DOCTYPE html><html>", "")) == "html"


def test_entetes_jina_sans_liens_ni_bandeaux():
    vus = []

    def h(req):
        vus.append(req)
        return httpx.Response(200, json={"data": {"content": PHRASE}})

    LecteurJina("cle-test", transport=httpx.MockTransport(h)).lire(cap(b"<html><p>x</p></html>", "text/html"))
    assert vus[0].headers["x-md-link-style"] == "discarded"
    assert "cookie" in vus[0].headers["x-remove-selector"]


def test_caractere_nul_retire():
    t = lecteur(FauxJina()).lire(cap(f"{PHRASE}\x00 Suite\x00 du texte.".encode(), "text/plain; charset=utf-8"))
    assert "\x00" not in t.contenu and "Suite du texte." in t.contenu
