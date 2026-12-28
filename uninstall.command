#!/bin/bash
# Désinstallateur de VoixFlash, à double-cliquer.
set -uo pipefail

APP_DIR="$HOME/Library/Application Support/VoixFlash"
LABEL="com.voixflash.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SERVICE="gui/$(id -u)/$LABEL"

finish() {
  read -n 1 -s -r -p "Appuie sur une touche pour fermer cette fenêtre."
  echo
  exit "$1"
}

echo
echo "Désinstaller VoixFlash efface l'application, ses réglages, ton vocabulaire et TOUT"
echo "l'historique des transcriptions."
waiting="$(find "$APP_DIR/reunions_interrompues" -name '*.raw' 2>/dev/null | wc -l | tr -d ' ')"
if [ "$waiting" -gt 0 ]; then
  echo
  echo "ATTENTION : $waiting réunion(s) enregistrée(s) mais pas encore transcrite(s) seront perdues."
fi
echo
echo "Pour garder l'historique : icône VoixFlash, « Historique récent », « Exporter tout"
echo "l'historique ». Les fichiers exportés dans Documents ne sont pas touchés."
echo
read -r -p "Écris oui puis Entrée pour continuer : " answer
if [ "$answer" != "oui" ]; then
  echo "Rien n'a été modifié."
  finish 0
fi

launchctl bootout "$SERVICE" 2>/dev/null
for _ in $(seq 20); do
  launchctl print "$SERVICE" >/dev/null 2>&1 || break       # l'arrêt est asynchrone
  sleep 0.5
done
if ! rm -rf "$APP_DIR" "$PLIST"; then
  echo "Certains fichiers n'ont pas pu être supprimés : $APP_DIR"
  finish 1
fi

cat <<'TEXT'

VoixFlash est désinstallé. Restent, à supprimer à la main si tu veux :
  - tes exports, dans Documents, « VoixFlash Transcriptions »
  - les modèles, dans ~/.cache/huggingface/hub
  - l'outil uv, dans ~/.local/bin
  - l'entrée « Python » dans Réglages Système, « Confidentialité et sécurité »

TEXT
finish 0
