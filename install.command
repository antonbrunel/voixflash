#!/bin/bash
# Installateur de VoixFlash, à double-cliquer. Se relance sans risque : il met à jour.
#
# Tout va dans ~/Library/Application Support/VoixFlash, sauf l'outil uv (~/.local/bin), le
# modèle (~/.cache/huggingface) et le fichier de démarrage automatique (~/Library/LaunchAgents).
set -euo pipefail

APP_DIR="$HOME/Library/Application Support/VoixFlash"
VENV="$APP_DIR/venv"
PY="$VENV/bin/python"
LOG="$APP_DIR/voixflash.log"
LABEL="com.voixflash.agent"            # aussi dans voixflash/app.py
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SERVICE="gui/$(id -u)/$LABEL"
UV_VERSION="0.14.0"
HERE="$(cd "$(dirname "$0")" && pwd)"

EXPLAINED=0
stop() {                               # échec dont la cause est connue
  EXPLAINED=1
  printf '\nINSTALLATION INTERROMPUE\n%s\n\n' "$1"
  exit 1
}
on_exit() {
  if [ "$1" -ne 0 ] && [ "$EXPLAINED" -eq 0 ]; then
    printf '\nINSTALLATION INTERROMPUE (code %s)\n' "$1"
    echo "Le plus souvent, la connexion internet a été coupée pendant un téléchargement."
    echo "Vérifie-la, puis double-clique de nouveau sur install.command."
  fi
  read -n 1 -s -r -p "Appuie sur une touche pour fermer cette fenêtre." || true
  echo
}
trap 'on_exit $?' EXIT

printf '\nInstallation de VoixFlash\n\n'

# ------------------------------------------------------------------- vérifications --
if [ ! -f "$HERE/voixflash/__main__.py" ] || [ ! -f "$HERE/uv.lock" ]; then
  stop "Il manque des fichiers. Décompresse toute l'archive et garde ses fichiers ensemble."
fi
# sysctl et non uname : un Terminal lancé sous Rosetta se croit sur Intel.
if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" != "1" ]; then
  stop "VoixFlash demande un Mac à puce Apple (M1 ou plus récent)."
fi
if [ "$(/usr/bin/sw_vers -productVersion | cut -d. -f1)" -lt 14 ]; then
  stop "VoixFlash demande macOS 14 ou plus récent."
fi
mkdir -p "$APP_DIR" "$HOME/Library/LaunchAgents"

# ------------------------------------------------------------------------------ uv --
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ -x "$UV" ]; then
  echo "1/4  Outil uv déjà présent"
else
  echo "1/4  Outil uv $UV_VERSION (gère Python et les bibliothèques)"
  curl --proto '=https' --tlsv1.2 -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" |
    env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh
fi

# --------------------------------------------------------- Python et bibliothèques --
# macOS attache les autorisations (micro, accessibilité, clavier) au fichier Python. Un
# environnement qui marche est donc TOUJOURS réutilisé : le recréer les ferait perdre.
if "$PY" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
  echo "2/4  Bibliothèques (Python existant conservé, avec ses autorisations)"
else
  echo "2/4  Python 3.12 et bibliothèques"
  "$UV" python install 3.12
  # Chemin réel et complet (cpython-3.12.X) : une mise à jour de uv n'y touche pas.
  BASE="$(/usr/bin/readlink -f "$("$UV" python find --managed-python 3.12)")"
  "$BASE" -m venv --clear --without-pip "$VENV"
fi
# Versions ET empreintes viennent de uv.lock. « pip install » et non « sync » : ce dernier
# pourrait recréer l'environnement, ou retirer le module de séparation des locuteurs.
"$UV" export --project "$HERE" --python "$PY" --frozen --no-dev --quiet |
  "$UV" pip install --python "$PY" --require-hashes --requirements -

# ------------------------------------------------------------------------- modèle --
echo "3/4  Modèle de transcription (plusieurs minutes la première fois)"
MODEL_READY=1
(cd "$HERE" && PYTHONDONTWRITEBYTECODE=1 "$PY" -m voixflash.engine) || MODEL_READY=0

# -------------------------------------------------------------------- application --
# Seulement maintenant : un téléchargement raté laisse l'ancienne version en service.
echo "4/4  Application et démarrage automatique"
launchctl bootout "$SERVICE" 2>/dev/null || true
for _ in $(seq 20); do
  launchctl print "$SERVICE" >/dev/null 2>&1 || break       # l'arrêt est asynchrone
  sleep 0.5
done
rm -rf "$APP_DIR/voixflash"
cp -R "$HERE/voixflash" "$APP_DIR/voixflash"
rm -f "$APP_DIR/voixflash.py"                                # versions antérieures à 1.7

# plistlib échappe les caractères spéciaux que pourrait contenir le chemin.
"$PY" - "$PLIST" "$LABEL" "$PY" "$APP_DIR" "$LOG" <<'PYTHON'
import plistlib
import sys

path, label, python, app_dir, log = sys.argv[1:]
with open(path, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [python, "-m", "voixflash"],
        "WorkingDirectory": app_dir,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},      # après un plantage, pas après « Quitter »
        "ProcessType": "Interactive",
        "EnvironmentVariables": {"LANG": "en_US.UTF-8", "LC_CTYPE": "en_US.UTF-8"},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }, f)
PYTHON

touch "$LOG"
LOG_SIZE="$(stat -f %z "$LOG")"
new_log() { tail -c "+$((LOG_SIZE + 1))" "$LOG"; }
launchctl enable "$SERVICE"
launchctl bootstrap "gui/$(id -u)" "$PLIST"

# On n'annonce la réussite qu'après l'avoir constatée.
STARTED=0
for _ in $(seq 30); do
  sleep 1
  if new_log | grep "démarré (modèle" >/dev/null; then
    STARTED=1
    break
  fi
done
if [ "$STARTED" -eq 0 ] || ! launchctl print "$SERVICE" | grep "state = running" >/dev/null; then
  new_log | tail -n 20
  stop "L'application n'a pas démarré. Journal complet : $LOG"
fi

printf '\nVoixFlash est installé et tourne.\n\n'
if [ "$MODEL_READY" -eq 0 ]; then
  echo "Le modèle de transcription n'a pas pu être téléchargé. Quand internet répond :"
  echo "icône VoixFlash, « Redémarrer VoixFlash », puis attends que le micro se remplisse."
  echo
fi
cat <<'TEXT'
L'icône est un micro, en haut à droite de l'écran. Sur un MacBook, elle peut se cacher
derrière l'encoche : retire quelques icônes voisines.

Dernière étape : icône VoixFlash, « Aide & autorisations », puis les trois boutons
(Microphone, Accessibilité, Surveillance des entrées), puis « Redémarrer VoixFlash ».

TEXT
