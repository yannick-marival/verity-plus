"""Purge d'une enquête : objets R2 puis lignes en base (cascade).

Ordre voulu : R2 d'abord. Si un effacement R2 échoue, la base garde l'enquête et
la purge peut être relancée ; l'inverse laisserait des octets sans propriétaire.
La purge vérifie ensuite que les préfixes R2 de l'enquête sont vides.
audit_log n'a pas de clé étrangère : la trace de la purge survit.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import psycopg

from verity.collecte import r2 as r2mod
from verity.securite import journal


class PurgeIncomplete(RuntimeError):
    pass


@dataclass
class BilanPurge:
    investigation_id: UUID
    objets_r2: int
    sources: int


def purger(cx: psycopg.Connection, r2: r2mod.R2, investigation_id: UUID | str,
           actor: str = "purge") -> BilanPurge:
    inv = UUID(str(investigation_id))
    supprimes = 0
    for prefixe in r2mod.prefixes_enquete(inv):
        for k in r2.lister(prefixe):
            r2.supprimer(k)
            supprimes += 1
    restants = sum(len(r2.lister(p)) for p in r2mod.prefixes_enquete(inv))
    if restants:
        raise PurgeIncomplete(f"{restants} objet(s) R2 encore présents")
    with cx.transaction():
        n = cx.execute("select count(*) from sources where investigation_id = %s", (inv,)).fetchone()[0]
        cx.execute("delete from investigations where id = %s", (inv,))
        journal.ajouter(cx, actor, "enquete_purgee", investigation_id=inv, object_type="investigation",
                        object_id=str(inv), detail={"objets_r2": supprimes, "sources": n})
    return BilanPurge(inv, supprimes, n)
