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
STARTED="$APP_DIR/demarre"             # écrit par l'app une fois en marche (config.py)
NEW="$APP_DIR/voixflash.nouveau"       # copie en attente
OLD="$APP_DIR/voixflash.ancien"        # version remplacée, gardée jusqu'à la preuve
OLD_PLIST="$APP_DIR/agent.ancien"
START_WAIT="${VOIXFLASH_START_WAIT:-60}"
LABEL="com.voixflash.agent"            # aussi dans voixflash/app.py
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SERVICE="gui/$(id -u)/$LABEL"
UV_VERSION="0.14.0"
HERE="$(cd "$(dirname "$0")" && pwd)"

EXPLAINED=0
SWAPPED=0                              # 1 : la nouvelle version a pris la place de l'ancienne
CAUSE="Le plus souvent, la connexion internet a été coupée pendant un téléchargement. Vérifie-la,"
stop() {                               # échec dont la cause est connue
  EXPLAINED=1
  printf '\nINSTALLATION INTERROMPUE\n%s\n\n' "$1"
  exit 1
}
stop_service() {
  launchctl bootout "$SERVICE" 2>/dev/null || true
  for _ in $(seq 20); do
    launchctl print "$SERVICE" >/dev/null 2>&1 || return 0     # l'arrêt est asynchrone
    sleep 0.5
  done
}
start_service() {                      # launchd refuse parfois juste après un arrêt
  launchctl enable "$SERVICE" || true
  for _ in 1 2 3 4 5; do
    if launchctl bootstrap "gui/$(id -u)" "$PLIST"; then return 0; fi
    sleep 1
  done
  return 1
}
rollback() {                           # remet la version d'avant, s'il y en avait une
  SWAPPED=0
  stop_service
  if [ -d "$OLD" ]; then               # absente : la 1.6 (voixflash.py), ou rien n'a bougé
    rm -rf "$APP_DIR/voixflash"
    mv "$OLD" "$APP_DIR/voixflash"
  fi
  if [ ! -f "$OLD_PLIST" ]; then
    rm -rf "$APP_DIR/voixflash" "$PLIST"
    echo "Rien n'a été laissé en place. Journal : $LOG"
  elif mv "$OLD_PLIST" "$PLIST" && start_service; then
    echo "Ta version précédente a été remise en service."
  else
    echo "Ta version précédente est remise en place, mais ne redémarre pas toute seule : ferme"
    echo "ta session et rouvre-la."
  fi
}
on_exit() {
  if [ "$1" -ne 0 ] && [ "$EXPLAINED" -eq 0 ]; then
    printf '\nINSTALLATION INTERROMPUE (code %s)\n' "$1"
    printf '%s\npuis double-clique de nouveau sur install.command.\n' "$CAUSE"
  fi
  if [ "$SWAPPED" -eq 1 ]; then rollback; fi
  rm -rf "$NEW"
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
# Seulement maintenant : un téléchargement raté laisse l'ancienne version en service. Et tout
# est préparé à côté AVANT de l'arrêter : un disque plein aussi.
echo "4/4  Application et démarrage automatique"
CAUSE="L'application n'a pas pu être copiée. Regarde s'il reste de la place sur le disque,"
rm -rf "$NEW"
cp -R "$HERE/voixflash" "$NEW"

# plistlib échappe les caractères spéciaux que pourrait contenir le chemin.
"$PY" - "$APP_DIR/agent.nouveau" "$LABEL" "$PY" "$APP_DIR" "$LOG" <<'PYTHON'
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

rm -rf "$OLD" "$OLD_PLIST"
if [ -f "$PLIST" ]; then cp "$PLIST" "$OLD_PLIST"; fi
SWAPPED=1
stop_service
if [ -d "$APP_DIR/voixflash" ]; then mv "$APP_DIR/voixflash" "$OLD"; fi
mv "$NEW" "$APP_DIR/voixflash"
mv "$APP_DIR/agent.nouveau" "$PLIST"
rm -f "$STARTED"
start_service || stop "macOS a refusé de lancer l'application."

# On n'annonce la réussite qu'après l'avoir constatée.
for _ in $(seq "$START_WAIT"); do
  if [ -s "$STARTED" ]; then break; fi
  sleep 1
done
if [ ! -s "$STARTED" ] || ! launchctl print "$SERVICE" | grep "state = running" >/dev/null; then
  if [ -f "$LOG" ]; then tail -n 20 "$LOG"; fi
  stop "La nouvelle version n'a pas démarré. Les dernières lignes de son journal sont ci-dessus."
fi
SWAPPED=0
rm -rf "$OLD" "$OLD_PLIST" "$APP_DIR/voixflash.py"           # .py : versions antérieures à 1.7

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
