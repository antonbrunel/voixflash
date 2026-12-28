"""L'application entière, avec un faux micro, un faux moteur et aucun vrai clavier."""

import functools
import os
import re
import time

import pytest
from conftest import FakeModel, segment
from pynput.keyboard import Key
from test_audio import mic  # noqa: F401

from voixflash import app as app_module
from voixflash import clipboard as clipboard_module
from voixflash import config, dialogs, engine, guide, history, hotkeys, macos, recorder

HELD = 0.5


class FakeListener:
    daemon = True

    def __init__(self, on_press, on_release):
        self.on_press, self.on_release = on_press, on_release

    def start(self):
        pass

    stop = start

    def is_alive(self):
        return True

    def revive(self):
        return False


@pytest.fixture
def shown(monkeypatch):
    """Messages affichés. `shown.answers` : réponses aux fenêtres, dans l'ordre."""
    class Shown(list):
        answers = []
    shown = Shown()

    def alert(title, message, **_options):
        shown.append(f"{title} | {message}")
        return shown.answers.pop(0) if shown.answers else dialogs.CANCEL

    def edit(title, message, text, buttons):
        shown.append(f"{title} | {text}")
        return shown.answers.pop(0) if shown.answers else (None, text)
    monkeypatch.setattr(dialogs, "alert", alert)
    monkeypatch.setattr(dialogs, "edit", edit)
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: shown.answers.pop(0))
    return shown


@pytest.fixture
def make(monkeypatch, mic, shown):  # noqa: F811
    monkeypatch.setattr(hotkeys, "KeyListener", FakeListener)
    monkeypatch.setattr(macos, "accessibility_trusted", lambda: True)
    monkeypatch.setattr(macos, "app_to_front", lambda: None)
    monkeypatch.setattr(macos, "run", lambda *a, **k: None)
    monkeypatch.setattr(macos.Sounds, "play", lambda self, which: None)
    monkeypatch.setattr(app_module, "RELEASE_TAIL_S", 0)
    pasted = []
    board = clipboard_module.NSPasteboard.pasteboardWithUniqueName()

    def press_paste(_code):
        pasted.append(board.stringForType_(clipboard_module.NSPasteboardTypeString))
    monkeypatch.setattr(app_module, "Clipboard",
                        functools.partial(clipboard_module.Clipboard, board, press_paste))

    def build(model):
        monkeypatch.setattr(app_module.engine, "Engine",
                            functools.partial(engine.Engine, loader=lambda name: model))
        app = app_module.VoixFlashApp()
        app.pasted = pasted
        wait_for(lambda: app.engine.usable and app.recorder.current is None
                 and app._commands.empty())
        pump(app)
        return app
    yield build
    board.releaseGlobally()


def pump(app):
    """Joue ce que la boucle principale exécuterait."""
    while not (app._ui.empty() and app._dialogs.empty()):
        for pending in (app._ui, app._dialogs):
            while not pending.empty():
                func, args = pending.get_nowait()
                func(*args)


def wait_for(condition, seconds=5):
    limit = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < limit, "délai dépassé"
        time.sleep(0.01)


def finish(app):
    wait_for(lambda: app._job is None and app.recorder.current is None)
    pump(app)


def hold(app, key=Key.alt_r, seconds=HELD):
    app._on_press(key)
    wait_for(lambda: app.recorder.current is None or app.recorder.current.stream is not None)
    time.sleep(seconds)
    app._on_release(key)
    wait_for(app._commands.empty)


def titles(menu):
    return [title for title in menu if not title.startswith("separator")]


def test_dictation_from_key_to_cursor(make):
    app = make(FakeModel([segment(0, 1, " Euh, bonjour.")]))
    hold(app)
    finish(app)
    assert app.pasted == ["Bonjour."]
    assert history.last("flash")["text"] == "Bonjour."
    assert any("Bonjour." in title for title in titles(app.history_menu))


def test_escape_throws_the_dictation_away(make):
    app = make(FakeModel([segment(0, 1, "Non.")]))
    app._on_press(Key.alt_r)
    wait_for(lambda: app.recorder.current is not None)
    app._on_press(Key.esc)
    finish(app)
    assert app.pasted == [] and history.recent() == []


def test_meeting_with_marks_is_saved_then_its_audio_erased(make, shown):
    app = make(FakeModel([segment(0, 1, "On valide.")]))
    app.toggle_meeting(app.meeting_item)
    assert app.meeting_item.title == app_module.MEETING_STOP
    app._on_press(Key.alt_r)                       # pose un repère au lieu de dicter
    app._on_release(Key.alt_r)
    assert len(recorder.interrupted_meetings()) == 1
    app.toggle_meeting(app.meeting_item)
    finish(app)
    text = history.last("meeting")["text"]
    assert "On valide." in text and "[00:00]" in text
    assert recorder.interrupted_meetings() == []
    assert app.meeting_item.title == app_module.MEETING_START
    assert "On valide." in shown[-1]
    assert app.pasted == []


def test_meeting_audio_is_kept_when_the_text_cannot_be_saved(make, shown, monkeypatch):
    app = make(FakeModel([segment(0, 1, "On valide.")]))
    monkeypatch.setattr(history, "add", lambda mode, text: {
        "id": None, "ts": "2026-01-01T10:00:00", "mode": mode, "text": text})
    app.toggle_meeting(app.meeting_item)
    app.toggle_meeting(app.meeting_item)
    finish(app)
    assert len(recorder.interrupted_meetings()) == 1
    assert any("historique" in message for message in shown)


def test_meeting_audio_is_kept_when_transcription_fails(make, shown):
    app = make(FakeModel(RuntimeError("mémoire")))
    app.toggle_meeting(app.meeting_item)
    app.toggle_meeting(app.meeting_item)
    finish(app)
    assert len(recorder.interrupted_meetings()) == 1
    assert any("conservé" in message for message in shown)


def test_failed_dictation_does_not_promise_a_recording(make, shown):
    app = make(FakeModel(RuntimeError("mémoire")))
    hold(app)
    finish(app)
    assert any("a échoué" in message for message in shown)
    assert not any("conservé" in message for message in shown)


def test_interrupted_meeting_is_transcribed_at_the_next_start(make, shown):
    first = make(FakeModel())
    first.toggle_meeting(first.meeting_item)
    first.recorder.current.mark(1.0, "budget")
    first.recorder.close(first.recorder.detach())       # quitté sans transcrire
    shown.answers = [dialogs.OK]
    second = make(FakeModel([segment(0, 1, "Retrouvée.")]))
    finish(second)
    text = history.last("meeting")["text"]
    assert "Retrouvée." in text and "budget" in text
    assert recorder.interrupted_meetings() == []


def test_cancelled_naming_changes_nothing_and_an_empty_name_is_skipped(make, shown):
    app = make(FakeModel())
    original = "- Locuteur 1 :\nUn.\n\n- Locuteur 2 :\nDeux."
    entry = history.add("meeting", original)
    shown.answers = ["Marie", None]
    app.name_last_meeting_speakers(None)
    assert history.get(entry["id"])["text"] == original
    shown.answers = ["", "Marie"]
    app.name_last_meeting_speakers(None)
    assert history.get(entry["id"])["text"] == "- Locuteur 1 :\nUn.\n\n- Marie :\nDeux."


def test_damaged_vocabulary_is_not_overwritten(make, shown):
    app = make(FakeModel())
    with open(config.VOCAB_PATH, "w", encoding="utf-8") as f:
        f.write('{"mots": ["Zola",]}')
    app.add_word(None)
    assert "abîmé" in shown[-1]
    with open(config.VOCAB_PATH, encoding="utf-8") as f:
        assert "Zola" in f.read()


def test_forgotten_recordings_stop_by_themselves(make, monkeypatch):
    app = make(FakeModel([segment(0, 1, "Oubliée.")]))
    app._on_press(Key.alt_r)
    wait_for(lambda: app.recorder.current is not None and app.recorder.current.stream)
    monkeypatch.setattr(app_module, "MAX_HELD_S", 0)
    app._watch_recording(1)
    finish(app)
    assert app.pasted == ["Oubliée."]
    assert not app.ptt.active


def test_long_meeting_is_also_written_to_a_file(make, shown):
    app = make(FakeModel())
    app._show_transcript(history.add("meeting", "Un mot. " * 1000))
    [name] = os.listdir(config.TRANSCRIPTS_DIR)
    assert name.startswith("reunion_") and name in shown[-1]


@pytest.mark.parametrize(("clicked", "meaning"), [
    (1, dialogs.OK), (0, dialogs.CANCEL), (-1, dialogs.OTHER),
    (1000, dialogs.OK), (1001, dialogs.OTHER), (1002, dialogs.CANCEL), (1003, dialogs.CANCEL),
])
def test_buttons_mean_the_same_on_every_macos(monkeypatch, clicked, meaning):
    monkeypatch.setattr(dialogs, "app_to_front", lambda: None)
    monkeypatch.setattr(dialogs.rumps, "alert", lambda **_options: clicked)
    assert dialogs.alert("t", "m", ok="Oui", cancel="Non", other="Autre") == meaning


def test_settings_are_saved(make):
    app = make(FakeModel())
    app._choose_hotkey("f5")
    app._choose_language("auto")
    saved = config.load_config()
    assert (saved["hotkey"], saved["hotkey_label"], saved["language"]) == ("f5", "F5", "auto")
    assert app.ptt.target == Key.f5


def test_system_information_contains_no_dictated_text(make):
    app = make(FakeModel())
    history.add("flash", "motsecret")
    config.save_json(config.VOCAB_PATH, {"mots": ["Mirabelle"], "corrections": {}})
    app.copy_system_info(None)
    block = app.clipboard._board.stringForType_(clipboard_module.NSPasteboardTypeString)
    assert "Micro de test" in block
    assert "motsecret" not in block and "Mirabelle" not in block


def test_guide_names_menu_lines_that_exist(make):
    app = make(FakeModel())

    def walk(menu):
        for title, entry in menu.items():
            yield title
            if getattr(entry, "_menu", None) is not None:
                yield from walk(entry)
    lines = " ".join(walk(app.menu))
    text = " ".join(guide.guide_text(app.config).split())
    for name in re.findall(r"« Réunions › ([^»…]+?)…? »", text):
        assert name in lines, name
    assert max(map(len, guide.guide_text(app.config).split("\n"))) <= 78
