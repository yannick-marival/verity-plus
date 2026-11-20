"""Connexion Postgres (Neon) et application du schéma db/schema.sql.

Aucune chaîne de connexion n'apparaît dans un message d'erreur (règle 21).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

import psycopg
from psycopg.conninfo import conninfo_to_dict

from verity.config import RACINE

CHEMIN_SCHEMA = RACINE / "db" / "schema.sql"
_SCHEMA_SQL = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class BaseIntrouvable(RuntimeError):
    pass


def url_depuis_env(nom: str = "NEON_DATABASE_URL", env: Mapping[str, str] = os.environ) -> str:
    v = (env.get(nom) or "").strip()
    if not v:
        raise BaseIntrouvable(f"{nom} est vide")
    return v


def identite(url: str) -> tuple[str, str, str]:
    """(hôte, port, base) normalisés : désigne une base, sans aucun secret.

    Chez Neon, « ep-x-pooler.region… » et « ep-x.region… » sont le même point
    d'accès : le suffixe -pooler est retiré.
    """
    d = conninfo_to_dict(url)
    hote = (d.get("host") or "localhost").lower().rstrip(".")
    premier, _, reste = hote.partition(".")
    hote = premier.removesuffix("-pooler") + ("." + reste if reste else "")
    return hote, str(d.get("port") or 5432), d.get("dbname") or d.get("user") or ""


def connecter(url: str, schema: str | None = None) -> psycopg.Connection:
    """Connexion en autocommit : chaque `with cx.transaction()` est une vraie
    transaction, validée à sa sortie. Sans autocommit, le premier `select` ouvre
    une transaction implicite, les blocs suivants ne sont plus que des points de
    sauvegarde et tout est annulé à la fermeture (phase 1, 20.11.2026)."""
    try:
        cx = psycopg.connect(url, connect_timeout=15, autocommit=True)
    except psycopg.Error as e:
        raise BaseIntrouvable(f"connexion refusée : {type(e).__name__}") from None
    if schema is not None:
        if not _SCHEMA_SQL.match(schema):
            raise ValueError("nom de schéma invalide")
        cx.execute(f"set search_path to {schema}")
    return cx


def schema_present(cx: psycopg.Connection) -> bool:
    r = cx.execute(
        "select 1 from information_schema.tables "
        "where table_schema = current_schema() and table_name = 'investigations'"
    ).fetchone()
    return r is not None


def preparer(cx: psycopg.Connection) -> bool:
    """Applique db/schema.sql si la base est vide. Renvoie True s'il a été appliqué."""
    if schema_present(cx):
        return False
    with cx.transaction():
        cx.execute(CHEMIN_SCHEMA.read_text(encoding="utf-8"))
    return True


def url_base_de_test(env: Mapping[str, str] = os.environ) -> str:
    """URL de la base de test, ou refus si elle est vide ou désigne la base principale.

    Les messages ne citent aucune valeur (règle 21).
    """
    test = (env.get("NEON_TEST_DATABASE_URL") or "").strip()
    if not test:
        raise BaseIntrouvable("NEON_TEST_DATABASE_URL est vide : les tests ne démarrent pas")
    principale = (env.get("NEON_DATABASE_URL") or "").strip()
    try:
        id_test = identite(test)
        id_principale = identite(principale) if principale else None
    except psycopg.ProgrammingError:
        raise BaseIntrouvable("NEON_TEST_DATABASE_URL ou NEON_DATABASE_URL est mal formée") from None
    if principale and (test == principale or id_test == id_principale):
        raise BaseIntrouvable(
            "NEON_TEST_DATABASE_URL désigne la même base que NEON_DATABASE_URL : les tests ne démarrent pas")
    return test
