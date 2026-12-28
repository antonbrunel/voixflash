"""Réglages, journaux, historique."""

import datetime
import json
import os
import sqlite3

import pytest

from voixflash import config, history


@pytest.mark.parametrize("content", ["", "{", "[]", "null", '"texte"'])
def test_damaged_config_gives_the_defaults(content):
    with open(config.CONFIG_PATH, "w", encoding="utf-8") as f:
        f.write(content)
    assert config.load_config() == config.DEFAULT_CONFIG


def test_config_keeps_valid_values_and_ignores_wrong_types():
    config.save_json(config.CONFIG_PATH, {"model": "tiny", "beam_size": "cinq",
                                          "sounds_enabled": 1, "inconnu": 1})
    loaded = config.load_config()
    assert loaded["model"] == "tiny"
    assert loaded["beam_size"] == 5
    assert loaded["sounds_enabled"] is True


def test_failed_save_keeps_the_previous_file():
    path = config.CONFIG_PATH
    assert config.save_json(path, {"a": 1})
    assert not config.save_json(path, {"a": object()})
    assert config.load_json(path, {}) == {"a": 1}
    assert not [n for n in os.listdir(config.APP_HOME) if n.endswith(".tmp")]


def test_logs_are_trimmed_in_place():
    now = datetime.datetime(2026, 3, 20)
    with open(config.DIAG_PATH, "w", encoding="utf-8") as f:
        f.write("2026-03-01T10:00:00 vieux\n2026-03-19T10:00:00 récent\n")
    with open(config.LOG_PATH, "w", encoding="utf-8") as f:
        f.write("ligne\n" * (config.LOG_MAX_BYTES // 6 + 10))
    inode = os.stat(config.LOG_PATH).st_ino
    config.trim_logs(now)
    with open(config.DIAG_PATH, encoding="utf-8") as f:
        assert f.read() == "2026-03-19T10:00:00 récent\n"
    assert os.path.getsize(config.LOG_PATH) <= config.LOG_MAX_BYTES // 2
    assert os.stat(config.LOG_PATH).st_ino == inode      # launchd y écrit encore
    with open(config.LOG_PATH, encoding="utf-8") as f:
        assert f.readline() == "ligne\n"


def test_history_round_trip():
    first = history.add("flash", "Bonjour à tous")
    history.add("meeting", "Réunion de rentrée")
    assert history.get(first["id"])["text"] == "Bonjour à tous"
    assert [e["mode"] for e in history.recent()] == ["meeting", "flash"]
    assert history.last("flash")["id"] == first["id"]
    assert history.last("import") is None
    assert history.update_text(first["id"], "Bonsoir")
    assert history.search("bonjour") == []
    assert history.search("bonsoir")[0]["id"] == first["id"]
    assert history.delete(first["id"])
    assert history.get(first["id"]) is None


@pytest.mark.parametrize("fts", [True, False])
def test_search(fts, monkeypatch):
    monkeypatch.setattr(history, "_fts_available", fts)
    history.add("flash", "La réunion est à 100% confirmée")
    history.add("flash", "Rien à voir")
    assert len(history.search("réunion confirm")) == 1
    assert history.search('" OR * (') == []
    assert history.search("_") == []


def test_search_ignores_accents():
    history.add("flash", "La réunion")
    assert history.fts_available()
    assert len(history.search("REUNION")) == 1


def test_dictations_never_push_meetings_out(monkeypatch):
    monkeypatch.setattr(history, "HISTORY_KEEP", 3)
    meeting = history.add("meeting", "importante")
    for i in range(10):
        history.add("flash", f"dictée {i}")
    assert history.get(meeting["id"]) is not None
    assert len(history.everything()) == 4


def test_failed_write_is_reported(monkeypatch):
    with sqlite3.connect(history.HISTORY_DB) as conn:
        conn.execute("DROP TABLE entries")
    conn.close()
    assert history.add("meeting", "texte")["id"] is None


def test_cleared_text_leaves_the_file():
    history.add("flash", "motdepassesecret")
    assert history.clear()
    assert history.everything() == []
    with open(history.HISTORY_DB, "rb") as f:
        assert b"motdepassesecret" not in f.read()


def test_legacy_json_is_imported_once():
    with open(history.LEGACY_JSON, "w", encoding="utf-8") as f:
        json.dump([{"ts": "2025-01-01T10:00:00", "mode": "flash", "text": "ancien"}, {"x": 1}], f)
    history.init()
    history.init()
    assert [e["text"] for e in history.everything()] == ["ancien"]
    assert os.path.exists(history.LEGACY_JSON + ".bak")


def test_deleted_words_leave_the_search_index_and_the_old_copy():
    entry = history.add("meeting", "Bonjour zanzibarcode")
    history.add("flash", "autre")
    with open(history.LEGACY_BACKUP, "w", encoding="utf-8") as f:
        f.write("zanzibarcode")
    assert history.delete(entry["id"])
    with open(history.HISTORY_DB, "rb") as f:
        assert b"zanzibarcode" not in f.read()
    assert not os.path.exists(history.LEGACY_BACKUP)
    assert len(history.search("autre")) == 1


def test_cleared_history_does_not_come_back_from_the_old_format():
    for path in (history.LEGACY_JSON, history.LEGACY_BACKUP):
        with open(path, "w", encoding="utf-8") as f:
            json.dump([{"ts": "2025-01-01T10:00:00", "mode": "flash", "text": "ancien"}], f)
    assert history.clear()
    history.init()
    assert history.everything() == []
    assert not os.path.exists(history.LEGACY_BACKUP)


def test_text_logged_by_old_versions_is_removed():
    with open(config.LOG_PATH, "w", encoding="utf-8") as f:
        f.write("2026-01-01T10:00:00  avant\n"
                "2026-01-01T10:00:01  Transcription écartée (probable hallucination) : 'secret'\n"
                "2026-01-01T10:00:02  après\n")
    inode = os.stat(config.LOG_PATH).st_ino
    config.trim_logs()
    with open(config.LOG_PATH, encoding="utf-8") as f:
        assert [line.split()[-1] for line in f] == ["avant", "après"]
    assert os.stat(config.LOG_PATH).st_ino == inode


def test_full_disk_keeps_the_previous_text(monkeypatch):
    path = os.path.join(config.APP_HOME, "brouillon.txt")
    assert config.save_text(path, "début")

    def full(*_args):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "replace", full)
    assert not config.save_text(path, "début et suite")
    with open(path, encoding="utf-8") as f:
        assert f.read() == "début"


def test_refused_folder_does_not_stop_the_app(monkeypatch):
    def refused(*_args, **_options):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "makedirs", refused)
    config.ensure_dirs()
