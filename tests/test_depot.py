"""Hygiène du dépôt : gitleaks, pre-commit, devcontainer (règle 7)."""

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from verity import config

RACINE = config.RACINE
GITLEAKS = shutil.which("gitleaks")


def test_gitleaks_applique_les_regles_par_defaut():
    t = tomllib.loads((RACINE / ".gitleaks.toml").read_text(encoding="utf-8"))
    assert t["extend"]["useDefault"] is True


def test_precommit_lance_gitleaks():
    c = yaml.safe_load((RACINE / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [h for r in c["repos"] if "gitleaks" in r["repo"] for h in r["hooks"]]
    assert any(h["id"] == "gitleaks" for h in hooks)
    assert all("--config=.gitleaks.toml" in h.get("args", []) for h in hooks)


def test_devcontainer_python_312_et_secrets():
    d = json.loads((RACINE / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8"))
    assert "3.12" in d["image"]
    declares = set(d["secrets"])
    attendus = {s for f in config.charger().fournisseurs.values() for s in f.secrets}
    attendus.add("NEON_TEST_DATABASE_URL")   # base de test, hors fournisseurs (garde dans conftest.py)
    assert declares == attendus


def _git(depot: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(depot), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   check=True, capture_output=True)


@pytest.mark.skipif(GITLEAKS is None, reason="gitleaks absent")
def test_gitleaks_bloque_un_secret(tmp_path):
    """Un faux jeton GitHub, assemblé à l'exécution, doit être détecté avec la config du dépôt."""
    _git(tmp_path, "init", "-q")
    jeton = "ghp_" + "8fK2mN4pQ7rT1vW3xY5zA9bC6dE0gH2jL4nP"[:36]
    (tmp_path / "fuite.py").write_text(f'TOKEN = "{jeton}"\n', encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "fuite")
    r = subprocess.run([GITLEAKS, "detect", "-s", str(tmp_path), "-c", str(RACINE / ".gitleaks.toml"),
                        "--no-banner", "--redact", "--exit-code", "1"], capture_output=True, text=True)
    assert r.returncode == 1, r.stderr


@pytest.mark.skipif(GITLEAKS is None, reason="gitleaks absent")
def test_depot_sans_secret():
    """Historique git et arbre de travail (fichiers non suivis compris, .venv exclu)."""
    for extra in ([], ["--no-git"]):
        r = subprocess.run([GITLEAKS, "detect", "-s", str(RACINE), "-c", str(RACINE / ".gitleaks.toml"),
                            "--no-banner", "--redact", "--exit-code", "1", *extra], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
