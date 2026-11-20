"""Journal d'audit chaîné (règle 13).

La base calcule la chaîne (déclencheur audit_chain) ; ce module la revérifie hors
de la base, en Python, ligne par ligne. Le détail ne contient que des
identifiants, des codes et des empreintes : tout le reste est refusé avant
l'insertion.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import timezone
from typing import Any
from uuid import UUID

import psycopg

# Identifiant, code ou empreinte : ni espace, ni barre oblique, ni « @ ».
# Une URL, une phrase ou une adresse e-mail ne passent donc pas.
_JETON = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
_CLE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


class DetailInterdit(ValueError):
    pass


def valider_detail(detail: dict[str, Any]) -> dict[str, Any]:
    for k, v in detail.items():
        if not _CLE.match(k):
            raise DetailInterdit(f"clé de détail invalide : {k!r}")
        if v is None or isinstance(v, bool) or isinstance(v, int):
            continue
        if isinstance(v, str) and _JETON.match(v):
            continue
        raise DetailInterdit(f"{k} : seuls des identifiants, codes et empreintes sont admis")
    return detail


def ajouter(
    cx: psycopg.Connection,
    actor: str,
    action: str,
    *,
    investigation_id: UUID | str | None = None,
    object_type: str | None = None,
    object_id: str | int | None = None,
    detail: dict[str, Any] | None = None,
) -> int:
    """Ajoute une ligne et renvoie son numéro. Ne valide pas la transaction."""
    for nom, v in (("actor", actor), ("action", action), ("object_type", object_type)):
        if v is not None and not _JETON.match(v):
            raise DetailInterdit(f"{nom} invalide")
    oid = None if object_id is None else str(object_id)
    if oid is not None and not _JETON.match(oid):
        raise DetailInterdit("object_id invalide")
    d = valider_detail(dict(detail or {}))
    r = cx.execute(
        "insert into audit_log (actor, action, investigation_id, object_type, object_id, detail) "
        "values (%s, %s, %s, %s, %s, %s::jsonb) returning seq",
        (actor, action, investigation_id, object_type, oid, json.dumps(d, sort_keys=True)),
    ).fetchone()
    return r[0]


@dataclass
class Verification:
    ok: bool
    lignes: int
    premiere_rupture: int | None
    raison: str

    def en_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "lignes": self.lignes, "premiere_rupture": self.premiere_rupture,
                "raison": self.raison}


def empreinte(prev_hash: str | None, seq: int, at, actor: str, action: str,
              investigation_id, object_type, object_id, detail_texte: str) -> str:
    """Même calcul que le déclencheur audit_chain (db/schema.sql)."""
    horodatage = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    champs = [prev_hash or "", str(seq), horodatage, actor, action,
              "" if investigation_id is None else str(investigation_id),
              object_type or "", object_id or "", detail_texte]
    return hashlib.sha256("|".join(champs).encode("utf-8")).hexdigest()


def verifier(cx: psycopg.Connection) -> Verification:
    """Recalcule toute la chaîne hors de la base : numéros contigus, liens et empreintes."""
    cur = cx.execute(
        "select seq, at, actor, action, investigation_id, object_type, object_id, "
        "detail::text, prev_hash, hash from audit_log order by seq"
    )
    precedent: str | None = None
    attendu = 1
    n = 0
    for seq, at, actor, action, inv, otype, oid, detail, prev, h in cur:
        n += 1
        if seq != attendu:
            return Verification(False, n, seq, f"numéro {seq} au lieu de {attendu}")
        if (prev or None) != precedent:
            return Verification(False, n, seq, "lien rompu avec la ligne précédente")
        if empreinte(prev, seq, at, actor, action, inv, otype, oid, detail) != h:
            return Verification(False, n, seq, "empreinte recalculée différente")
        precedent, attendu = h, attendu + 1
    return Verification(True, n, None, "chaîne intacte" if n else "journal vide")
