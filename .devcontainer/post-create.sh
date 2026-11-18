#!/usr/bin/env bash
# Installation du Codespace VERITY+ : venv, dépendances, gitleaks vérifié, hook pre-commit.
set -euo pipefail

GITLEAKS_VERSION=8.24.2
# Empreintes publiées par gitleaks (gitleaks_8.24.2_checksums.txt)
declare -A GITLEAKS_SHA256=(
  [x64]=fa0500f6b7e41d28791ebc680f5dd9899cd42b58629218a5f041efa899151a8e
  [arm64]=574a6d52573c61173add7ddb5e3cc68c0e82cb0735818a1eeb9a0a2de1643fbc
)

# --clear : un venv hérité d'une image précédente peut pointer vers un interpréteur disparu.
python3.12 -m venv --clear .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"

case "$(uname -m)" in
  x86_64) arch=x64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "architecture non prise en charge : $(uname -m)" >&2; exit 1 ;;
esac
tmp="$(mktemp -d)"
archive="gitleaks_${GITLEAKS_VERSION}_linux_${arch}.tar.gz"
curl -fsSL -o "$tmp/$archive" \
  "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${archive}"
echo "${GITLEAKS_SHA256[$arch]}  $tmp/$archive" | sha256sum -c -
tar -xzf "$tmp/$archive" -C "$tmp" gitleaks
sudo install -m 0755 "$tmp/gitleaks" /usr/local/bin/gitleaks
rm -rf "$tmp"

.venv/bin/pre-commit install
.venv/bin/pre-commit install-hooks
echo "Prêt. Vérifie les secrets avec : .venv/bin/python -m verity doctor"
