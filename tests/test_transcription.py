import os

import numpy as np
import pytest
from conftest import FakeModel, segment

from voixflash import config, history, media, speakers, transcription
from voixflash.transcription import (
    ImportFailed,
    partial_path,
    recover_interrupted_imports,
    transcribe_dictation,
    transcribe_file,
    transcribe_meeting,
)

AUDIO = np.full(10 * media.SR, 0.1, dtype=np.float32)
CREDIT = "Sous-titrage Société Radio-Canada"


def never():
    return False


def ignore(_percent):
    pass


@pytest.fixture
def blocks(monkeypatch):
    """Deux blocs de dix secondes à la place d'un vrai fichier."""
    monkeypatch.setattr(media, "iter_chunks",
                        lambda path, cancelled: iter([(AUDIO, 0.0), (AUDIO, 10.0)]))
    monkeypatch.setattr(transcription.time, "sleep", lambda _s: None)


def test_dictation(settings):
    model = FakeModel([segment(0, 1, " Euh, bonjour"), segment(1, 2, " à tous.")])
    assert transcribe_dictation(model, AUDIO, settings) == "Bonjour à tous."
    assert model.calls[0]["language"] == "fr"
    assert model.calls[0]["vad_filter"] is False


def test_invented_text_is_dropped_and_never_logged(settings):
    assert transcribe_dictation(FakeModel([segment(0, 1, "Abonnez-vous !")]), AUDIO, settings) == ""
    transcribe_dictation(FakeModel([segment(0, 1, "Le mot mirabelle.")]), AUDIO, settings)
    with open(config.LOG_PATH, encoding="utf-8") as f:
        journal = f.read()
    assert "Abonnez" not in journal and "mirabelle" not in journal


def test_uncertain_language_leaves_the_words_alone(settings):
    settings["language"] = "auto"
    model = FakeModel([segment(0, 1, "um dia")], language="en", probability=0.4)
    assert transcribe_dictation(model, AUDIO, settings) == "um dia"
    assert model.calls[0]["language"] is None


def test_one_invented_credit_does_not_discard_the_meeting(settings):
    model = FakeModel([segment(0, 2, "On valide le budget."), segment(2, 3, CREDIT)])
    text = transcribe_meeting(model, AUDIO, settings, [(1.0, "budget")], ignore, never)
    assert text.endswith("On valide le budget.")
    assert "[00:01]  budget" in text


def test_silent_meeting_gives_nothing_even_with_marks(settings):
    assert transcribe_meeting(FakeModel([]), AUDIO, settings, [(1.0, "")], ignore, never) == ""


def test_cancelled_meeting_keeps_what_was_recognised(settings):
    seen = []
    model = FakeModel([segment(0, 2, "Un."), segment(2, 4, "Deux.")])
    text = transcribe_meeting(model, AUDIO, settings, [], seen.append, lambda: bool(seen))
    assert text == "Un."
    assert seen == [20]


def test_meeting_survives_a_failing_speaker_separation(settings, monkeypatch):
    settings["diarization_enabled"] = True
    monkeypatch.setattr(speakers, "ready", lambda: True)

    def broken(*_args):
        raise RuntimeError("modèle abîmé")
    monkeypatch.setattr(speakers, "diarize", broken)
    model = FakeModel([segment(0, 2, "Un.")])
    assert transcribe_meeting(model, AUDIO, settings, [], ignore, never) == "Un."


def test_import_language_comes_from_the_first_spoken_block(settings, blocks):
    model = FakeModel([], [segment(0, 2, "Hello.")], language="en")
    draft = partial_path()
    assert transcribe_file(model, "x", 20.0, settings, draft, ignore, never) == "Hello."
    assert [c["language"] for c in model.calls] == [None, None]


def test_import_draft_and_failure(settings, blocks):
    model = FakeModel([segment(0, 2, "Début.")], OSError("disque retiré"))
    draft = partial_path()
    with pytest.raises(ImportFailed) as failure:
        transcribe_file(model, "x", 20.0, settings, draft, ignore, never)
    assert failure.value.text == "Début."
    with open(draft, encoding="utf-8") as f:
        assert f.read() == "Début."


def test_speaker_keeps_one_header_across_blocks(settings, blocks, monkeypatch):
    settings.update(diarization_enabled=True, diarize_imports=True)
    monkeypatch.setattr(speakers, "ready", lambda: True)
    monkeypatch.setattr(speakers, "diarize_block", lambda *_args: [(0.0, 10.0, 0)])
    model = FakeModel([segment(0, 2, "Un.")], [segment(0, 2, "Deux.")])
    text = transcribe_file(model, "x", 20.0, settings, partial_path(), ignore, never)
    assert text.count("- Locuteur 1 :") == 1
    assert "Un." in text and "Deux." in text


def test_interrupted_import_goes_to_the_history_once():
    draft = partial_path()
    with open(draft, "w", encoding="utf-8") as f:
        f.write("trois petits mots")
    [(name, words)] = recover_interrupted_imports()
    assert words == 3 and os.path.exists(os.path.join(config.TRANSCRIPTS_DIR, name))
    assert history.last("meeting")["text"] == "trois petits mots"
    assert recover_interrupted_imports() == []


def test_interrupted_import_is_kept_when_the_database_refuses(monkeypatch):
    draft = partial_path()
    with open(draft, "w", encoding="utf-8") as f:
        f.write("texte")
    monkeypatch.setattr(history, "add", lambda mode, text: {"id": None})
    assert recover_interrupted_imports() == []
    assert os.path.exists(draft)


def test_draft_that_cannot_be_written_does_not_stop_the_import(settings, blocks):
    model = FakeModel([segment(0, 2, "Un.")], [segment(0, 2, "Deux.")])
    text = transcribe_file(model, "x", 20.0, settings, "/absent/brouillon.txt", ignore, never)
    assert "Un." in text and "Deux." in text


def test_meeting_text_is_written_as_it_comes(settings, tmp_path):
    draft = tmp_path / "brouillon.txt"

    def passages():
        for i in range(12):
            yield segment(i, i + 1, f"Phrase {i}.")
        assert "Phrase 9." in draft.read_text(encoding="utf-8")
        raise RuntimeError("plantage")
    with pytest.raises(RuntimeError, match="plantage"):
        transcribe_meeting(FakeModel(passages()), AUDIO, settings, [], ignore, never, str(draft))


def test_draft_left_by_an_older_version_is_recovered():
    old = os.path.join(config.TRANSCRIPTS_DIR, "reunion_transcription_en_cours.txt")
    with open(old, "w", encoding="utf-8") as f:
        f.write("texte ancien")
    [(name, words)] = recover_interrupted_imports()
    assert name.startswith("reunion_interrompue_") and words == 2
    assert history.last("meeting")["text"] == "texte ancien"
    assert not os.path.exists(old)
