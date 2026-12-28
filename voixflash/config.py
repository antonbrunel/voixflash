"""Emplacements sur le disque, réglages et journaux. Aucune dépendance hors Python."""

import datetime
import json
import os
import tempfile
import threading
from typing import Any

from voixflash import APP_NAME

APP_HOME = os.path.expanduser(f"~/Library/Application Support/{APP_NAME}")
CONFIG_PATH = os.path.join(APP_HOME, "config.json")
VOCAB_PATH = os.path.join(APP_HOME, "vocabulaire.json")
LOG_PATH = os.path.join(APP_HOME, "voixflash.log")
DIAG_PATH = os.path.join(APP_HOME, "diagnostic.log")
TRANSCRIPTS_DIR = os.path.expanduser(f"~/Documents/{APP_NAME} Transcriptions")
# Audio des réunions, écrit au fil de l'eau : retrouvé au démarrage suivant après un plantage.
MEETING_RAW_DIR = os.path.join(APP_HOME, "reunions_interrompues")
# Écrit une fois l'interface en marche : install.command attend ce fichier.
STARTED_PATH = os.path.join(APP_HOME, "demarre")

# Deux cœurs restent libres : le Mac reste utilisable pendant une longue transcription.
CPU_THREADS = max(1, (os.cpu_count() or 4) - 2)

DEFAULT_CONFIG: dict[str, Any] = {
    "hotkey": "alt_r",
    "hotkey_label": "Option droite",
    "model": "small",
    "language": "fr",                # "fr", "en" ou "auto"
    "meeting_timestamps": False,     # [mm:ss] au début de chaque paragraphe d'une réunion
    "restore_clipboard": True,
    "beam_size": 5,
    "mic_primed": False,             # la demande d'autorisation micro a-t-elle été déclenchée ?
    "diarization_enabled": False,
    "diarization_speakers": 0,       # plafond de locuteurs (0 = aucun)
    "remove_hesitations": True,
    "sounds_enabled": True,
    "handsfree_enabled": False,      # appui bref = dictée sans tenir la touche
    "paste_trailing_space": False,
    "export_markdown": False,
    "diarize_imports": False,
}

LOG_MAX_BYTES = 2 << 20
# La 1.6 et les versions précédentes recopiaient ici le texte qu'elles écartaient.
_LEAKED_TEXT = "Transcription écartée (".encode()
DIAG_KEEP_DAYS = 7

_log_lock = threading.Lock()
_write_lock = threading.Lock()


def ensure_dirs() -> None:
    """Dossiers privés de l'app. Celui de Documents est à part (ensure_transcripts_dir) :
    macOS peut y retenir l'appel jusqu'à la réponse à sa demande d'accès, ou le refuser."""
    for path in (APP_HOME, MEETING_RAW_DIR):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            log(f"création de {os.path.basename(path)} : {e}")


def ensure_transcripts_dir() -> None:
    """Lève OSError si macOS refuse l'accès à Documents."""
    os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)


# --------------------------------------------------------------------- journaux --
# Règle tenue par les deux journaux : jamais un mot de ce qui a été dicté ou reconnu.

def _append(path: str, line: str) -> None:
    try:
        with _log_lock, open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def log(msg: object) -> None:
    """Journal général : événements et erreurs."""
    _append(LOG_PATH, f"{datetime.datetime.now().isoformat(timespec='seconds')}  {msg}")


def diag(event: str, **fields: object) -> None:
    """Journal audio en clé=valeur : ce que le micro a RÉELLEMENT livré, et quand.

    On n'y écrit que du mesuré, jamais un drapeau interne : une ligne qui affiche ce que
    l'application croit rend un défaut invisible."""
    stamp = datetime.datetime.now().isoformat(timespec="milliseconds")
    _append(DIAG_PATH, " ".join([stamp, event, *(f"{k}={v}" for k, v in fields.items())]))


def trim_logs(now: datetime.datetime | None = None) -> None:
    """Retire du journal audio les lignes de plus de 7 jours, borne le journal général et
    en retire le texte reconnu que d'anciennes versions y ont laissé.

    Le fichier est réécrit SUR PLACE : launchd garde voixflash.log ouvert en ajout, un
    renommage enverrait la suite des erreurs dans l'ancien fichier."""
    limit = ((now or datetime.datetime.now())
             - datetime.timedelta(days=DIAG_KEEP_DAYS)).isoformat()
    try:
        with _log_lock:
            if os.path.exists(DIAG_PATH):
                with open(DIAG_PATH, encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
                kept = [line for line in lines if line >= limit]
                if len(kept) < len(lines):
                    with open(DIAG_PATH, "w", encoding="utf-8") as f:
                        f.writelines(kept)
            # Laissé par les versions antérieures à 1.7, qui ne l'effaçaient jamais.
            if os.path.exists(DIAG_PATH + ".1"):
                os.remove(DIAG_PATH + ".1")
            if os.path.exists(LOG_PATH):
                with open(LOG_PATH, "r+b") as raw:
                    size = os.path.getsize(LOG_PATH)
                    if size > LOG_MAX_BYTES:
                        raw.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
                        raw.readline()          # on repart d'une ligne entière
                    tail = b"".join(line for line in raw if _LEAKED_TEXT not in line)
                    if len(tail) < size:
                        raw.seek(0)
                        raw.write(tail)
                        raw.truncate()
    except OSError as e:
        log(f"entretien des journaux : {e}")


# ------------------------------------------------------------------------- JSON --
def load_json(path: str, default: Any) -> Any:
    """Contenu d'un fichier JSON, ou `default` s'il est absent, illisible ou d'un autre type."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def save_text(path: str, text: str) -> bool:
    """Écrit par fichier temporaire puis renommage : un disque plein laisse l'ancien contenu
    intact. Renvoie False en cas d'échec."""
    tmp = None
    try:
        with _write_lock:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        return True
    except OSError as e:
        log(f"écriture de {os.path.basename(path)} : {e}")
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
        return False


def save_json(path: str, data: Any) -> bool:
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as e:
        log(f"écriture de {os.path.basename(path)} : {e}")
        return False
    return save_text(path, text)


def load_config() -> dict[str, Any]:
    """Réglages enregistrés, complétés par les valeurs par défaut.

    Une valeur du mauvais type est ignorée : launchd relance l'app quand elle plante, un
    config.json abîmé à la main la ferait donc redémarrer en boucle."""
    config = dict(DEFAULT_CONFIG)
    for key, value in load_json(CONFIG_PATH, {}).items():
        if key in config and type(value) is not type(config[key]):
            log(f"réglage « {key} » ignoré : type inattendu.")
            continue
        config[key] = value
    return config
