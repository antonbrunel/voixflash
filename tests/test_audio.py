"""Prise de son, sauvegarde des réunions, lecture de fichiers."""

import os
import wave

import numpy as np
import pytest
import sounddevice as sd

from voixflash import config, media
from voixflash.recorder import Backup, Recorder, interrupted_meetings

SR = media.SR


class FakeStream:
    """Micro qui livre deux blocs dès son ouverture. `refused` : fréquences refusées."""

    refused: tuple[int, ...] = ()
    opened: list["FakeStream"] = []

    def __init__(self, samplerate, channels, dtype, callback):
        if samplerate in self.refused:
            raise sd.PortAudioError("fréquence refusée")
        self.samplerate, self.channels, self.callback = samplerate, channels, callback
        self.closed = False
        FakeStream.opened.append(self)

    def deliver(self, value=1000, seconds=1.0):
        block = np.full((int(self.samplerate * seconds), self.channels), value, dtype=np.int16)
        self.callback(block, len(block), None, None)
        block[:] = -1                        # PortAudio réutilise son tampon

    def start(self):
        self.deliver()
        self.deliver()

    def stop(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def mic(monkeypatch):
    FakeStream.opened, FakeStream.refused = [], ()
    device = {"name": "Micro de test", "default_samplerate": 48000.0, "max_input_channels": 1}
    monkeypatch.setattr(sd, "InputStream", FakeStream)
    monkeypatch.setattr(sd, "query_devices", lambda kind=None: device if kind else [device])
    monkeypatch.setattr(sd, "_terminate", lambda: None)
    monkeypatch.setattr(sd, "_initialize", lambda: None)
    return FakeStream


def record(recorder, mode="flash"):
    capture = recorder.reserve(mode)
    assert capture is not None and recorder.open(capture)
    return capture


def test_dictation_audio(mic):
    recorder = Recorder()
    capture = record(recorder)
    assert recorder.reserve("meeting") is None          # un seul enregistrement à la fois
    assert recorder.detach() is capture
    recorder.close(capture)
    audio = capture.audio()
    assert len(audio) == 2 * SR
    assert np.allclose(audio, 1000 / 32768)
    assert mic.opened[0].closed and recorder.current is None


def test_microphone_that_refuses_16_khz(mic):
    mic.refused = (SR,)
    recorder = Recorder()
    capture = record(recorder, "meeting")
    recorder.close(recorder.detach())
    assert capture.sr == 48000
    assert len(capture.audio()) == 2 * SR
    assert len(capture.backup.read()) == 2 * SR         # relu à la bonne vitesse


def test_refused_microphone_frees_the_place(mic):
    mic.refused = (SR, 48000)
    recorder = Recorder()
    capture = recorder.reserve("meeting")
    assert not recorder.open(capture)
    assert recorder.current is None
    assert interrupted_meetings() == []


def test_recording_dropped_while_the_microphone_opens(mic, monkeypatch):
    recorder = Recorder()
    capture = recorder.reserve("flash")
    monkeypatch.setattr(mic, "start", lambda self: recorder.detach())
    assert not recorder.open(capture)
    assert mic.opened[0].closed and recorder._open_streams == 0


def test_interrupted_meeting_is_found_with_its_marks(mic):
    recorder = Recorder()
    capture = record(recorder, "meeting")
    capture.mark(1.5, "décision")
    capture.backup.close()                  # l'app s'arrête net : jamais transcrite
    [found] = interrupted_meetings()
    assert found.duration == pytest.approx(2.0)
    assert found.marks == [(1.5, "décision")]
    assert np.array_equal(found.read(), capture.audio())
    found.discard()
    assert os.listdir(config.MEETING_RAW_DIR) == []


def test_unreadable_backup_folder_does_not_grow_the_queue(monkeypatch):
    monkeypatch.setattr("voixflash.recorder.MEETING_RAW_DIR", "/dossier/absent")
    backup = Backup.create()
    for _ in range(100):
        backup.write(b"\0" * 100)
    backup.close()
    assert backup._queue.empty()


def test_dead_signal_is_not_silence():
    assert media.is_dead(np.zeros(100, dtype=np.float32))
    assert not media.is_dead(np.full(100, 1e-4, dtype=np.float32))
    assert not media.is_dead(np.empty(0, dtype=np.float32))


def test_stereo_is_mixed_down(mic):
    recorder = Recorder()
    capture = recorder.reserve("flash")
    capture.callback(np.array([[0, 30000], [30000, 30000]], dtype=np.int16), 2, None, None)
    assert capture.frames[0].tolist() == [15000, 30000]


@pytest.fixture
def tone(tmp_path):
    """Fichier wav stéréo de 10 s en 44,1 kHz, silencieux entre 5 et 6 s."""
    t = np.arange(10 * 44100) / 44100
    signal = 8000 * np.sin(2 * np.pi * 220 * t) * ((t < 5) | (t > 6))
    path = str(tmp_path / "ton.wav")
    with wave.open(path, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(44100)
        f.writeframes(np.repeat(signal.astype(np.int16), 2).tobytes())
    return path


def test_probe(tone, tmp_path):
    duration, has_audio = media.probe(tone)
    assert has_audio and duration == pytest.approx(10.0, abs=0.1)
    note = tmp_path / "note.mp3"
    note.write_text("ceci n'est pas un mp3")
    assert media.probe(str(note)) == (None, False)
    assert media.probe(str(tmp_path / "absent.mp3")) == (None, False)


def test_file_is_cut_in_a_silence_without_losing_audio(tone):
    chunks = list(media.iter_chunks(tone, chunk_seconds=5, search_seconds=2))
    assert len(chunks) == 2
    assert 5.0 <= chunks[1][1] <= 6.0
    assert sum(len(a) for a, _ in chunks) == pytest.approx(10 * SR, abs=SR // 100)
    assert all(a.dtype == np.float32 for a, _ in chunks)


def test_import_stops_when_cancelled(tone):
    assert list(media.iter_chunks(tone, cancelled=lambda: True)) == []
