"""Prise de son, et sauvegarde des réunions sur le disque au fil de l'eau."""

import datetime
import os
import queue
import threading
import time
from typing import Any

import numpy as np
import sounddevice as sd

from voixflash import APP_VERSION
from voixflash.config import MEETING_RAW_DIR, diag, load_json, log, save_json
from voixflash.media import SR, Audio, Pcm, frames_to_float32, resample

_BACKUP_PREFIX = "reunion_"


# ------------------------------------------------------------ sauvegarde sur disque --
class Backup:
    """Audio brut d'une réunion (PCM 16 bits mono) et sa fiche .json.

    Écrit pendant TOUT l'enregistrement et effacé seulement une fois le texte en base :
    après un plantage, la réunion est proposée à la transcription au démarrage suivant."""

    def __init__(self, raw_path: str) -> None:
        self.raw_path = raw_path
        self.meta_path = raw_path[:-4] + ".json"
        self.draft_path = raw_path[:-4] + ".txt"      # texte au fil de la transcription
        self.broken = False                           # l'écriture s'est arrêtée en route
        self.meta: dict[str, Any] = load_json(self.meta_path, {})
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    @classmethod
    def create(cls) -> "Backup":
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        backup = cls(os.path.join(MEETING_RAW_DIR, f"{_BACKUP_PREFIX}{stamp}.raw"))
        backup.update(sr=SR, started=stamp, version=APP_VERSION)
        backup._thread = threading.Thread(target=backup._write_loop, daemon=True)
        backup._thread.start()
        return backup

    def update(self, **fields: Any) -> None:
        self.meta.update(fields)
        save_json(self.meta_path, self.meta)

    def write(self, block: bytes) -> None:
        """Appelé par le thread audio : ne fait que déposer dans la file."""
        self._queue.put_nowait(block)

    def _write_loop(self) -> None:
        file = None
        unsynced = 0
        try:
            file = open(self.raw_path, "wb")  # noqa: SIM115 (fermé en fin de boucle)
        except OSError as e:
            log(f"sauvegarde de réunion impossible : {e}")
            self.broken = True
        while (block := self._queue.get()) is not None:
            if file is None:
                continue          # disque plein ou refusé : on vide la file, sinon elle enfle
            try:
                file.write(block)
                unsynced += len(block)
                if unsynced >= 1 << 20:       # une trentaine de secondes au pire de perdues
                    file.flush()
                    os.fsync(file.fileno())
                    unsynced = 0
            except OSError as e:
                log(f"sauvegarde de réunion interrompue : {e}")
                self.broken = True
                file = None
        if file is not None:
            try:
                file.close()
            except OSError as e:
                log(f"fermeture de la sauvegarde : {e}")
                self.broken = True

    def close(self) -> None:
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join(timeout=10.0)
            self._thread = None

    def discard(self) -> None:
        """Lève OSError si un fichier résiste : à l'appelant de dire ce qu'il en est."""
        for path in (self.raw_path, self.meta_path, self.draft_path):
            if os.path.exists(path):
                os.remove(path)

    @property
    def sr(self) -> int:
        value = self.meta.get("sr")
        return value if isinstance(value, int) and value > 0 else SR

    @property
    def duration(self) -> float:
        return os.path.getsize(self.raw_path) / (2.0 * self.sr)

    @property
    def marks(self) -> list[tuple[float, str]]:
        saved = self.meta.get("marks")
        return [(float(m[0]), str(m[1])) for m in saved] if isinstance(saved, list) else []

    def read(self) -> Audio:
        return resample(frames_to_float32([np.fromfile(self.raw_path, dtype=np.int16)]), self.sr)


def interrupted_meetings() -> list[Backup]:
    """Réunions jamais transcrites, de la plus ancienne à la plus récente. Lève OSError si
    le dossier est illisible ; un fichier qui l'est, lui, n'empêche pas de voir les autres."""
    found = []
    for name in sorted(os.listdir(MEETING_RAW_DIR)):
        if name.startswith(_BACKUP_PREFIX) and name.endswith(".raw"):
            backup = Backup(os.path.join(MEETING_RAW_DIR, name))
            try:
                if backup.duration < 1.0:
                    backup.discard()
                else:
                    found.append(backup)
            except OSError as e:
                log(f"sauvegarde de réunion illisible : {e}")
    return found


# --------------------------------------------------------------------- prise de son --
def input_is_bluetooth() -> bool:
    """True si l'entrée semble être un casque Bluetooth (d'après son nom).

    Jouer un son pendant que ce micro est ouvert ferait basculer le casque en qualité
    téléphonique : dans ce cas on se tait."""
    try:
        name = str(sd.query_devices(kind="input")["name"]).lower()
    except (sd.PortAudioError, ValueError, KeyError):
        return False
    return any(m in name for m in ("airpods", "bluetooth", "hands-free", "headset", "beats"))


class Capture:
    """Un enregistrement : son flux, ses blocs, et ce que le micro a réellement livré."""

    def __init__(self, mode: str) -> None:
        self.mode = mode                       # "flash" ou "meeting"
        self.started = time.monotonic()
        self.sr = SR
        self.frames: list[Pcm] = []
        self.marks: list[tuple[float, str]] = []
        self.stream: Any = None
        self.backup: Backup | None = None
        self.warned = False                    # sauvegarde arrêtée : déjà dit
        self.ready = threading.Event()         # premier bloc reçu : « parle » est honnête
        self.blocks = self.null_blocks = self.glitches = 0
        self.first_block: float | None = None

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def mark(self, moment: float, note: str = "") -> None:
        self.marks.append((moment, note))
        if self.backup is not None:
            self.backup.update(marks=self.marks)

    def callback(self, indata: Pcm, _frames: int, _time: Any, status: Any) -> None:
        """Thread temps réel de PortAudio : ni disque, ni journal, ni attente ici."""
        if status:
            self.glitches += 1
        # Deux canaux sont mélangés : sur une interface audio, le micro n'est pas forcément
        # sur le premier. La copie est obligatoire, PortAudio réutilise son tampon.
        block: Pcm = (indata[:, 0].copy() if indata.shape[1] == 1
                      else (indata.astype(np.int32).sum(axis=1) // indata.shape[1])
                      .astype(np.int16))
        self.frames.append(block)
        self.blocks += 1
        self.null_blocks += not block.any()
        if self.first_block is None:
            self.first_block = time.monotonic()
            self.ready.set()
        if self.backup is not None:
            self.backup.write(block.tobytes())

    def audio(self) -> Audio:
        """Audio complet en 16 kHz. Vide `frames`."""
        return resample(frames_to_float32(self.frames), self.sr)

    def report(self, event: str, **fields: object) -> None:
        """Compteurs du moteur audio, vers le journal de diagnostic."""
        first = (round((self.first_block - self.started) * 1000)
                 if self.first_block is not None else "aucun")
        diag(event, mode=self.mode, blocs=self.blocks, nuls=self.null_blocks,
             incidents=self.glitches, premier_ms=first, secondes=round(self.elapsed, 1), **fields)


class Recorder:
    """Ouvre et ferme le micro. Une seule capture à la fois."""

    def __init__(self) -> None:
        self._lock = threading.Lock()            # protège `current`
        self._device_lock = threading.Lock()     # protège PortAudio et `_open_streams`
        self._open_streams = 0
        self.current: Capture | None = None

    def reserve(self, mode: str) -> Capture | None:
        """Prend la place de la capture en cours, sans ouvrir le micro. None si occupée."""
        with self._lock:
            if self.current is not None:
                return None
            self.current = Capture(mode)
            return self.current

    def open(self, capture: Capture) -> bool:
        """Ouvre le micro pour une capture réservée. False si elle a échoué : elle est
        alors retirée."""
        if capture.mode == "meeting":
            capture.backup = Backup.create()
        if self._open(capture):
            if self.current is capture:
                return True
            self.close_in_background(capture, "abandon")   # retirée pendant l'ouverture
            return False
        self.detach()
        if capture.backup is not None:
            capture.backup.close()
            try:
                capture.backup.discard()
            except OSError as e:
                log(f"sauvegarde vide non effacée : {e}")
        return False

    def detach(self) -> Capture | None:
        """Retire la capture en cours sans attendre le micro. À fermer par close()."""
        with self._lock:
            capture, self.current = self.current, None
        return capture

    def close(self, capture: Capture, reason: str = "fin") -> None:
        """Ferme le micro et la sauvegarde. Peut bloquer plusieurs secondes si le
        périphérique a disparu : jamais sur le thread principal."""
        stream, capture.stream = capture.stream, None
        if stream is not None:
            try:
                stream.stop()           # attend les derniers blocs
            except sd.PortAudioError as e:
                log(f"arrêt du micro : {e}")
            self._close_stream(stream)
        if capture.backup is not None:
            capture.backup.close()
        capture.report("micro_ferme", motif=reason)

    def close_in_background(self, capture: Capture, reason: str = "fin") -> threading.Thread:
        """Même chose dans un thread, que l'appelant peut attendre un temps borné."""
        thread = threading.Thread(target=self.close, args=(capture,),
                                  kwargs={"reason": reason}, daemon=True)
        thread.start()
        return thread

    def request_permission(self) -> None:
        """Ouvre brièvement le micro : c'est ce qui déclenche la demande de macOS et
        inscrit l'app dans la liste « Microphone » des réglages."""
        capture = Capture("autorisation")
        if self._open(capture):
            capture.ready.wait(0.5)
            self.close_in_background(capture, "autorisation")

    def _close_stream(self, stream: Any) -> None:
        try:
            stream.close()
        except sd.PortAudioError as e:
            log(f"fermeture du micro : {e}")
        with self._device_lock:
            self._open_streams -= 1

    def _open(self, capture: Capture) -> bool:
        with self._device_lock:
            if self._open_streams == 0:
                # PortAudio fige la liste des périphériques à son démarrage : sans cette
                # relance (2 à 3 ms), l'app garderait un micro débranché depuis longtemps.
                try:
                    sd._terminate()
                    sd._initialize()
                except sd.PortAudioError as e:
                    log(f"relance de PortAudio : {e}")
            for sr, channels in self._attempts():
                stream = None
                try:
                    capture.sr = sr
                    if capture.backup is not None and sr != capture.backup.sr:
                        capture.backup.update(sr=sr)     # relu à cette vitesse si récupéré
                    stream = sd.InputStream(samplerate=sr, channels=channels, dtype="int16",
                                            callback=capture.callback)
                    stream.start()
                except (sd.PortAudioError, ValueError) as e:
                    log(f"micro refusé en {sr} Hz, {channels} canal(aux) : {e}")
                    if stream is not None:
                        stream.close()
                    continue
                self._open_streams += 1
                capture.stream = stream
                diag("micro_ouvert", mode=capture.mode, hz=sr, canaux=channels,
                     transport="bluetooth" if input_is_bluetooth() else "filaire")
                return True
        diag("micro_echec", mode=capture.mode)
        return False

    @staticmethod
    def _attempts() -> list[tuple[int, int]]:
        """Réglages à essayer : 16 kHz (CoreAudio convertit), puis la fréquence du micro ;
        deux canaux s'ils existent, puis un seul."""
        try:
            device = sd.query_devices(kind="input")
            native, channels = int(device["default_samplerate"]), device["max_input_channels"]
        except (sd.PortAudioError, ValueError, KeyError):
            native, channels = 48000, 1
        combos = [(sr, n) for n in ((2, 1) if channels >= 2 else (1,)) for sr in (SR, native)]
        return list(dict.fromkeys(combos))
