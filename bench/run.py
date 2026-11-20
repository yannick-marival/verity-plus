"""python -m bench.run --phase N : benchmark de la phase N (phase 1 : bench/phase1.py).

Phase 0 — critère du plan : « 100 % des fournisseurs répondent et gitleaks ne
trouve aucun secret ». Aucun appel payant : doctor ne lance que des sondes
gratuites.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from verity import config, doctor

RACINE = config.RACINE


def gitleaks(sans_git: bool) -> dict:
    binaire = shutil.which("gitleaks")
    if binaire is None:
        return {"execute": False, "fuites": None, "detail": "gitleaks absent"}
    with tempfile.TemporaryDirectory() as t:
        rapport = Path(t) / "r.json"
        cmd = [binaire, "detect", "-s", str(RACINE), "-c", str(RACINE / ".gitleaks.toml"),
               "--no-banner", "--redact", "--exit-code", "1",
               "--report-format", "json", "--report-path", str(rapport)]
        if sans_git:
            cmd.append("--no-git")
        r = subprocess.run(cmd, capture_output=True, text=True)
        fuites = json.loads(rapport.read_text() or "[]") if rapport.exists() else None
    if r.returncode not in (0, 1) or fuites is None:
        return {"execute": False, "fuites": None, "detail": r.stderr.strip()[-300:]}
    return {"execute": True, "fuites": len(fuites),
            "fichiers": sorted({f.get("File", "") for f in fuites})}


def pytest_resultats() -> dict:
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                       cwd=RACINE, capture_output=True, text=True)
    derniere = (r.stdout.strip().splitlines() or [""])[-1]
    return {"code": r.returncode, "resume": derniere}


def phase0(quota_gratuit: bool) -> dict:
    rapport = doctor.diagnostiquer(config.charger(), quota_gratuit=quota_gratuit)
    gl_hist, gl_arbre = gitleaks(False), gitleaks(True)
    tests = pytest_resultats()
    d = rapport.en_dict()
    n_ok, n = d["exiges_repondent"], d["exiges_total"]
    fuites = (gl_hist["fuites"] or 0) + (gl_arbre["fuites"] or 0)
    gl_ok = gl_hist["execute"] and gl_arbre["execute"] and fuites == 0
    return {
        "phase": 0,
        "fournisseurs_repondent": f"{n_ok}/{n}",
        "fournisseurs_pct": round(100 * n_ok / n, 1) if n else 0.0,
        "fournisseurs_ko": {r["fournisseur"]: r["etat"] for r in d["fournisseurs"] if r["exige"] and not r["repond"]},
        "routes_zdr_autorisees": f'{sum(r["etat"] == "autorisee" for r in d["routes_zdr"])}/{len(d["routes_zdr"])}',
        "gitleaks_historique": gl_hist,
        "gitleaks_arbre": gl_arbre,
        "pytest": tests,
        "critere_fournisseurs": n_ok == n and n > 0,
        "critere_gitleaks": gl_ok,
        "verdict": "VALIDÉE" if (n_ok == n and n > 0 and gl_ok and tests["code"] == 0) else "NON VALIDÉE",
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m bench.run")
    p.add_argument("--phase", type=int, required=True)
    p.add_argument("--sans-quota-gratuit", action="store_true")
    a = p.parse_args(argv)
    if a.phase == 0:
        res = phase0(not a.sans_quota_gratuit)
    elif a.phase == 1:
        from bench import phase1
        res = phase1.phase1(pytest_resultats)
        sortie = RACINE / "bench" / "resultats" / "phase1.json"
        sortie.parent.mkdir(exist_ok=True)
        sortie.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        print(f"phase {a.phase} : benchmark pas encore construit", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["verdict"] == "VALIDÉE" else 1


if __name__ == "__main__":
    sys.exit(main())
