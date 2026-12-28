import json

import pytest

from voixflash import config, text
from voixflash.text import (
    apply_corrections,
    apply_vocabulary,
    collapse_stutters,
    is_probably_hallucination,
    is_subtitle_credit,
    postprocess_text,
    remove_fillers,
)


@pytest.mark.parametrize("dictated", [
    "Appelle le 06 22 22 22 10.",
    "Le code est 1 1 1 1.",
    "non non c'est bon",
])
def test_repetitions_that_carry_meaning_are_kept(dictated):
    assert postprocess_text(dictated) == dictated


def test_stutter_is_collapsed():
    assert collapse_stutters("je je je crois") == "je crois"


@pytest.mark.parametrize(("raw", "clean"), [
    ("Bonjour. Euh. Je commence.", "Bonjour. Je commence."),
    ("Bonjour. Euh, je commence.", "Bonjour. Je commence."),
    ("Euh, bonjour à tous.", "Bonjour à tous."),
    ("Il faut, euh, partir.", "Il faut, partir."),
    ("On part demain, euh.", "On part demain."),
    ("Heureusement, l'humeur est bonne.", "Heureusement, l'humeur est bonne."),
    ("Quoi ? Hmm ! Bien.", "Quoi ? Bien."),
])
def test_hesitations(raw, clean):
    assert postprocess_text(raw) == clean


def test_fillers_depend_on_language():
    english = "The hum of the engine."
    assert remove_fillers(english, "en") == english
    assert remove_fillers(english, "") == english
    assert postprocess_text("Um, I think so.", "en") == "I think so."
    portuguese = "um dia"
    assert postprocess_text(portuguese, "pt") == portuguese


@pytest.mark.parametrize(("raw", "clean"), [
    ("j'ouvre voie flash", "j'ouvre VoixFlash"),
    ("j'ouvre voix flash.", "j'ouvre VoixFlash."),
    ("Je vais à VoixFlash", "Je vais à VoixFlash"),
    ("VoixFlash a planté", "VoixFlash a planté"),
    ("On a Kubernetes", "On a Kubernetes"),
    ("des kubernetès partout", "des Kubernetes partout"),
    ("la voix, flash info", "la voix, flash info"),
])
def test_vocabulary(raw, clean):
    assert apply_vocabulary(raw, ["VoixFlash", "Kubernetes"]) == clean


def test_vocabulary_leaves_plurals_and_short_words_alone():
    assert apply_vocabulary("des Zolas et un mot", ["Zola", "moi"]) == "des Zolas et un mot"


def test_corrections_are_literal_and_longest_first():
    corrections = {"mail": "courriel", "mail pro": r"nom\1@exemple.fr"}
    assert apply_corrections("mon mail pro, mon mail, un email", corrections) == \
        r"mon nom\1@exemple.fr, mon courriel, un email"


@pytest.mark.parametrize("credit", [
    "Sous-titrage Société Radio-Canada",
    "Sous-titres réalisés par la communauté d'Amara.org",
    "www.amara.org",
])
def test_subtitle_credits(credit):
    assert is_subtitle_credit(credit)


@pytest.mark.parametrize("speech", [
    "Les sous-titres de la réunion sont prêts",
    "J'ai vu Amara.org hier avec toute l'équipe",
    "Sous-titres réalisés par Marie, à vérifier",
    "Abonnez-vous à la chaîne",
])
def test_real_speech_is_not_a_credit(speech):
    assert not is_subtitle_credit(speech)


def test_whole_recording_hallucinations():
    assert is_probably_hallucination("Abonnez-vous !")
    assert is_probably_hallucination("Merci d’avoir regardé cette vidéo.")
    assert not is_probably_hallucination("Abonnez-vous au journal de l'école avant lundi.")
    assert not is_probably_hallucination("")


def test_a_failing_step_never_loses_the_dictation():
    assert apply_corrections("bonjour", {"bon": None, "bonjour": 3}) == "bonjour"


def test_damaged_vocabulary_is_ignored_when_reading_but_never_overwritten():
    broken = '{"mots": ["Zola",], "corrections": {}}'
    with open(config.VOCAB_PATH, "w", encoding="utf-8") as f:
        f.write(broken)
    assert text.load_vocabulary() == text.empty_vocabulary()
    with pytest.raises(ValueError):
        text.read_vocabulary()
    with open(config.VOCAB_PATH, encoding="utf-8") as f:
        assert f.read() == broken


def test_vocabulary_round_trip_drops_unusable_entries():
    with open(config.VOCAB_PATH, "w", encoding="utf-8") as f:
        json.dump({"mots": [" Zola ", "", 3], "corrections": {"a": "b", " ": "x", "c": 1}}, f)
    vocab = text.read_vocabulary()
    assert vocab == {"mots": ["Zola"], "corrections": {"a": "b"}}
    assert text.save_vocabulary(vocab)
    assert text.read_vocabulary() == vocab
