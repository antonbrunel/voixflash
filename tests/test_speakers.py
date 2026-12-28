import hashlib
import os

import numpy as np
import pytest

from voixflash import speakers
from voixflash.speakers import SpeakerRegistry, merge_closest_voices


def voice(*values):
    vector = np.array(values, dtype=np.float32)
    return vector / np.linalg.norm(vector)


A, NEAR_A, B, C = voice(1, 0, 0), voice(1, 0.1, 0), voice(0, 1, 0), voice(0, 0, 1)


def test_noise_is_not_a_speaker():
    turns = [(5.0, 9.0, 3), (0.0, 0.3, 7), (1.0, 4.0, 5)]
    assert speakers.drop_micro_speakers(turns) == [(1.0, 4.0, 0), (5.0, 9.0, 1)]


def test_cap_merges_the_closest_voices():
    turns = [(0.0, 10.0, 0), (10.0, 20.0, 1), (20.0, 30.0, 2)]
    capped = merge_closest_voices(turns, {0: A, 1: B, 2: NEAR_A}, cap=2)
    assert [t[2] for t in capped] == [0, 1, 0]


def test_cap_holds_when_a_voice_has_no_embedding(monkeypatch):
    turns = [(0.0, 10.0, 0), (10.0, 20.0, 1), (20.0, 21.2, 2)]
    monkeypatch.setattr(speakers, "_run_engine", lambda audio: turns)
    monkeypatch.setattr(speakers, "speaker_centroids", lambda audio, turns: {0: A, 1: B})
    capped = speakers.diarize(np.zeros(16000, dtype=np.float32), cap=2)
    assert {t[2] for t in capped} == {0, 1}


def test_registry_recognises_a_voice_and_respects_the_cap():
    registry = SpeakerRegistry(cap=2)
    assert registry.assign({0: A, 1: B}, {0: 30.0, 1: 20.0}) == {0: 0, 1: 1}
    assert registry.assign({0: B, 1: NEAR_A}, {0: 9.0, 1: 5.0}) == {0: 1, 1: 0}
    assert set(registry.assign({0: C}, {0: 5.0}).values()) <= {0, 1}
    assert SpeakerRegistry().assign({0: A, 1: B, 2: C}, {}) == {0: 0, 1: 1, 2: 2}


def test_download_checks_the_hash(tmp_path):
    source, dest = tmp_path / "source.bin", str(tmp_path / "modele.onnx")
    source.write_bytes(b"modele")
    digest = hashlib.sha256(b"modele").hexdigest()
    with pytest.raises(RuntimeError):
        speakers.download_verified(source.as_uri(), dest, "0" * 64)
    assert os.listdir(tmp_path) == ["source.bin"]
    speakers.download_verified(source.as_uri(), dest, digest)
    with open(dest, "rb") as f:
        assert f.read() == b"modele"


def test_models_are_pinned():
    for _, url, digest in speakers.MODELS:
        assert "/resolve/main/" not in url
        assert len(digest) == 64
