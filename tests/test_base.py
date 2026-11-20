"""Schéma, journal d'audit chaîné et garde de la base de test (base de test Neon)."""

from __future__ import annotations

import psycopg
import pytest

from verity import db
from verity.securite import journal

TABLES = {
    "investigations", "sources", "passages", "agent_runs", "claims", "claim_evidence", "verdicts",
    "refusals", "search_queries", "search_hits", "coverage", "captures", "timestamps", "audit_log",
    "human_checks", "quota_usage", "data_requests", "bench_cases", "bench_results",
}


def _inv(cx, **kw) -> str:
    cols = {"question": "q", "level": 1, "mode": "public", **kw}
    r = cx.execute(f"insert into investigations ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))}) "
                   "returning id", list(cols.values())).fetchone()
    return r[0]


def test_dix_neuf_tables_deux_vues(base):
    t = {r[0] for r in base.execute("select table_name from information_schema.tables "
                                    "where table_schema = current_schema() and table_type = 'BASE TABLE'")}
    v = {r[0] for r in base.execute("select table_name from information_schema.views "
                                    "where table_schema = current_schema()")}
    assert t == TABLES and v == {"registre_traitements", "depenses_mois"}


def test_preparer_est_idempotent(base):
    assert db.preparer(base) is False


def test_personne_sans_finalite_refusee(base):
    with pytest.raises(psycopg.errors.CheckViolation):
        _inv(base, subject_is_person=True, mode="confidentiel")
    base.rollback()


def test_capture_texte_admise_et_type_inconnu_refuse(base):
    inv = _inv(base)
    sid = base.execute("insert into sources (investigation_id, url, domain, source_type, sha256, simhash, r2_key) "
                       "values (%s, 'https://e.org', 'e.org', 'autre', %s, 0, 'k') returning id",
                       (inv, "0" * 64)).fetchone()[0]
    base.execute("insert into captures (source_id, kind, location, tool) values (%s, 'texte', 'k', 't')", (sid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        base.execute("insert into captures (source_id, kind, location, tool) values (%s, 'video', 'k', 't')", (sid,))
    base.rollback()


def test_purge_en_cascade(base):
    inv = _inv(base)
    sid = base.execute("insert into sources (investigation_id, url, domain, source_type, sha256, simhash, r2_key) "
                       "values (%s, 'https://e.org', 'e.org', 'autre', %s, 0, 'k') returning id",
                       (inv, "1" * 64)).fetchone()[0]
    base.execute("insert into passages (source_id, ordinal, text, char_start, char_end) values (%s, 1, 'x', 0, 1)", (sid,))
    base.execute("delete from investigations where id = %s", (inv,))
    assert base.execute("select count(*) from passages").fetchone()[0] == 0
    base.rollback()


def test_chaine_verifiee_hors_base(base):
    for i in range(5):
        journal.ajouter(base, "test", "action", object_type="t", object_id=i,
                        detail={"n": i, "sha256": "a" * 64, "ok": True, "rien": None})
    base.commit()
    v = journal.verifier(base)
    assert v.ok and v.lignes == 5, v


@pytest.mark.parametrize("sql", ["update audit_log set actor = 'x'", "delete from audit_log", "truncate audit_log"])
def test_journal_en_ajout_seul(base, sql):
    journal.ajouter(base, "test", "action")
    base.commit()
    with pytest.raises(psycopg.errors.RaiseException, match="ajout seul"):
        base.execute(sql)
    base.rollback()


def test_alteration_detectee(base):
    for i in range(3):
        journal.ajouter(base, "test", "action", object_id=i, detail={"n": i})
    base.commit()
    # Contournement par le propriétaire de la base : la vérification hors base le voit.
    base.execute("alter table audit_log disable trigger audit_no_change")
    base.execute("""update audit_log set detail = '{"n": 9}' where seq = 2""")
    base.execute("alter table audit_log enable trigger audit_no_change")
    base.commit()
    v = journal.verifier(base)
    assert not v.ok and v.premiere_rupture == 2


@pytest.mark.parametrize("detail", [{"url": "https://example.org/page"}, {"note": "texte libre ici"},
                                    {"mail": "a@b.ch"}, {"liste": [1, 2]}, {"Cle": 1}])
def test_detail_sans_contenu(detail):
    with pytest.raises(journal.DetailInterdit):
        journal.valider_detail(detail)


# Garde de la base de test (les tests refusent de démarrer : voir conftest.py).

URL_A = "postgresql://u:" + "x" * 8 + "@ep-cool-a1.eu-central-1.aws.neon.tech/neondb?sslmode=require"
URL_A_POOL = "postgresql://u:" + "y" * 8 + "@ep-cool-a1-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require"
URL_B = "postgresql://u:" + "x" * 8 + "@ep-test-b2.eu-central-1.aws.neon.tech/neondb?sslmode=require"


@pytest.mark.parametrize("env,ok", [
    ({"NEON_DATABASE_URL": URL_A}, False),
    ({"NEON_DATABASE_URL": URL_A, "NEON_TEST_DATABASE_URL": "  "}, False),
    ({"NEON_DATABASE_URL": URL_A, "NEON_TEST_DATABASE_URL": URL_A}, False),
    ({"NEON_DATABASE_URL": URL_A, "NEON_TEST_DATABASE_URL": URL_A_POOL}, False),
    ({"NEON_DATABASE_URL": URL_A, "NEON_TEST_DATABASE_URL": URL_B}, True),
    ({"NEON_TEST_DATABASE_URL": URL_B}, True),
])
def test_garde_base_de_test(env, ok):
    if ok:
        assert db.url_base_de_test(env) == env["NEON_TEST_DATABASE_URL"]
    else:
        with pytest.raises(db.BaseIntrouvable) as e:
            db.url_base_de_test(env)
        assert "x" * 8 not in str(e.value) and "neon.tech" not in str(e.value)


def test_pytest_refuse_de_demarrer(tmp_path):
    import os
    import subprocess
    import sys
    from verity.config import RACINE
    env = {k: v for k, v in os.environ.items() if k != "NEON_TEST_DATABASE_URL"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_config.py"],
                       cwd=RACINE, env=env, capture_output=True, text=True)
    assert r.returncode == 4 and "NEON_TEST_DATABASE_URL est vide" in r.stdout + r.stderr
    env["NEON_TEST_DATABASE_URL"] = env["NEON_DATABASE_URL"] = URL_A
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_config.py"],
                       cwd=RACINE, env=env, capture_output=True, text=True)
    assert r.returncode == 4 and "même base" in r.stdout + r.stderr


def test_connexion_en_autocommit(base):
    assert base.autocommit


def test_donnees_relues_par_une_seconde_connexion(base):
    """Ce qu'écrit la collecte survit à la fermeture et se relit ailleurs."""
    from verity.collecte.pipeline import creer_enquete
    schema = base.execute("select current_schema()").fetchone()[0]
    inv = creer_enquete(base, "question relue", actor="test")
    # Une seconde connexion ne voit que ce qui est validé.
    autre = db.connecter(db.url_base_de_test(), schema)
    try:
        assert db.schema_present(autre)
        assert autre.execute("select question from investigations where id = %s", (inv,)).fetchone() == ("question relue",)
        assert autre.execute("select count(*) from audit_log where investigation_id = %s", (inv,)).fetchone()[0] == 1
        assert journal.verifier(autre).ok
    finally:
        autre.close()
