"""Extraits, SHA-256, SimHash et dates."""

from __future__ import annotations

import random
from datetime import date

import pytest

from verity.documents import dates
from verity.documents.empreintes import distance, non_signe, sha256, signe, simhash
from verity.documents.extraits import PHRASES_MAX, _phrases, decouper, identifiant

TEXTE = """# Le tunnel de base du Gothard

Le tunnel a été inauguré le 1er juin 2016. M. Leuenberger était présent selon l'art. 3 al. 2. Il mesure 57 km ! Est-ce le plus long ? Oui.

- Premier point de liste
- Second point

| a | b |
|---|---|

Am 1. Juni 2016 wurde er eröffnet. Dernière phrase sans point"""


def test_positions_exactes():
    ex = decouper(TEXTE)
    assert ex, "aucun extrait"
    for e in ex:
        assert TEXTE[e.char_start:e.char_end] == e.text
        assert e.text == e.text.strip()
    assert [e.ordinal for e in ex] == list(range(1, len(ex) + 1))


def test_une_a_trois_phrases():
    for e in decouper(TEXTE):
        assert 1 <= len(_phrases(e.text, 0, len(e.text))) <= PHRASES_MAX


def test_jamais_a_cheval_sur_deux_paragraphes():
    for e in decouper(TEXTE):
        assert "\n\n" not in e.text
        assert not (e.text.startswith("#") and "\n" in e.text)


def test_abreviations_et_dates_ne_coupent_pas():
    textes = [e.text for e in decouper(TEXTE)]
    assert any("M. Leuenberger était présent selon l'art. 3 al. 2." in t for t in textes)
    assert any(t.startswith("Am 1. Juni 2016 wurde er eröffnet.") for t in textes)


def test_morceaux_sans_lettres_ignores():
    assert all("|---|" not in e.text for e in decouper(TEXTE))


def test_texte_long_lineaire():
    gros = ("Une phrase de test assez longue. " * 30 + "\n\n") * 2000
    ex = decouper(gros)
    assert len(ex) == 20000
    assert all(gros[e.char_start:e.char_end] == e.text for e in ex[:: 997])


def test_identifiant_passage():
    assert identifiant(123) == "P-000123"


def test_sha256():
    assert sha256(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_simhash_reformulation_proche_texte_different_loin():
    base = " ".join(f"mot{i}" for i in range(400))
    proche = base.replace("mot200", "MOT200 modifié", 1)
    autre = " ".join(f"terme{random.Random(1).randint(0, 10**6)}{i}" for i in range(400))
    assert distance(simhash(base), simhash(proche)) <= 3
    assert distance(simhash(base), simhash(autre)) > 10


def test_simhash_ignore_casse_et_accents():
    assert simhash("Été à Genève, très chaud.") == simhash("ete a geneve tres chaud")


@pytest.mark.parametrize("h", [0, 1, (1 << 63) - 1, 1 << 63, (1 << 64) - 1])
def test_simhash_bigint_signe(h):
    s = signe(h)
    assert -(1 << 63) <= s < (1 << 63)
    assert non_signe(s) == h


AUJ = date(2026, 11, 19)


def test_dates_jsonld_prioritaire():
    html = """<html><head><meta property="article:published_time" content="2020-01-01">
    <script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","datePublished":"2024-03-05T10:00:00+01:00",
    "dateModified":"2024-03-06"}]}</script></head></html>"""
    pub, mod = dates.trouver(html, {}, aujourd_hui=AUJ)
    assert (pub.valeur, pub.origine) == (date(2024, 3, 5), "jsonld:datePublished")
    assert (mod.valeur, mod.origine) == (date(2024, 3, 6), "jsonld:dateModified")


def test_dates_meta_et_citation():
    html = '<meta name="citation_publication_date" content="2019/07/12"><meta property="og:updated_time" content="2021-02-03T00:00:00Z">'
    pub, mod = dates.trouver(html, {}, aujourd_hui=AUJ)
    assert pub.valeur == date(2019, 7, 12) and pub.origine == "meta:citation_publication_date"
    assert mod.valeur == date(2021, 2, 3)


def test_last_modified_genere_ignore():
    h = {"date": "Thu, 19 Nov 2026 10:00:00 GMT", "last-modified": "Thu, 19 Nov 2026 10:00:00 GMT"}
    assert dates.trouver("<p>x</p>", h, aujourd_hui=AUJ) == (None, None)
    h["last-modified"] = "Mon, 02 Mar 2026 08:00:00 GMT"
    assert dates.trouver("<p>x</p>", h, aujourd_hui=AUJ)[1].origine == "entete:last-modified"


def test_date_future_ou_absurde_rejetee():
    assert dates.lire_date("2031-01-01", AUJ) is None
    assert dates.lire_date("1850-01-01", AUJ) is None
    assert dates.lire_date("pas une date", AUJ) is None
    assert dates.lire_date("12.07.2019", AUJ) == date(2019, 7, 12)


def test_dates_repli_jina_puis_moteur():
    pub, _ = dates.trouver(None, {}, date_jina=None, date_moteur="2018-05-01", moteur="openalex", aujourd_hui=AUJ)
    assert pub.origine == "moteur:openalex"
    pub, _ = dates.trouver("<p></p>", {}, date_jina="2022-02-02", date_moteur="2018-05-01", aujourd_hui=AUJ)
    assert pub.origine == "jina:publishedTime"
