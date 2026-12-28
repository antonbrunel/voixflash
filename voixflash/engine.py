"""Moteur de transcription : chargement en fond, changement de qualité, décodage."""

import gc
import os
import socket
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from voixflash.config import CPU_THREADS, load_config, log
from voixflash.text import STYLE_PROMPTS

# (libellé du menu, nom faster-whisper, révision figée du dépôt Systran sur Hugging Face)
MODELS = (
    ("Rapide (tiny)", "tiny", "d90ca5fe260221311c53c58e660288d3deb8d356"),
    ("Standard (base)", "base", "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"),
    ("Précis (small)", "small", "536b0662742c02347bc0e980a01041f333bce120"),
    ("Très précis (medium)", "medium", "08e178d48790749d25932bbc082711ddcfdfbc4f"),
)
_REVISIONS = {name: revision for _, name, revision in MODELS}

# Temps de calcul rapporté à la durée de l'audio, sur CPU Apple Silicon en int8. Ordre de
# grandeur, pour annoncer une durée avant un long import.
RT_FACTOR = {"tiny": 0.06, "base": 0.1, "small": 0.25, "medium": 0.6}


def model_label(name: str) -> str:
    return next((label for label, n, _ in MODELS if n == name), name)


def fetch(name: str) -> None:
    """Télécharge un modèle sans le charger en mémoire."""
    from faster_whisper.utils import download_model
    download_model(name, revision=_REVISIONS.get(name))


def model_is_cached(name: str) -> bool:
    """True si le modèle est déjà téléchargé. Sert à prévenir avant une longue attente."""
    from faster_whisper.utils import download_model
    try:
        path = download_model(name, local_files_only=True, revision=_REVISIONS.get(name))
        return os.path.isfile(os.path.join(path, "model.bin"))
    except Exception:
        return False


def internet_reachable(host: str = "huggingface.co", timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, 443), timeout=timeout):
            return True
    except OSError:
        return False


def load_whisper(name: str) -> Any:
    """Construit le moteur, depuis le cache si possible, sinon en le téléchargeant."""
    from faster_whisper import WhisperModel  # import lourd, différé hors du démarrage
    options: dict[str, Any] = {"device": "cpu", "compute_type": "int8",
                               "cpu_threads": CPU_THREADS, "revision": _REVISIONS.get(name)}
    start = time.monotonic()
    try:
        # Sans local_files_only, Hugging Face est contacté même quand tout est en cache, et
        # un réseau qui pend bloquerait une app censée marcher hors-ligne.
        model = WhisperModel(name, local_files_only=True, **options)
    except Exception as miss:
        log(f"Modèle « {name} » absent du cache ({type(miss).__name__}), téléchargement.")
        if not internet_reachable():
            raise RuntimeError("ce modèle n'est pas encore téléchargé et internet ne "
                               "répond pas") from miss
        model = WhisperModel(name, **options)
    log(f"Modèle « {name} » chargé en {time.monotonic() - start:.1f} s.")
    return model


def decode(model: Any, audio: Any, language: str | None, beam_size: int,
           vad: bool) -> tuple[Iterable[Any], Any]:
    """Lance Whisper. Les passages arrivent au fil du calcul (c'est un générateur)."""
    segments, info = model.transcribe(
        audio, language=language, beam_size=beam_size, vad_filter=vad,
        condition_on_previous_text=False,        # évite les répétitions en boucle
        initial_prompt=STYLE_PROMPTS.get(language or ""))
    return segments, info


class Engine:
    """Le moteur en service, et un seul thread pour en changer.

    Une seule construction à la fois : deux moteurs en mémoire doublent le pic, ce qu'un
    Mac de 8 Go ne supporte pas. La dernière qualité demandée gagne toujours."""

    def __init__(self, on_ready: Callable[[str, bool], None],
                 on_failure: Callable[[str, str, str | None], None],
                 loader: Callable[[str], Any] = load_whisper) -> None:
        self._on_ready = on_ready              # (nom, demandé par l'utilisateur ?)
        self._on_failure = on_failure          # (nom, erreur, qualité de repli ou None)
        self._loader = loader
        self._cond = threading.Condition()
        self._wanted = ""
        self._announce = False
        self._model: Any = None
        self._loaded: str | None = None
        self._last_good: str | None = None
        self._busy = False

    @property
    def loaded(self) -> str | None:
        return self._loaded

    @property
    def loading(self) -> bool:
        return self._busy

    @property
    def usable(self) -> bool:
        """Peut-on enregistrer dès maintenant ? Oui aussi pendant un changement de qualité
        (le chargement se recouvre avec le temps de parole), non au tout premier."""
        with self._cond:
            return self._model is not None or (self._busy and self._last_good is not None)

    def request(self, name: str, announce: bool = False) -> None:
        """Demande une qualité. Ne bloque jamais."""
        with self._cond:
            self._wanted, self._announce = name, announce
            if self._loaded != name:
                # Libéré AVANT de construire le suivant, pour qu'ils ne coexistent pas.
                self._model = self._loaded = None
            if self._busy or self._model is not None:
                return
            self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def wait(self, timeout: float = 180.0) -> Any:
        """Moteur prêt, ou None si le chargement échoue ou dure trop. Thread de fond."""
        with self._cond:
            self._cond.wait_for(lambda: self._model is not None or not self._busy, timeout)
            return self._model

    def _work(self) -> None:
        while True:
            model, error = None, ""         # lâche aussi un chargement devenu inutile
            with self._cond:
                name = self._wanted
                if self._loaded == name:
                    self._busy = False
                    self._cond.notify_all()
                    return
            gc.collect()
            try:
                model = self._loader(name)
            except Exception as e:
                error = str(e) or type(e).__name__
                log(f"chargement de « {name} » : {error}")
            fallback = None
            with self._cond:
                if self._wanted != name:
                    continue                # une autre qualité a été demandée entre-temps
                announce = self._announce
                if model is not None:
                    self._model, self._loaded, self._last_good = model, name, name
                    self._cond.notify_all()
                elif self._last_good is not None and self._last_good != name:
                    fallback = self._wanted = self._last_good
                    self._announce = False
                else:
                    self._busy = False
                    self._cond.notify_all()
            if model is not None:
                self._on_ready(name, announce)
            else:
                self._on_failure(name, error, fallback)
                if fallback is None:
                    return


if __name__ == "__main__":          # python -m voixflash.engine : appelé par install.command
    fetch(load_config()["model"])
