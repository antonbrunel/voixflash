import datetime

from conftest import segment

from voixflash import transcript
from voixflash.transcript import (
    detect_speaker_labels,
    format_transcript,
    markers_summary,
    rename_speakers,
    search_excerpt,
)


def test_paragraphs_silences_and_timestamps():
    segments = [segment(0, 2, " Bonjour."), segment(2.1, 4, " On commence."),
                segment(7, 9, " Suite."), segment(40, 41, " Fin.")]
    assert format_transcript(segments, timestamps=True, offset=60) == (
        "[01:00] Bonjour. On commence.\n\n[01:07] Suite.\n\n[silence de 31 s]\n\n[01:40] Fin.")


def test_long_paragraph_is_cut_at_a_sentence_end():
    segments = [segment(i, i + 1, "a" * 99 + ("." if i == 6 else "")) for i in range(8)]
    first, second = format_transcript(segments).split("\n\n")
    assert first.endswith(".")
    assert second == "a" * 99


def test_speakers_headers_only_when_the_speaker_changes():
    segments = [segment(0, 5, "Un."), segment(5, 9, "Deux."), segment(9, 14, "Trois.")]
    turns = [(0.0, 9.0, 0), (9.0, 14.0, 1)]
    text = format_transcript(segments, turns)
    assert text == "- Locuteur 1 :\nUn. Deux.\n\n- Locuteur 2 :\nTrois."
    assert detect_speaker_labels(text) == ["Locuteur 1", "Locuteur 2"]


def test_isolated_flip_goes_back_to_the_surrounding_speaker():
    assert transcript.smooth_speaker_flips([0, 0, 1, 0, 0]) == [0, 0, 0, 0, 0]
    assert transcript.smooth_speaker_flips([0, 1, 1, 0]) == [0, 1, 1, 0]


def test_same_name_merges_two_speakers():
    text = "- Locuteur 1 :\nUn.\n\n- Locuteur 2 :\nDeux.\n\n- Locuteur 3 :\nTrois."
    merged = rename_speakers(text, {"Locuteur 1": "Marie", "Locuteur 2": "Marie"})
    assert detect_speaker_labels(merged) == ["Marie", "Locuteur 3"]
    assert merged.count("Marie") == 1
    assert "Un." in merged and "Deux." in merged


def test_transcripts_from_before_1_7_are_still_understood():
    old = "\u2014 Repères posés pendant la réunion :\n  [00:10]\n\n\u2014 Locuteur 1 :\nBonjour."
    assert detect_speaker_labels(old) == ["Locuteur 1"]
    assert "- Marie :\nBonjour." in rename_speakers(old, {"Locuteur 1": "Marie"})


def test_markers_are_not_a_speaker():
    text = markers_summary([(65.0, "décision"), (70.0, "")]) + "- Locuteur 1 :\nBonjour."
    assert "  [01:05]  décision\n  [01:10]\n" in text
    assert detect_speaker_labels(text) == ["Locuteur 1"]


def test_a_list_item_in_the_text_is_not_a_speaker():
    assert detect_speaker_labels("- acheter du pain\n- note : important") == []


def test_excerpt_surrounds_the_match():
    text = "mot " * 50 + "la décision finale " + "mot " * 50
    excerpt = search_excerpt(text, "DECISION", width=60)
    assert "décision" in excerpt
    assert excerpt.startswith("…") and excerpt.endswith("…")


def test_day_labels():
    today = datetime.date(2026, 3, 2)
    assert transcript.day_label("2026-03-02T08:00:00", today) == "Aujourd'hui"
    assert transcript.day_label("2026-03-01T23:59:00", today) == "Hier"
    assert transcript.day_label("2026-02-27T10:00:00", today) == "vendredi 27 février"
    assert transcript.day_label("2025-02-27T10:00:00", today) == "jeudi 27 février 2025"
    assert transcript.day_label("n'importe quoi", today) == "Date inconnue"


def test_exports_carry_full_dates():
    entry = {"ts": "2026-03-02T08:05:00", "mode": "meeting", "text": "Bonjour."}
    assert transcript.export_entry(entry, markdown=False) == "Bonjour."
    assert "## lundi 2 mars 2026 08:05" in transcript.export_entry(entry, markdown=True)
    exported = transcript.export_history([entry, entry], True, datetime.datetime(2026, 3, 3, 9))
    assert exported.count("### lundi 2 mars 2026") == 1


def test_durations():
    assert transcript.fmt_duration(45) == "45 s"
    assert transcript.fmt_duration(3600 + 120) == "1 h 02"
    assert transcript.fmt_ts(3725) == "62:05"
