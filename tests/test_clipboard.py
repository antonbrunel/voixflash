"""Sur un presse-papiers à part : celui de l'utilisateur n'est jamais touché."""

import pytest
from AppKit import NSData, NSPasteboard, NSPasteboardItem, NSPasteboardTypeString

from voixflash import clipboard as module
from voixflash.clipboard import Clipboard

PNG = "public.png"


@pytest.fixture
def board():
    board = NSPasteboard.pasteboardWithUniqueName()
    yield board
    board.releaseGlobally()


@pytest.fixture
def clip(board, monkeypatch):
    """La restauration est déclenchée à la main (`clip.fire()`), pas par le temps."""
    timers = []

    class Timer:
        def __init__(self, _delay, func, args):
            self.func, self.args = func, args

        def start(self):
            timers.append(self)
    monkeypatch.setattr(module.threading, "Timer", Timer)
    clip = Clipboard(board, press_paste=lambda code: pasted.append(text_of(board)))
    clip.pasted = pasted = []
    clip.fire = lambda: [t.func(*t.args) for t in timers]
    return clip


def text_of(board):
    return board.stringForType_(NSPasteboardTypeString)


def test_text_is_pasted_then_the_original_comes_back(board, clip):
    clip.copy("original")
    assert clip.paste("dictée", restore=True)
    assert clip.pasted == ["dictée"]
    assert "org.nspasteboard.TransientType" in board.types()
    clip.fire()
    assert text_of(board) == "original"


def test_an_image_comes_back_too(board, clip):
    item = NSPasteboardItem.alloc().init()
    item.setData_forType_(NSData.dataWithBytes_length_(b"image", 5), PNG)
    board.clearContents()
    board.writeObjects_([item])
    clip.paste("dictée", restore=True)
    clip.fire()
    assert bytes(board.dataForType_(PNG)) == b"image"
    assert text_of(board) is None


def test_two_dictations_in_a_row_restore_the_real_original(board, clip):
    clip.copy("original")
    clip.paste("une", restore=True)
    clip.paste("deux", restore=True)
    clip.fire()
    assert text_of(board) == "original"


def test_a_copy_made_meanwhile_wins(board, clip):
    clip.copy("original")
    clip.paste("dictée", restore=True)
    board.clearContents()
    board.setString_forType_("copie récente", NSPasteboardTypeString)
    clip.fire()
    assert text_of(board) == "copie récente"


def test_without_restore_the_dictation_stays(board, clip):
    clip.copy("original")
    clip.paste("dictée", restore=False)
    clip.fire()
    assert text_of(board) == "dictée"


def test_no_keystroke_when_the_clipboard_refuses(clip, monkeypatch):
    monkeypatch.setattr(clip, "_write_transient", lambda text: False)
    assert not clip.paste("dictée", restore=True)
    assert clip.pasted == []
