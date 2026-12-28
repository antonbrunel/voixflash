"""L'application entière, avec un faux micro, un faux moteur et aucun vrai clavier."""

import functools
import os
import re
import threading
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

    def build(model, wait_recovery=True):
        monkeypatch.setattr(app_module.engine, "Engine",
                            functools.partial(engine.Engine, loader=lambda name: model))
        app = app_module.VoixFlashApp()
        app.pasted = pasted
        wait_for(lambda: app.engine.usable and app.recorder.current is None
                 and app._commands.empty()
                 and not (wait_recovery and app._recovery.is_alive()))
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


# --------------------------------------------------------- ce qui ne doit pas se perdre --
LONG = [segment(i, i + 1, "Un mot de réunion. " * 20) for i in range(50)]


def meeting(app):
    app.toggle_meeting(app.meeting_item)
    wait_for(lambda: app.recorder.current.frames)
    app.toggle_meeting(app.meeting_item)


def slow_close(monkeypatch, app, seconds):
    """Un micro lent à se fermer. Renvoie l'événement qui le libère."""
    released, close = threading.Event(), app.recorder.close

    def slow(capture, *args, **options):
        released.wait(seconds)
        close(capture, *args, **options)
    monkeypatch.setattr(app.recorder, "close", slow)
    return released


def refuse(monkeypatch, folder, error):
    """Toute écriture dans `folder` échoue."""
    def refusing(path, mode="r", *args, **options):
        if str(path).startswith(folder) and mode != "r":
            raise error
        return open(path, mode, *args, **options)
    monkeypatch.setattr(app_module, "open", refusing, raising=False)


@pytest.fixture
def documents_refused():
    os.chmod(config.TRANSCRIPTS_DIR, 0)
    yield
    os.chmod(config.TRANSCRIPTS_DIR, 0o755)


def test_app_starts_and_explains_when_documents_is_refused(documents_refused, make, shown):
    app = make(FakeModel([segment(0, 1, "Bonjour.")]))
    assert [m for m in shown if "Documents" in m and "Fichiers et dossiers" in m]
    hold(app)
    finish(app)
    assert app.pasted == ["Bonjour."]


def test_app_starts_when_the_meeting_folder_is_unreadable(make, shown):
    os.chmod(config.MEETING_RAW_DIR, 0)
    try:
        make(FakeModel())
    finally:
        os.chmod(config.MEETING_RAW_DIR, 0o755)
    assert any("illisible" in message for message in shown)


def test_start_is_announced_even_while_macos_waits_for_an_answer(make, monkeypatch):
    answered = threading.Event()
    monkeypatch.setattr(app_module, "ensure_transcripts_dir", lambda: answered.wait(5))
    app = make(FakeModel(), wait_recovery=False)
    assert os.path.getsize(config.STARTED_PATH)
    assert app._recovery.is_alive() and not answered.is_set()
    answered.set()
    app._recovery.join()


def test_second_click_on_stop_does_not_cancel(make, monkeypatch):
    app = make(FakeModel([segment(i, i + 1, f"Phrase {i}.") for i in range(50)]))
    released = slow_close(monkeypatch, app, 5)
    meeting(app)
    pump(app)
    assert app.meeting_item.title == app_module.MEETING_STOPPING
    app.toggle_meeting(app.meeting_item)
    released.set()
    finish(app)
    assert "Phrase 49." in history.last("meeting")["text"]


def test_cancelled_meeting_keeps_its_audio_and_its_text(make, shown):
    app = make(FakeModel())
    app.toggle_meeting(app.meeting_item)
    wait_for(lambda: app.recorder.current.frames)

    def passages():
        yield segment(0, 1, "Début.")
        pump(app)
        assert app_module.CANCEL_JOB in app.meeting_item.title
        app.toggle_meeting(app.meeting_item)
        yield segment(1, 2, "Suite.")
        yield segment(2, 3, "Jamais.")
    app.engine._model.blocks = [passages()]
    app.toggle_meeting(app.meeting_item)
    # Le faux moteur joue ici la boucle principale : seul moment où le clic est possible.
    wait_for(lambda: app._job is None)
    pump(app)
    assert history.last("meeting")["text"] == "Début. Suite."
    [kept] = recorder.interrupted_meetings()
    assert not os.path.exists(kept.draft_path)
    assert any("conservé" in message for message in shown)


def test_long_text_can_still_be_copied_when_the_disk_is_full(make, shown, monkeypatch):
    app = make(FakeModel(LONG))
    monkeypatch.setattr(history, "add", lambda mode, text: {
        "id": None, "ts": "2026-01-01T10:00:00", "mode": mode, "text": text})
    refuse(monkeypatch, config.TRANSCRIPTS_DIR, OSError(28, "No space left on device"))
    shown.answers = [dialogs.CANCEL, dialogs.OK]         # « pas enregistré », puis Copier
    meeting(app)
    finish(app)
    assert "PAS dans l'historique" in shown[-1]
    copied = app.clipboard._board.stringForType_(clipboard_module.NSPasteboardTypeString)
    assert copied and copied.count("Un mot de réunion.") == 1000


def test_backup_that_stops_is_announced_during_the_meeting(make, shown):
    app = make(FakeModel())
    app.toggle_meeting(app.meeting_item)
    backup = app.recorder.current.backup

    class Full:
        def write(self, _block):
            raise OSError(28, "No space left on device")
    backup.close()
    backup._queue.put(b"\0\0")
    backup._queue.put(None)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "open", lambda *_a: Full(), raising=False)
        backup._write_loop()
    app._watch_recording(1)
    app._watch_recording(2)
    pump(app)
    assert sum("ne se sauvegarde plus" in message for message in shown) == 1


def test_stuck_microphone_does_not_block_the_next_dictation(make, monkeypatch):
    app = make(FakeModel([segment(0, 1, "Suivante.")]))
    released = slow_close(monkeypatch, app, 5)
    app._on_press(Key.alt_r)
    wait_for(lambda: app.recorder.current and app.recorder.current.stream)
    app._on_press(Key.esc)
    app._on_release(Key.alt_r)
    wait_for(lambda: app.recorder.current is None)
    app._on_press(Key.alt_r)
    wait_for(lambda: app.recorder.current and app.recorder.current.stream, seconds=2)
    released.set()
    time.sleep(HELD)
    app._on_release(Key.alt_r)
    wait_for(lambda: app.pasted)
    finish(app)
    assert app.pasted == ["Suivante."]


def test_stuck_microphone_does_not_block_the_transcription(make, monkeypatch):
    app = make(FakeModel([segment(0, 1, "Reçue.")]))
    released = slow_close(monkeypatch, app, 5)
    monkeypatch.setattr(app_module, "CLOSE_WAIT_S", 0.1)
    started = time.monotonic()
    hold(app)
    finish(app)
    released.set()
    assert app.pasted == ["Reçue."] and time.monotonic() - started < 4


def shape(app):
    return next(name for name, image in app._symbols.items() if image is app._icon_nsimage)


def test_choosing_the_same_quality_leaves_the_icon_ready(make):
    app = make(FakeModel())
    assert shape(app) == app_module.STATE_SYMBOLS["idle"]
    app._choose_quality(app.config["model"])
    wait_for(lambda: not app.engine.loading)
    pump(app)
    assert shape(app) == app_module.STATE_SYMBOLS["idle"]


def test_icon_shows_the_open_microphone_during_a_quality_change(make, monkeypatch):
    app = make(FakeModel([segment(0, 1, "Oui.")]))
    monkeypatch.setattr(engine, "model_is_cached", lambda name: True)
    app.toggle_meeting(app.meeting_item)
    app._choose_quality("tiny")
    pump(app)
    assert shape(app) == app_module.STATE_SYMBOLS["recording"]
    wait_for(lambda: app.engine.loaded == "tiny")
    pump(app)
    assert shape(app) == app_module.STATE_SYMBOLS["recording"]


def test_backup_that_cannot_be_erased_is_not_a_failed_transcription(make, shown, monkeypatch):
    app = make(FakeModel([segment(0, 1, "Texte.")]))

    def refused(_self):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(recorder.Backup, "discard", refused)
    meeting(app)
    finish(app)
    assert history.last("meeting")["text"] == "Texte."
    assert not any("échoué" in message for message in shown)


def test_draft_of_a_crashed_transcription_goes_to_the_history(make, shown):
    first = make(FakeModel())
    first.toggle_meeting(first.meeting_item)
    capture = first.recorder.detach()
    first.recorder.close(capture)
    config.save_text(capture.backup.draft_path, "déjà reconnu")
    make(FakeModel())
    assert history.last("meeting")["text"] == "déjà reconnu"
    assert not os.path.exists(capture.backup.draft_path)
    assert len(recorder.interrupted_meetings()) == 1            # l'audio, lui, est proposé
    assert any("réunion interrompue" in message for message in shown)
