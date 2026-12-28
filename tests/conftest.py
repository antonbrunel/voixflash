"""Aucun test n'ouvre le micro, ne charge de modèle, ni ne touche aux données de l'utilisateur."""

import os
import shutil
import tempfile

# Les chemins de l'application sont calculés à l'import : HOME change AVANT.
_HOME = tempfile.mkdtemp(prefix="voixflash-tests-")
os.environ["HOME"] = _HOME

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from voixflash import config, history  # noqa: E402

assert config.APP_HOME.startswith(_HOME)


def pytest_unconfigure():
    shutil.rmtree(_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def empty_home():
    """Chaque test part d'une installation neuve."""
    for path in (config.APP_HOME, config.TRANSCRIPTS_DIR):
        shutil.rmtree(path, ignore_errors=True)
    config.ensure_dirs()
    config.ensure_transcripts_dir()
    history.init()


@pytest.fixture
def settings():
    return dict(config.DEFAULT_CONFIG)


def segment(start, end, text):
    return SimpleNamespace(start=start, end=end, text=text)


class FakeModel:
    """Se comporte comme WhisperModel : un générateur de passages, et la langue détectée.

    `blocks` : les passages rendus à chaque appel successif."""

    def __init__(self, *blocks, language="fr", probability=0.99):
        self.blocks = list(blocks)
        self.language, self.probability = language, probability
        self.calls = []

    def transcribe(self, audio, **options):
        self.calls.append(options)
        block = self.blocks.pop(0) if self.blocks else []
        if isinstance(block, Exception):
            raise block
        return iter(block), SimpleNamespace(language=self.language,
                                            language_probability=self.probability)
