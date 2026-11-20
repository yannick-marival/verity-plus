"""Découpage d'un texte en extraits d'une à trois phrases, avec leur position exacte.

Invariant (vérifié par les tests et le benchmark) : pour chaque extrait,
texte[char_start:char_end] == extrait.text. Un extrait ne franchit jamais un
paragraphe (ligne vide) ni une ligne de titre.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PHRASES_MAX = 3
LONGUEUR_CIBLE = 500   # caractères : on ferme l'extrait au-delà
LETTRES_MIN = 3        # un morceau sans au moins 3 lettres (« --- », « | | ») n'est pas un extrait

ABREVIATIONS = {
    "m", "mm", "mme", "mmes", "mlle", "dr", "pr", "prof", "me", "st", "ste", "art", "al", "ch", "cf",
    "p", "pp", "vol", "no", "nr", "n°", "env", "etc", "ca", "vs", "mr", "mrs", "ms", "jr", "sr", "inc",
    "ltd", "co", "corp", "fig", "eq", "ed", "eds", "e.g", "i.e", "u.s", "z.b", "bzw", "usw", "ggf",
    "abs", "lit", "ziff", "sig", "dott", "sig.ra", "jan", "feb", "fév", "mar", "apr", "avr", "jun",
    "jul", "juil", "aug", "sep", "sept", "oct", "nov", "dec", "déc",
}

# Fin de phrase : . ! ? … suivis d'espaces (fermant éventuel avant).
_FIN = re.compile(r"[.!?…]+[\"'»”)\]]*(?=\s)")
_STRUCTURE = re.compile(r"\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s|\|)")
_TITRE = re.compile(r"\s*(#{1,6}\s|\|)")
_SUITE = re.compile(r"\s+[\"'«“(\[]?(\w+)")
MOIS = {"januar", "jänner", "februar", "märz", "april", "mai", "juni", "juli", "august", "september",
        "oktober", "november", "dezember", "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
        "luglio", "agosto", "settembre", "ottobre", "dicembre"}
_LETTRE = re.compile(r"[^\W\d_]", re.UNICODE)


@dataclass(frozen=True)
class Extrait:
    ordinal: int
    text: str
    char_start: int
    char_end: int


def _blocs(texte: str) -> list[tuple[int, int]]:
    """Paragraphes et lignes structurées (titres, listes, tableaux), en positions."""
    lignes: list[tuple[int, int]] = []
    pos = 0
    for ligne in texte.split("\n"):
        lignes.append((pos, pos + len(ligne)))
        pos += len(ligne) + 1
    blocs: list[tuple[int, int]] = []
    debut = lignes[0][0]
    for (a, b), (c, d) in zip(lignes, lignes[1:]):
        courante, suivante = texte[a:b], texte[c:d]
        if (not courante.strip() or not suivante.strip()
                or _STRUCTURE.match(suivante) or _TITRE.match(courante)):
            blocs.append((debut, b))
            debut = c
    blocs.append((debut, lignes[-1][1]))
    return blocs


def _phrases(texte: str, debut: int, fin: int) -> list[tuple[int, int]]:
    res: list[tuple[int, int]] = []
    s = debut
    for m in _FIN.finditer(texte, debut, fin):
        mot = re.search(r"([\w.°]+)[.!?…]*[\"'»”)\]]*$", texte[max(s, m.end() - 40):m.end()])
        if m.group(0).startswith(".") and len(m.group(0)) == 1 and mot:
            base = mot.group(1).rstrip(".").lower()
            suite = _SUITE.match(texte, m.end())
            mot_suivant = suite.group(1) if suite else ""
            if base in ABREVIATIONS or (len(base) == 1 and base.isalpha()):
                continue  # « M. », « art. », « J. Dupont »
            if base.isdigit() and len(base) <= 2 and (mot_suivant[:1].islower() or mot_suivant.lower() in MOIS):
                continue  # « am 1. Juni », « le 3. alinéa »
        res.append((s, m.end()))
        s = m.end()
    res.append((s, fin))
    return res


def _rogner(texte: str, a: int, b: int) -> tuple[int, int]:
    while a < b and texte[a].isspace():
        a += 1
    while b > a and texte[b - 1].isspace():
        b -= 1
    return a, b


def decouper(texte: str) -> list[Extrait]:
    extraits: list[Extrait] = []

    def fermer(a: int, b: int) -> None:
        a, b = _rogner(texte, a, b)
        if b > a and len(_LETTRE.findall(texte[a:b])) >= LETTRES_MIN:
            extraits.append(Extrait(len(extraits) + 1, texte[a:b], a, b))

    for bd, bf in _blocs(texte):
        groupe: list[tuple[int, int]] = []
        for p in _phrases(texte, bd, bf):
            pa, pb = _rogner(texte, *p)
            if pb <= pa:
                continue
            groupe.append((pa, pb))
            if len(groupe) >= PHRASES_MAX or groupe[-1][1] - groupe[0][0] >= LONGUEUR_CIBLE:
                fermer(groupe[0][0], groupe[-1][1])
                groupe = []
        if groupe:
            fermer(groupe[0][0], groupe[-1][1])
    return extraits


def identifiant(passage_id: int) -> str:
    return f"P-{passage_id:06d}"
