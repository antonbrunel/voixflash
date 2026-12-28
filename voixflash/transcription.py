"""De l'audio au texte fini : dictée, réunion, fichier importé.

Aucune interface ici : l'appelant fournit `progress` (pourcentage) et `cancelled`."""

import datetime
import os
import time
from collections.abc import Callable
from typing import Any

from voixflash import engine, history, media, speakers
from voixflash.config import MEETING_RAW_DIR, TRANSCRIPTS_DIR, log, save_text
from voixflash.text import (
    drop_credits,
    is_probably_hallucination,
    load_vocabulary,
    postprocess_text,
)
from voixflash.transcript import (
    fmt_duration,
    format_transcript,
    markers_summary,
    per_audio_minute,
    rename_speakers,
)

Config = dict[str, Any]
Progress = Callable[[int], None]
Cancelled = Callable[[], bool]

DRAFT_EVERY = 10             # passages entre deux écritures du brouillon d'une réunion


def _cleaning_language(config: Config, info: Any) -> str:
    """Langue pour le nettoyage. En « auto », vide si la détection n'est pas sûre : retirer
    des hésitations dans une langue mal devinée effacerait de vrais mots."""
    if config["language"] != "auto":
        return str(config["language"])
    return str(info.language) if info.language_probability >= 0.9 else ""


def _clean(text: str, language: str, config: Config) -> str:
    if is_probably_hallucination(text):
        log("Texte écarté : phrase parasite connue, sur du silence.")   # jamais le texte
        return ""
    # Relu à chaque fois : une modification du fichier prend effet sans redémarrage.
    return postprocess_text(text, language=language, vocab=load_vocabulary(),
                            remove_hesitations=config["remove_hesitations"])


def _log_speed(what: str, seconds: float, started: float) -> None:
    elapsed = time.monotonic() - started
    log(f"{what} : {fmt_duration(seconds)} d'audio en {elapsed:.1f} s"
        f"{per_audio_minute(elapsed, seconds)}.")


def transcribe_dictation(model: Any, audio: media.Audio, config: Config) -> str:
    started = time.monotonic()
    language = None if config["language"] == "auto" else config["language"]
    # Sans détection de voix : on parle exprès, aucun mot ne doit être écarté.
    segments, info = engine.decode(model, audio, language, config["beam_size"], vad=False)
    text = " ".join(s.text.strip() for s in drop_credits(segments))
    _log_speed("Dictée transcrite", len(audio) / media.SR, started)
    return _clean(text, _cleaning_language(config, info), config)


def transcribe_meeting(model: Any, audio: media.Audio, config: Config,
                       marks: list[tuple[float, str]], progress: Progress,
                       cancelled: Cancelled, draft: str | None = None) -> str:
    """Texte complet d'une réunion. Annulée, elle rend ce qui était déjà reconnu.

    `draft` reçoit le texte brut au fil de l'eau, pour qu'un plantage ne le perde pas."""
    started = time.monotonic()
    total = len(audio) / media.SR
    language = None if config["language"] == "auto" else config["language"]
    segments, info = engine.decode(model, audio, language, config["beam_size"], vad=True)
    kept = []
    for segment in segments:
        kept.append(segment)
        progress(min(99, int(segment.end / total * 100)))
        if draft and len(kept) % DRAFT_EVERY == 0:
            save_text(draft, " ".join(s.text.strip() for s in drop_credits(kept)))
        if cancelled():
            break
    _log_speed("Réunion transcrite", total, started)

    turns = None
    # Un plafond de 1 veut dire « une seule personne » : la séparation ne pourrait
    # qu'inventer des interlocuteurs.
    if (config["diarization_enabled"] and config["diarization_speakers"] != 1
            and not cancelled() and speakers.ready()):
        try:
            turns = speakers.diarize(audio, config["diarization_speakers"], cancelled)
        except Exception as e:
            log(f"séparation des locuteurs abandonnée, texte simple : {e}")
    text = format_transcript(drop_credits(kept), turns, config["meeting_timestamps"])
    text = _clean(text, _cleaning_language(config, info), config)
    return markers_summary(marks) + text if text else ""


# -------------------------------------------------------------------------- imports --
_PARTIAL, _INTERRUPTED = "import_partiel_", "import_interrompu_"
_OLD_MEETING_DRAFT = "reunion_transcription_en_cours.txt"     # laissé par la 1.6 ou avant


class ImportFailed(Exception):
    """Lecture interrompue. `text` porte ce qui était déjà transcrit."""

    def __init__(self, reason: Exception, text: str) -> None:
        super().__init__(str(reason) or type(reason).__name__)
        self.text = text


def partial_path() -> str:
    """Fichier où un import dépose son texte au fil de l'eau. L'appelant l'efface une fois
    le texte en base ; s'il en reste un au démarrage, l'app a été coupée net."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return os.path.join(TRANSCRIPTS_DIR, f"{_PARTIAL}{stamp}.txt")


def transcribe_file(model: Any, path: str, duration: float | None, config: Config,
                    draft: str, progress: Progress, cancelled: Cancelled) -> str:
    """Transcrit un fichier par blocs : mémoire bornée, texte sauvé dans `draft` à chaque
    bloc. Lève ImportFailed si la lecture casse en route."""
    started = time.monotonic()
    done = 0.0
    language: str | None = None          # détectée sur le premier bloc PARLÉ, puis figée
    pieces: list[str] = []
    registry = None
    if (config["diarization_enabled"] and config["diarize_imports"]
            and config["diarization_speakers"] != 1 and speakers.ready()):
        registry = speakers.SpeakerRegistry(cap=config["diarization_speakers"])

    def text() -> str:
        # L'en-tête d'un locuteur qui continue de parler d'un bloc à l'autre est retiré.
        return rename_speakers("\n\n".join(pieces), {})

    try:
        for audio, start in media.iter_chunks(path, cancelled):
            segments, info = engine.decode(model, audio, language, config["beam_size"], vad=True)
            kept = []
            for segment in segments:
                kept.append(segment)
                if duration:
                    progress(min(99, int((start + segment.end) / duration * 100)))
                if cancelled():
                    break
            done += len(audio) / media.SR
            if language is None and kept:
                language = info.language

            turns = None
            if registry is not None and kept and not cancelled():
                try:
                    turns = speakers.diarize_block(audio, registry, cancelled)
                except Exception as e:
                    log(f"séparation du bloc abandonnée, texte simple : {e}")
            block = format_transcript(drop_credits(kept), turns,
                                      config["meeting_timestamps"], offset=start)
            block = _clean(block, language or "", config)
            if block:
                pieces.append(block)
                save_text(draft, text())     # raté, il ne coûte que le filet anti-plantage
            if cancelled():
                break
            time.sleep(0.25)             # laisse respirer le processeur entre deux blocs
    except Exception as e:
        log(f"import interrompu : {type(e).__name__}")
        raise ImportFailed(e, text()) from e
    _log_speed("Fichier transcrit", done, started)
    return text()


def _recover_draft(path: str) -> int | None:
    """Verse un brouillon dans l'historique. Renvoie son nombre de mots, ou None s'il n'a pas
    pu être lu ou enregistré : il reste alors en place pour le prochain démarrage."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, ValueError) as e:
        log(f"lecture d'un brouillon : {e}")
        return None
    if text and history.add("meeting", text)["id"] is None:
        return None
    return len(text.split())


def recover_meeting_drafts() -> int:
    """Texte des réunions dont la transcription a été coupée net. Renvoie leur nombre.
    Lève OSError si le dossier est illisible."""
    found = 0
    for name in sorted(os.listdir(MEETING_RAW_DIR)):
        path = os.path.join(MEETING_RAW_DIR, name)
        if name.endswith(".txt") and (words := _recover_draft(path)) is not None:
            os.remove(path)
            found += words > 0
    return found


def recover_interrupted_imports() -> list[tuple[str, int]]:
    """Verse dans l'historique les transcriptions coupées net dont le brouillon est dans
    Documents. Renvoie (nom de fichier, mots). Lève OSError si macOS refuse ce dossier."""
    found = []
    for name in sorted(os.listdir(TRANSCRIPTS_DIR)):
        if name == _OLD_MEETING_DRAFT:
            stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            new_name = f"reunion_interrompue_{stamp}.txt"
        elif name.startswith(_PARTIAL) and name.endswith(".txt"):
            new_name = _INTERRUPTED + name.removeprefix(_PARTIAL)
        else:
            continue
        path = os.path.join(TRANSCRIPTS_DIR, name)
        words = _recover_draft(path)
        if words is None:
            continue
        os.replace(path, os.path.join(TRANSCRIPTS_DIR, new_name))
        found.append((new_name, words))
    return found
