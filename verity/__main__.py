"""Point d'entrée : python -m verity <commande>.

Phase 0 : doctor. Phase 1 : audit verifier. Les autres commandes de CLAUDE.md
arrivent avec leur phase.
"""

from __future__ import annotations

import argparse
import json
import sys

from pydantic import ValidationError

from verity import config, doctor


def _doctor(args: argparse.Namespace) -> int:
    try:
        cfg = config.charger()
    except (ValidationError, OSError) as e:
        print(f"config/modeles.yaml invalide :\n{e}", file=sys.stderr)
        return 2
    rapport = doctor.diagnostiquer(cfg, quota_gratuit=not args.sans_quota_gratuit)
    if args.json:
        print(json.dumps(rapport.en_dict(), ensure_ascii=False, indent=2))
    else:
        print(doctor.afficher(rapport))
    return 0 if rapport.phase0_ok else 1


def _audit_verifier(args: argparse.Namespace) -> int:
    from verity import db
    from verity.securite import journal
    try:
        cx = db.connecter(db.url_depuis_env())
    except db.BaseIntrouvable as e:
        print(f"base inaccessible : {e}", file=sys.stderr)
        return 2
    with cx:
        if not db.schema_present(cx):
            print("schéma absent : la base n'a encore reçu aucune collecte", file=sys.stderr)
            return 2
        v = journal.verifier(cx)
    print(json.dumps(v.en_dict(), ensure_ascii=False, indent=2) if args.json
          else f"audit_log : {v.lignes} ligne(s), {v.raison}"
          + (f" (rupture à la ligne {v.premiere_rupture})" if v.premiere_rupture else ""))
    return 0 if v.ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m verity", description="VERITY+")
    sous = p.add_subparsers(dest="commande", required=True)
    d = sous.add_parser("doctor", help="teste les clés, les quotas et les routes ZDR")
    d.add_argument("--json", action="store_true", help="sortie JSON (benchmark)")
    d.add_argument(
        "--sans-quota-gratuit",
        action="store_true",
        help="n'exécute pas les sondes qui consomment une part d'offre gratuite (Exa, Jina, OpenAlex)",
    )
    d.set_defaults(fn=_doctor)
    a = sous.add_parser("audit", help="journal d'audit chaîné")
    asous = a.add_subparsers(dest="sous_commande", required=True)
    av = asous.add_parser("verifier", help="revérifie la chaîne du journal hors de la base")
    av.add_argument("--json", action="store_true")
    av.set_defaults(fn=_audit_verifier)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
