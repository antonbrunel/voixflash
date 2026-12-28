"""Historique des transcriptions : une base SQLite locale, avec recherche plein texte.

Chaque opération ouvre une connexion courte : c'est sûr depuis n'importe quel thread."""

import contextlib
import datetime
import json
import os
import sqlite3
from collections.abc import Iterator
from typing import Any

from voixflash.config import APP_HOME, log

HISTORY_DB = os.path.join(APP_HOME, "history.db")
LEGACY_JSON = os.path.join(APP_HOME, "history.json")   # format des toutes premières versions
LEGACY_BACKUP = LEGACY_JSON + ".bak"
# Entrées conservées POUR CHAQUE type : mille dictées courtes ne doivent pas chasser les
# réunions de l'historique.
HISTORY_KEEP = 1000

Entry = dict[str, Any]       # id, ts, mode ("flash" ou "meeting"), text
_COLUMNS = "id, ts, mode, text"

# FTS5 dépend du SQLite embarqué ; sans lui, la recherche se rabat sur LIKE.
_fts_available = False


@contextlib.contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(HISTORY_DB, timeout=5.0)
    try:
        # Efface réellement le texte supprimé au lieu de le laisser dans les pages libres.
        conn.execute("PRAGMA secure_delete = ON")
        with conn:                     # commit, ou rollback si exception
            yield conn
    finally:
        conn.close()


def _entries(rows: list[tuple[Any, ...]]) -> list[Entry]:
    return [dict(zip(("id", "ts", "mode", "text"), r, strict=True)) for r in rows]


def init() -> None:
    """Crée la base et l'index de recherche, puis importe l'ancien history.json."""
    global _fts_available
    try:
        with _db() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS entries ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts TEXT NOT NULL, mode TEXT NOT NULL, text TEXT NOT NULL)")
    except sqlite3.Error as e:
        log(f"historique (table) : {e}")

    # Transaction à part : un SQLite sans FTS5 ne doit pas compromettre la table.
    # L'index ne duplique pas le texte (content='entries'), des déclencheurs le tiennent à
    # jour, et « rebuild » le répare à chaque démarrage. « reunion » trouve « Réunion ».
    try:
        with _db() as conn:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5("
                " text, content='entries', content_rowid='id',"
                " tokenize='unicode61 remove_diacritics 2')")
            add = "INSERT INTO entries_fts(rowid, text) VALUES (new.id, new.text);"
            remove = ("INSERT INTO entries_fts(entries_fts, rowid, text)"
                      " VALUES ('delete', old.id, old.text);")
            for name, event, body in (("entries_ai", "INSERT", add),
                                      ("entries_ad", "DELETE", remove),
                                      ("entries_au", "UPDATE", remove + add)):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON entries"
                             f" BEGIN {body} END")
            conn.execute("INSERT INTO entries_fts(entries_fts) VALUES ('rebuild')")
        _fts_available = True
    except sqlite3.Error as e:
        _fts_available = False
        log(f"recherche FTS5 indisponible, repli sur un balayage simple : {e}")

    _import_legacy_json()


def fts_available() -> bool:
    return _fts_available


def _import_legacy_json() -> None:
    """Verse history.json dans la base, puis l'archive en .bak. Au moindre doute (fichier
    illisible, base déjà remplie), le fichier reste en place et rien n'est perdu."""
    if not os.path.exists(LEGACY_JSON):
        return
    try:
        with open(LEGACY_JSON, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("une liste est attendue")
        rows = [(e.get("ts", ""), e.get("mode", "flash"), e["text"])
                for e in data if isinstance(e, dict) and e.get("text")]
        with _db() as conn:
            if conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]:
                log("history.json conservé : la base contient déjà des entrées.")
                return
            conn.executemany("INSERT INTO entries (ts, mode, text) VALUES (?, ?, ?)", rows)
        os.replace(LEGACY_JSON, LEGACY_BACKUP)
        log(f"Historique importé depuis history.json : {len(rows)} entrées.")
    except (OSError, ValueError, sqlite3.Error) as e:
        log(f"history.json conservé, import impossible : {e}")


def add(mode: str, text: str) -> Entry:
    """Ajoute une entrée. En cas d'échec, `id` vaut None : l'appelant doit alors garder
    toute autre copie du texte ou de l'audio."""
    entry: Entry = {"id": None, "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                    "mode": mode, "text": text}
    try:
        with _db() as conn:
            new_id = conn.execute("INSERT INTO entries (ts, mode, text) VALUES (?, ?, ?)",
                                  (entry["ts"], mode, text)).lastrowid
            conn.execute(
                "DELETE FROM entries WHERE mode = ? AND id NOT IN"
                " (SELECT id FROM entries WHERE mode = ? ORDER BY id DESC LIMIT ?)",
                (mode, mode, HISTORY_KEEP))
        entry["id"] = new_id           # seulement une fois la transaction validée
    except sqlite3.Error as e:
        log(f"historique (ajout) : {e}")
    return entry


def _select(clause: str, params: tuple[Any, ...] = ()) -> list[Entry]:
    try:
        with _db() as conn:
            return _entries(conn.execute(
                f"SELECT {_COLUMNS} FROM entries {clause}", params).fetchall())
    except sqlite3.Error as e:
        log(f"historique (lecture) : {e}")
        return []


def recent(limit: int = 15) -> list[Entry]:
    """Les entrées les plus récentes, la dernière d'abord."""
    return _select("ORDER BY id DESC LIMIT ?", (limit,))


def everything() -> list[Entry]:
    return _select("ORDER BY id ASC")


def get(entry_id: int) -> Entry | None:
    return next(iter(_select("WHERE id = ?", (entry_id,))), None)


def last(mode: str) -> Entry | None:
    return next(iter(_select("WHERE mode = ? ORDER BY id DESC LIMIT 1", (mode,))), None)


def search(query: str, limit: int = 30) -> list[Entry]:
    """Entrées contenant tous les mots de la requête, par début de mot."""
    terms = [t for t in query.split() if any(c.isalnum() for c in t)]
    if not terms:
        return []
    if _fts_available:
        # Entre guillemets, un terme perd toute syntaxe FTS ; « * » cherche par préfixe.
        match = " ".join('"' + t.replace('"', '""') + '"*' for t in terms)
        return _select("JOIN (SELECT rowid AS hit, rank FROM entries_fts"
                       " WHERE entries_fts MATCH ? ORDER BY rank LIMIT ?)"
                       " ON hit = entries.id ORDER BY rank", (match, limit))
    escaped = [t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for t in terms]
    clause = " AND ".join(["text LIKE ? ESCAPE '\\'"] * len(terms))
    return _select(f"WHERE {clause} ORDER BY id DESC LIMIT ?",
                   (*(f"%{t}%" for t in escaped), limit))


def _write(sql: str, params: tuple[Any, ...] = ()) -> bool:
    try:
        with _db() as conn:
            conn.execute(sql, params)
        return True
    except sqlite3.Error as e:
        log(f"historique (écriture) : {e}")
        return False


def update_text(entry_id: int, text: str) -> bool:
    """Remplace le texte d'une entrée (nommage des locuteurs uniquement : une correction
    à la main crée une nouvelle entrée, pour garder l'original)."""
    return _write("UPDATE entries SET text = ? WHERE id = ?", (text, entry_id))


def _erase_traces(*files: str) -> bool:
    """Efface les mots supprimés des autres endroits où ils restent : l'index de recherche,
    qui ne fait que les marquer comme supprimés, et les copies de l'ancien format."""
    done = not _fts_available or _write(
        "INSERT INTO entries_fts(entries_fts) VALUES ('rebuild')")
    for path in files:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            log(f"historique (ancienne copie) : {e}")
            done = False
    return done


def delete(entry_id: int) -> bool:
    return (_write("DELETE FROM entries WHERE id = ?", (entry_id,))
            and _erase_traces(LEGACY_BACKUP))       # déjà en base : rien d'autre n'est perdu


def clear() -> bool:
    """Vide l'historique. history.json aussi, sinon il serait réimporté au démarrage."""
    if not _write("DELETE FROM entries"):
        return False
    done = _erase_traces(LEGACY_JSON, LEGACY_BACKUP)
    try:
        # Hors transaction : VACUUM l'exige.
        conn = sqlite3.connect(HISTORY_DB, timeout=5.0, isolation_level=None)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
    except sqlite3.Error as e:
        log(f"historique (compactage) : {e}")
    return done
