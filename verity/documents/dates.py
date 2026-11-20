"""Dates de publication et de modification d'une capture.

Ordre de recherche, du plus fiable au moins fiable :
  JSON-LD (datePublished, dateModified) > balises meta (article:*, citation_*,
  DC, itemprop…) > balise <time datetime> > date renvoyée par Jina > métadonnée
  du moteur (OpenAlex) > en-tête Last-Modified (modification seulement).
Un Last-Modified égal, à la minute près, à l'en-tête Date est ignoré : c'est
l'heure de génération de la page, pas sa date de modification.
Une date future ou antérieure à 1900 est rejetée. Chaque date garde son origine.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

META_PUBLICATION = (
    "article:published_time", "og:published_time", "datepublished", "citation_publication_date",
    "citation_online_date", "citation_date", "dc.date.issued", "dcterms.issued", "dc.date",
    "dcterms.created", "dc.date.created", "date", "pubdate", "publishdate", "publish-date",
    "publication_date", "sailthru.date", "parsely-pub-date", "article.published", "release_date",
)
META_MODIFICATION = (
    "article:modified_time", "og:updated_time", "datemodified", "dcterms.modified",
    "dc.date.modified", "last-modified", "lastmod", "article.updated", "revised",
)

_ISO = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_COMPACT = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})\b")
_ANNEE_MOIS = re.compile(r"^\s*(\d{4})[-/](\d{1,2})\s*$")
_EUROPE = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\b")


@dataclass
class DateTrouvee:
    valeur: date
    origine: str


def lire_date(texte: str | None, aujourd_hui: date | None = None) -> date | None:
    if not texte or not isinstance(texte, str):
        return None
    t = texte.strip()
    d: date | None = None
    for motif, ordre in ((_ISO, "amj"), (_COMPACT, "amj"), (_EUROPE, "jma")):
        m = motif.match(t)
        if m:
            a, b, c = (int(x) for x in m.groups())
            try:
                d = date(a, b, c) if ordre == "amj" else date(c, b, a)
            except ValueError:
                d = None
            break
    if d is None and (m := _ANNEE_MOIS.match(t)):
        try:
            d = date(int(m.group(1)), int(m.group(2)), 1)
        except ValueError:
            d = None
    if d is None:
        try:
            d = parsedate_to_datetime(t).date()
        except (TypeError, ValueError, IndexError):
            d = None
    borne = (aujourd_hui or datetime.now(timezone.utc).date()) + timedelta(days=1)
    if d is None or d.year < 1900 or d > borne:
        return None
    return d


class _Meta(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.time: list[str] = []
        self.jsonld: list[str] = []
        self._dans_jsonld = False
        self._tampon: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            nom = (a.get("property") or a.get("name") or a.get("itemprop") or a.get("http-equiv") or "").lower()
            if nom and a.get("content") and nom not in self.meta:
                self.meta[nom] = a["content"]
        elif tag == "time" and a.get("datetime"):
            self.time.append(a["datetime"])
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._dans_jsonld, self._tampon = True, []

    def handle_data(self, data):
        if self._dans_jsonld:
            self._tampon.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._dans_jsonld:
            self.jsonld.append("".join(self._tampon))
            self._dans_jsonld = False


def _parcourir_jsonld(objet, cle: str):
    if isinstance(objet, dict):
        if cle in objet and isinstance(objet[cle], str):
            yield objet[cle]
        for v in objet.values():
            yield from _parcourir_jsonld(v, cle)
    elif isinstance(objet, list):
        for v in objet:
            yield from _parcourir_jsonld(v, cle)


def analyser_html(html: str) -> _Meta:
    p = _Meta()
    try:
        p.feed(html[:2_000_000])
        p.close()
    except Exception:  # HTML cassé : on garde ce qui a été lu
        pass
    return p


def _depuis_html(p: _Meta, cle_jsonld: str, metas: tuple[str, ...], aujourd_hui) -> DateTrouvee | None:
    for bloc in p.jsonld:
        try:
            objet = json.loads(bloc)
        except ValueError:
            continue
        for v in _parcourir_jsonld(objet, cle_jsonld):
            if d := lire_date(v, aujourd_hui):
                return DateTrouvee(d, f"jsonld:{cle_jsonld}")
    for nom in metas:
        if d := lire_date(p.meta.get(nom), aujourd_hui):
            return DateTrouvee(d, f"meta:{nom}")
    return None


def trouver(html: str | None, entetes: dict[str, str], *, date_jina: str | None = None,
            date_moteur: str | None = None, moteur: str | None = None,
            aujourd_hui: date | None = None) -> tuple[DateTrouvee | None, DateTrouvee | None]:
    """(publication, modification)."""
    pub = mod = None
    if html:
        p = analyser_html(html)
        pub = _depuis_html(p, "datePublished", META_PUBLICATION, aujourd_hui)
        if pub is None:
            for t in p.time:
                if d := lire_date(t, aujourd_hui):
                    pub = DateTrouvee(d, "html:time")
                    break
        mod = _depuis_html(p, "dateModified", META_MODIFICATION, aujourd_hui)
    if pub is None and (d := lire_date(date_jina, aujourd_hui)):
        pub = DateTrouvee(d, "jina:publishedTime")
    if pub is None and (d := lire_date(date_moteur, aujourd_hui)):
        pub = DateTrouvee(d, f"moteur:{moteur or 'inconnu'}")
    if mod is None and entetes.get("last-modified"):
        try:
            lm = parsedate_to_datetime(entetes["last-modified"])
            genere = entetes.get("date") and abs((parsedate_to_datetime(entetes["date"]) - lm).total_seconds()) < 60
        except (TypeError, ValueError, IndexError):
            lm, genere = None, True
        if lm is not None and not genere and (d := lire_date(lm.strftime("%Y-%m-%d"), aujourd_hui)):
            mod = DateTrouvee(d, "entete:last-modified")
    return pub, mod
