"""Audio en mémoire et fichiers média : assemblage, rééchantillonnage, décodage par blocs."""

import os
from collections.abc import Callable, Iterator

import av
import numpy as np
import numpy.typing as npt

from voixflash.config import log

Audio = npt.NDArray[np.float32]
Pcm = npt.NDArray[np.int16]

SR = 16000                    # fréquence attendue par Whisper et par la séparation des locuteurs
CHUNK_SECONDS = 8 * 60        # bloc de transcription d'un import, environ 30 Mo en mémoire
CUT_SEARCH_SECONDS = 20       # fenêtre où chercher un silence pour couper


def frames_to_float32(frames: list[Pcm]) -> Audio:
    """Assemble les blocs int16 en un float32 dans [-1, 1], en VIDANT `frames`.

    Bloc par bloc : concaténer puis convertir ferait coexister trois copies, soit plus
    d'un gigaoctet pour une réunion d'une heure."""
    audio = np.empty(sum(map(len, frames)), dtype=np.float32)
    end = len(audio)
    while frames:
        block = frames.pop()
        audio[end - len(block):end] = block
        end -= len(block)
    audio /= 32768.0
    return audio


def resample(audio: Audio, sr_in: int, sr_out: int = SR) -> Audio:
    """Rééchantillonnage par interpolation linéaire, par tranches pour borner la mémoire.

    Repli rare (micro qui refuse 16 kHz) : sans filtre anti-repliement, la qualité est un
    peu inférieure à celle de CoreAudio."""
    if sr_in == sr_out or not len(audio):
        return audio
    n_in, n_out = len(audio), round(len(audio) * sr_out / sr_in)
    out = np.empty(n_out, dtype=np.float32)
    for start in range(0, n_out, 1 << 20):
        stop = min(start + (1 << 20), n_out)
        pos = np.arange(start, stop, dtype=np.float64) * (n_in / n_out)
        left = np.minimum(pos.astype(np.int64), n_in - 1)
        right = np.minimum(left + 1, n_in - 1)
        frac = pos - left
        out[start:stop] = audio[left] * (1.0 - frac) + audio[right] * frac
    return out


def is_dead(audio: Audio) -> bool:
    """True si le signal est EXACTEMENT nul : route audio morte, pas silence. Jamais un
    seuil de volume, car se taire quelques secondes est normal."""
    return len(audio) > 0 and not np.any(audio)


def probe(path: str) -> tuple[float | None, bool]:
    """(durée en secondes ou None, a une piste audio ?), sans rien décoder. (None, False)
    si le fichier est illisible, protégé ou n'est pas un média."""
    try:
        with av.open(path) as container:
            if not container.streams.audio:
                return None, False
            if container.duration:
                return container.duration / av.time_base, True
            stream = container.streams.audio[0]
            if stream.duration and stream.time_base:
                return float(stream.duration * stream.time_base), True
            return None, True
    except (av.FFmpegError, OSError, ValueError) as e:
        log(f"fichier illisible ({os.path.splitext(path)[1]}) : {type(e).__name__}")
        return None, False


def _quietest_cut(audio: Audio, target: int, search: int) -> int:
    """Position la moins énergique (fenêtre de 0,5 s) autour de `target`."""
    window = SR // 2
    starts = range(max(0, target - search), min(len(audio) - window, target + search), window // 2)
    best = min(starts, key=lambda i: float(np.mean(audio[i:i + window] ** 2)), default=None)
    return target if best is None else best + window // 2


def iter_chunks(path: str, cancelled: Callable[[], bool] = lambda: False,
                chunk_seconds: float = CHUNK_SECONDS,
                search_seconds: float = CUT_SEARCH_SECONDS) -> Iterator[tuple[Audio, float]]:
    """Décode un fichier en flux et rend des blocs (audio 16 kHz mono, position en s).

    Un seul bloc en mémoire à la fois, coupé dans un silence : aucun chevauchement ni
    dédoublonnage n'est nécessaire. S'arrête dès que `cancelled()` est vrai."""
    target, search = int(chunk_seconds * SR), int(search_seconds * SR)
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SR)
    parts: list[Audio] = []
    pending = emitted = 0

    def samples(frame: av.AudioFrame | None) -> list[Audio]:
        """Échantillons convertis. None : ceux qui restent dans le convertisseur."""
        return [out.to_ndarray().reshape(-1).astype(np.float32, copy=False)
                for out in resampler.resample(frame)]

    with av.open(path) as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            if cancelled():
                return
            new = samples(frame)
            parts += new
            pending += sum(map(len, new))
            if pending >= target + search:
                audio = np.concatenate(parts)
                cut = _quietest_cut(audio, target, search)
                yield audio[:cut], emitted / SR
                emitted += cut
                parts = [audio[cut:].copy()]      # une vue garderait tout le bloc en mémoire
                pending = parts[0].size
        parts += samples(None)
        audio = np.concatenate(parts) if parts else np.empty(0, dtype=np.float32)
        if audio.size >= SR // 10:            # une miette de fin de fichier ferait inventer
            yield audio, emitted / SR
