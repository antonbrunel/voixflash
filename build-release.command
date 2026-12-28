#!/bin/bash
# Fabrique VoixFlash.zip, l'archive à joindre à une version publiée.
# Prise dans le dernier commit : ni fichier de travail, ni donnée locale ne peut s'y glisser.
set -euo pipefail
cd "$(dirname "$0")"

git archive --format=zip --prefix=VoixFlash/ --output=VoixFlash.zip HEAD \
  install.command uninstall.command voixflash pyproject.toml uv.lock LICENSE README.md README.fr.md
echo "Archive du commit $(git rev-parse --short HEAD) :"
shasum -a 256 VoixFlash.zip
