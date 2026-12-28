"""Séparation des locuteurs : sherpa-onnx et deux modèles ONNX, tout en local.

Module OPTIONNEL : rien n'est installé tant que l'utilisateur ne l'active pas depuis le
menu « Réunions ». Un échec ici ne doit jamais faire perdre une transcription.

Le calcul tourne dans un processus à part (`python -m voixflash.speakers`) : sherpa-onnx
garde le verrou de Python, et figeait l'interface et l'écoute du clavier. Ce processus rend
aussi sa mémoire en se terminant, et s'arrête net quand on annule."""

import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from typing import Any

import numpy as np
import numpy.typing as npt

from voixflash import APP_NAME, APP_VERSION
from voixflash.config import APP_HOME, CPU_THREADS, log
from voixflash.transcript import Turn

Audio = npt.NDArray[np.float32]
Centroids = dict[int, npt.NDArray[np.float32]]

SHERPA_REQUIREMENT = "sherpa-onnx==1.13.3"

# Révisions figées ET empreintes : les fichiers des Releases GitHub de sherpa-onnx peuvent
# être remplacés sous le même nom (c'est arrivé au modèle d'empreintes en novembre 2026).
_MODELS_DIR = os.path.join(APP_HOME, "models", "diarization")
_HF = "https://huggingface.co/csukuangfj"
SEGMENTATION_PATH = os.path.join(_MODELS_DIR, "segmentation.onnx")
EMBEDDING_PATH = os.path.join(_MODELS_DIR, "embedding.onnx")
MODELS = (
    (SEGMENTATION_PATH,       # pyannote 3.0, 6 Mo
     f"{_HF}/sherpa-onnx-pyannote-segmentation-3-0/resolve/"
     "9403a6902bb58e3d5ae8c7e77c3422de279db2e0/model.onnx",
     "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"),
    (EMBEDDING_PATH,          # 3D-Speaker ERes2Net, 40 Mo
     f"{_HF}/speaker-embedding-models/resolve/"
     "0743f301363dec56491a490f6d6cbc9d67f9a3bf/"
     "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx",
     "1a331345f04805badbb495c775a6ddffcdd1a732567d5ec8b3d5749e3c7a5e4b"),
)

# Libellé et valeur du menu « Locuteurs attendus ». C'est un PLAFOND (0 = aucun).
SPEAKER_CHOICES = [("Automatique (aucune limite)", 0), ("1 : une seule personne", 1),
                   *((f"{n} au plus", n) for n in range(2, 9))]


# ------------------------------------------------------------------- disponibilité --
@functools.cache
def _sherpa() -> Any:
    """Module sherpa_onnx, ou None. Mémorisé ; oublié après une installation à chaud."""
    try:
        import sherpa_onnx
        return sherpa_onnx
    except Exception as e:           # bibliothèque native : pas seulement ImportError
        log(f"sherpa-onnx indisponible : {e}")
        return None


def models_present() -> bool:
    return all(os.path.exists(path) for path, _, _ in MODELS)


def ready() -> bool:
    return models_present() and _sherpa() is not None


# --------------------------------------------------------------------- installation --
def download_verified(url: str, dest: str, sha256: str) -> None:
    """Télécharge vers `dest` et n'y dépose le fichier que si son empreinte est la bonne."""
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    digest = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(request, timeout=60) as r:
            while chunk := r.read(1 << 16):
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != sha256:
            raise RuntimeError(f"empreinte inattendue pour {os.path.basename(dest)}")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def install() -> bool:
    """Installe sherpa-onnx dans l'environnement de l'app, puis ses modèles. Bloquant."""
    try:
        if _sherpa() is None:
            # L'environnement est créé sans pip : uv, posé par l'installateur, s'en charge.
            uv = shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")
            result = subprocess.run(
                [uv, "pip", "install", "--python", sys.executable, SHERPA_REQUIREMENT],
                capture_output=True, text=True, timeout=900, check=False)
            if result.returncode:
                raise RuntimeError(f"uv pip install : {result.stderr[-300:]}")
            _sherpa.cache_clear()
        os.makedirs(_MODELS_DIR, exist_ok=True)
        for path, url, sha256 in MODELS:
            if not os.path.exists(path):
                download_verified(url, path, sha256)
        return ready()
    except Exception as e:
        log(f"installation de la séparation des locuteurs : {e}")
        return False


# ---------------------------------------------------------------- séparation brute --
def clustering_threshold(duration_s: float) -> float:
    """Seuil de regroupement des voix (une DISTANCE : plus haut = on fusionne plus).

    Sur un long enregistrement une même voix varie davantage, et un seuil fixe la découpe
    en plusieurs locuteurs. Montée linéaire de 0,50 à 0,80 entre 15 et 60 minutes."""
    ratio = (duration_s - 900.0) / (3600.0 - 900.0)
    return 0.50 + min(1.0, max(0.0, ratio)) * 0.30


def talk_time(turns: list[Turn]) -> dict[int, float]:
    totals: dict[int, float] = {}
    for start, end, spk in turns:
        totals[spk] = totals.get(spk, 0.0) + max(0.0, end - start)
    return totals


def drop_micro_speakers(turns: list[Turn], min_total: float = 1.0) -> list[Turn]:
    """Écarte les locuteurs fantômes (un rire, une sonnerie : moins d'une seconde en tout)
    et numérote les autres par ordre de première prise de parole."""
    totals = talk_time(turns)
    kept = {s for s, total in totals.items() if total >= min_total} or set(totals)
    number: dict[int, int] = {}
    out = []
    for start, end, spk in sorted(turns):
        if spk in kept:
            out.append((start, end, number.setdefault(spk, len(number))))
    return out


def merge_adjacent_turns(turns: list[Turn], gap: float = 0.4) -> list[Turn]:
    """Recolle les prises de parole d'une MÊME personne séparées par une respiration."""
    out: list[Turn] = []
    for start, end, spk in sorted(turns):
        if out and out[-1][2] == spk and start - out[-1][1] <= gap:
            out[-1] = (out[-1][0], max(out[-1][1], end), spk)
        else:
            out.append((start, end, spk))
    return out


@functools.cache
def _embedding_extractor() -> Any:
    so = _sherpa()
    return so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(
        model=EMBEDDING_PATH, num_threads=CPU_THREADS))


# Trop court, une empreinte est du bruit ; trop long, on paie pour rien.
EMB_MIN_S, EMB_MAX_S, EMB_SAMPLES = 1.5, 10.0, 3


def _normalized(vector: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    return vector / (float(np.linalg.norm(vector)) + 1e-9)


def speaker_centroids(audio: Audio, turns: list[Turn]) -> Centroids:
    """Empreinte moyenne de chaque voix, sur ses tours les plus longs. Les voix qui n'ont
    aucun tour assez long n'y figurent pas."""
    by_speaker: dict[int, list[Turn]] = {}
    for turn in turns:
        if turn[1] - turn[0] >= EMB_MIN_S:
            by_speaker.setdefault(turn[2], []).append(turn)
    extractor = _embedding_extractor()
    out: Centroids = {}
    for spk, own in by_speaker.items():
        own.sort(key=lambda t: t[0] - t[1])                # les plus longs d'abord
        vectors = []
        for start, end, _ in own[:EMB_SAMPLES]:
            stream = extractor.create_stream()
            stream.accept_waveform(
                sample_rate=16000,
                waveform=audio[int(start * 16000):int(min(end, start + EMB_MAX_S) * 16000)])
            stream.input_finished()
            vectors.append(np.asarray(extractor.compute(stream), dtype=np.float32))
        out[spk] = _normalized(np.mean(vectors, axis=0, dtype=np.float32))
    return out


def merge_closest_voices(turns: list[Turn], centroids: Centroids, cap: int) -> list[Turn]:
    """Ramène le nombre de voix à `cap` en fondant les deux plus proches, encore et encore.

    Une voix sans empreinte ne se compare à aucune autre : ses tours sont retirés, et les
    passages correspondants iront au locuteur le plus proche dans le temps."""
    weights = talk_time(turns)
    centroids = dict(centroids)
    target = {spk: spk for spk in centroids}
    while len(centroids) > cap:
        keys = sorted(centroids)
        _, a, b = min((1.0 - float(np.dot(centroids[a], centroids[b])), a, b)
                      for i, a in enumerate(keys) for b in keys[i + 1:])
        # Pondéré par le temps de parole : 3 s de voix ne déplacent pas une empreinte
        # établie sur 20 minutes.
        centroids[a] = _normalized(centroids[a] * weights[a] + centroids.pop(b) * weights[b])
        weights[a] += weights[b]
        target = {spk: a if to == b else to for spk, to in target.items()}
    return [(start, end, target[spk]) for start, end, spk in turns if spk in target]


def _run_engine(audio: Audio) -> list[Turn]:
    so = _sherpa()
    engine = so.OfflineSpeakerDiarization(so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=SEGMENTATION_PATH)),
        embedding=so.SpeakerEmbeddingExtractorConfig(
            model=EMBEDDING_PATH, num_threads=CPU_THREADS),
        # num_clusters reste à -1 (détection libre). Mesuré sur un enregistrement à quatre
        # voix : demander 2 rend UN locuteur, demander 3 en rend deux. Le plafond est donc
        # appliqué après coup (merge_closest_voices), sans second passage.
        clustering=so.FastClusteringConfig(
            num_clusters=-1, threshold=clustering_threshold(len(audio) / 16000)),
        min_duration_on=0.3, min_duration_off=0.5))
    parent = os.getppid()

    def still_wanted(*_progress: int) -> int:
        if os.getppid() != parent:           # l'app s'est arrêtée : personne n'attend plus
            os._exit(1)
        return 0
    result = engine.process(audio, callback=still_wanted)
    return [(s.start, s.end, s.speaker) for s in result.sort_by_start_time()]


def separate(audio: Audio, cap: int, with_voices: bool) -> tuple[list[Turn], Centroids]:
    """Prises de parole, et empreinte de chaque voix si demandée. Dans le processus à part."""
    turns = merge_adjacent_turns(drop_micro_speakers(_run_engine(audio)))
    found = len(talk_time(turns))
    if cap and found > cap:
        centroids = speaker_centroids(audio, turns)
        if centroids:
            turns = merge_adjacent_turns(
                drop_micro_speakers(merge_closest_voices(turns, centroids, cap)))
    log(f"diarisation : {found} voix détectées, {len(talk_time(turns))} après plafond "
        f"({cap or 'aucun'}).")
    return turns, speaker_centroids(audio, turns) if with_voices and turns else {}


# ----------------------------------------------------------------- processus à part --
def _child_main(fd: int, cap: int, with_voices: int) -> None:
    # Projeté depuis le disque, pas recopié en mémoire : trois heures font 690 Mo.
    with os.fdopen(fd, "rb") as f:
        audio = np.memmap(f, dtype=np.float32, mode="r")
    turns, voices = separate(audio, cap, bool(with_voices))
    # Sur la dernière ligne : la bibliothèque native peut écrire elle aussi.
    print("\n" + json.dumps([turns, {spk: v.tolist() for spk, v in voices.items()}]))


def _in_child(audio: Audio, cap: int, with_voices: bool,
              cancelled: Callable[[], bool]) -> tuple[list[Turn], Centroids]:
    """Lance separate() dans un processus à part. Lève une exception s'il échoue."""
    # Fichier sans nom : il disparaît tout seul, même si l'app plante.
    with tempfile.TemporaryFile() as f:
        data = memoryview(audio).cast("B")
        for i in range(0, len(data), 1 << 20):
            f.write(data[i:i + (1 << 20)])
        f.flush()
        child = subprocess.Popen(
            [sys.executable, "-m", "voixflash.speakers",
             str(f.fileno()), str(cap), str(int(with_voices))],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            pass_fds=[f.fileno()], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        while True:
            try:
                out, err = child.communicate(timeout=0.3)
                break
            except subprocess.TimeoutExpired:
                if cancelled():
                    raise RuntimeError("annulée") from None
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()
    if child.returncode:
        raise RuntimeError(f"code {child.returncode}, {err.strip()[-300:]}")
    turns, voices = json.loads(out.splitlines()[-1])
    return ([(start, end, spk) for start, end, spk in turns],
            {int(spk): np.array(v, dtype=np.float32) for spk, v in voices.items()})


def _never() -> bool:
    return False


def diarize(audio: Audio, cap: int = 0, cancelled: Callable[[], bool] = _never) -> list[Turn]:
    """Prises de parole (début, fin, locuteur) d'un audio mono 16 kHz. `cap` : plafond."""
    return _in_child(audio, cap, False, cancelled)[0]


# --------------------------------------------------- identités d'un bloc au suivant --
# En deçà, deux empreintes sont la même personne. Choisi sous le minimum mesuré entre deux
# voix DIFFÉRENTES du même enregistrement (0,51) : mieux vaut un locuteur de trop que deux
# personnes confondues.
SAME_SPEAKER_MAX = 0.45


class SpeakerRegistry:
    """Garde l'identité des voix d'un bloc de fichier importé au suivant.

    Chaque bloc est séparé indépendamment : sans ce registre, le « Locuteur 1 » d'un bloc
    n'aurait aucune raison d'être celui du précédent."""

    def __init__(self, cap: int = 0, threshold: float = SAME_SPEAKER_MAX) -> None:
        self.cap = cap
        self.threshold = threshold
        self.known: list[tuple[npt.NDArray[np.float32], float]] = []   # (empreinte, secondes)

    def assign(self, local: Centroids, weights: dict[int, float]) -> dict[int, int]:
        """{locuteur du bloc: locuteur global}, en mettant le registre à jour."""
        mapping: dict[int, int] = {}
        # Les voix les plus présentes choisissent d'abord, pas un « oui » de trois secondes.
        for spk in sorted(local, key=lambda s: -weights.get(s, 0.0)):
            weight = weights.get(spk, 0.0)
            free = [(1.0 - float(np.dot(local[spk], vector)), i)
                    for i, (vector, _) in enumerate(self.known) if i not in mapping.values()]
            full = bool(self.cap) and len(self.known) >= self.cap
            best = min(free, default=None)
            if best and (best[0] <= self.threshold or full):
                index = best[1]
                vector, known_weight = self.known[index]
                self.known[index] = (_normalized(vector * known_weight + local[spk] * weight),
                                     known_weight + weight)
            else:
                index = len(self.known)
                self.known.append((local[spk], weight))
            mapping[spk] = index
        return mapping


def diarize_block(audio: Audio, registry: SpeakerRegistry,
                  cancelled: Callable[[], bool] = _never) -> list[Turn]:
    """Prises de parole d'UN bloc, avec des identités cohérentes d'un bloc à l'autre."""
    turns, voices = _in_child(audio, registry.cap, True, cancelled)
    mapping = registry.assign(voices, talk_time(turns))
    return [(start, end, mapping[spk]) for start, end, spk in turns if spk in mapping]


if __name__ == "__main__":
    _child_main(*map(int, sys.argv[1:]))
