"""Mise en forme des transcriptions : paragraphes, locuteurs, repères, dates, exports."""

import datetime
import re
from collections.abc import Iterable, Sequence
from typing import Any

from voixflash.text import strip_accents

Turn = tuple[float, float, int]       # (début, fin, locuteur)


# ------------------------------------------------------------------ durées et dates --
def fmt_ts(seconds: float) -> str:
    """Horodatage mm:ss (les minutes dépassent 59 au-delà d'une heure)."""
    seconds = int(seconds or 0)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def fmt_duration(seconds: float) -> str:
    """« 45 s », « 12 min » ou « 1 h 23 »."""
    seconds = int(seconds or 0)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d}"


def per_audio_minute(elapsed: float, audio_seconds: float) -> str:
    """Rythme mesuré du moteur, pour le journal : « (14 s par minute d'audio) »."""
    if not audio_seconds or audio_seconds < 1:
        return ""
    return f" ({elapsed / audio_seconds * 60:.0f} s par minute d'audio)"


FRENCH_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
FRENCH_MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet",
                 "août", "septembre", "octobre", "novembre", "décembre")


def parse_ts(ts: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def day_label(ts: str, today: datetime.date | None = None) -> str:
    """« Aujourd'hui », « Hier », ou « lundi 8 septembre »."""
    moment = parse_ts(ts)
    if moment is None:
        return "Date inconnue"
    today = today or datetime.date.today()
    days = (today - moment.date()).days
    if days == 0:
        return "Aujourd'hui"
    if days == 1:
        return "Hier"
    label = f"{FRENCH_DAYS[moment.weekday()]} {moment.day} {FRENCH_MONTHS[moment.month - 1]}"
    return label if moment.year == today.year else f"{label} {moment.year}"


def clock_label(ts: str) -> str:
    moment = parse_ts(ts)
    return moment.strftime("%H:%M") if moment else "--:--"


def mode_label(mode: str) -> str:
    return "Réunion" if mode == "meeting" else "Dictée"


def search_excerpt(text: str, query: str, width: int = 100) -> str:
    """Extrait pris autour du premier terme trouvé, pas le début de l'entrée."""
    flat = " ".join((text or "").split())
    folded = strip_accents(flat).lower()
    found = [p for t in query.split() if any(c.isalnum() for c in t)
             and (p := folded.find(strip_accents(t).lower())) != -1]
    if not found or len(flat) <= width:
        return flat[:width] + ("…" if len(flat) > width else "")
    start = max(0, min(found) - width // 3)
    if start > 0:
        start = flat.rfind(" ", 0, start + 1) + 1      # frontière de mot
    return (("…" if start > 0 else "") + flat[start:start + width]
            + ("…" if start + width < len(flat) else ""))


# ----------------------------------------------------------------------- locuteurs --
# Le texte enregistré EST le document : on renomme les locuteurs directement dedans.
# Les transcriptions antérieures à 1.7 emploient un tiret cadratin (U+2014).
_SPEAKER_LINE_RE = re.compile(r"^[-\u2014] (\S.*?) ?:[ \t]*$", re.MULTILINE)
MARKERS_TITLE = "Repères posés pendant la réunion"


def speaker_header(label: str) -> str:
    return f"- {label} :"


def detect_speaker_labels(text: str) -> list[str]:
    """Étiquettes de locuteurs présentes, dans l'ordre d'apparition."""
    labels = dict.fromkeys(m[1] for m in _SPEAKER_LINE_RE.finditer(text or ""))
    labels.pop(MARKERS_TITLE, None)     # ancien en-tête des repères, qui avait un tiret
    return list(labels)


def rename_speakers(text: str, mapping: dict[str, str]) -> str:
    """Renomme les locuteurs. Donner le même nom à deux étiquettes les fusionne.

    Avec un `mapping` vide, retire seulement les en-têtes répétés à la suite."""
    out: list[str] = []
    current = None
    for line in text.split("\n"):
        match = _SPEAKER_LINE_RE.match(line)
        if match and match[1] != MARKERS_TITLE:
            name = mapping.get(match[1], match[1])
            if name == current:
                continue               # même personne qu'au-dessus : en-tête inutile
            current = name
            line = speaker_header(name)
        out.append(line)
    return "\n".join(out)


def _speaker_at(start: float, end: float, turns: Sequence[Turn]) -> int:
    """Locuteur qui recouvre le plus [start, end], sinon le plus proche dans le temps.

    Sans ce repli, un passage tombé dans un trou de la segmentation se lirait comme un
    participant supplémentaire qui n'existe pas."""
    def overlap(turn: Turn) -> float:
        return min(end, turn[1]) - max(start, turn[0])      # négatif = distance

    return max(turns, key=overlap)[2]


def smooth_speaker_flips(labels: Sequence[int]) -> list[int]:
    """Rend à A le B isolé de « A A B A A » : presque toujours un « oui » mal attribué."""
    out = list(labels)
    for i in range(1, len(out) - 1):
        if out[i - 1] == out[i + 1] != out[i]:
            out[i] = out[i - 1]
    return out


# ---------------------------------------------------------------------- paragraphes --
PARAGRAPH_GAP_S = 2.0        # blanc entre deux passages qui ouvre un paragraphe
PARAGRAPH_MAX_CHARS = 600    # au-delà, on coupe à la première phrase terminée
SILENCE_MARK_S = 20.0        # blanc signalé dans le texte


def format_transcript(segments: Iterable[Any], turns: Sequence[Turn] | None = None,
                      timestamps: bool = False, offset: float = 0.0) -> str:
    """Texte d'une réunion en paragraphes, avec un en-tête à chaque changement de locuteur.

    `segments` : passages de Whisper (.start, .end, .text). `turns` : prises de parole,
    ou None sans séparation. `offset` : position du bloc dans le fichier complet, ajoutée
    aux horodatages affichés (segments et turns sont en temps local au bloc)."""
    usable = [s for s in segments if s.text.strip()]
    speakers: list[int] = []
    if turns:
        speakers = smooth_speaker_flips([_speaker_at(s.start, s.end, turns) for s in usable])

    blocks: list[str] = []
    buffer: list[str] = []
    para_start = 0.0

    def flush() -> None:
        if buffer:
            prefix = f"[{fmt_ts(para_start + offset)}] " if timestamps else ""
            blocks.append(prefix + " ".join(buffer))
            buffer.clear()

    for i, seg in enumerate(usable):
        gap = seg.start - usable[i - 1].end if i else 0.0
        new_speaker = bool(speakers) and (i == 0 or speakers[i] != speakers[i - 1])
        long_enough = (sum(len(b) + 1 for b in buffer) >= PARAGRAPH_MAX_CHARS
                       and buffer[-1][-1] in ".!?…")
        if new_speaker or gap >= PARAGRAPH_GAP_S or long_enough:
            flush()
        if gap >= SILENCE_MARK_S:
            blocks.append(f"[silence de {fmt_duration(gap)}]")
        if new_speaker:
            blocks.append(speaker_header(f"Locuteur {speakers[i] + 1}"))
        if not buffer:
            para_start = seg.start
        buffer.append(seg.text.strip())
    flush()

    # Un en-tête reste collé à ce qu'il introduit ; le reste est séparé d'une ligne vide.
    text = ""
    for i, block in enumerate(blocks):
        after_header = i > 0 and _SPEAKER_LINE_RE.match(blocks[i - 1])
        text += ("" if i == 0 else "\n" if after_header else "\n\n") + block
    return text


def markers_summary(marks: Sequence[tuple[float, str]]) -> str:
    """Repères posés à la main, listés en tête : c'est ce qu'on cherche en premier."""
    if not marks:
        return ""
    lines = [f"  [{fmt_ts(moment)}]" + (f"  {note}" if note else "") for moment, note in marks]
    return "\n".join([f"{MARKERS_TITLE} :", *lines]) + "\n\n"


# -------------------------------------------------------------------------- exports --
# Date complète partout : « Hier » serait faux dès le lendemain dans un fichier conservé.
def _full_date(ts: str) -> str:
    return day_label(ts, today=datetime.date.min)


def export_entry(entry: dict[str, Any], markdown: bool) -> str:
    if not markdown:
        return str(entry["text"])
    return (f"# {mode_label(entry['mode'])}\n\n"
            f"## {_full_date(entry['ts'])} {clock_label(entry['ts'])}\n\n{entry['text']}\n")


def export_history(entries: Sequence[dict[str, Any]], markdown: bool,
                   now: datetime.datetime) -> str:
    if not markdown:
        return "".join(f"--- {e['ts']}  [{mode_label(e['mode']).upper()}] ---\n{e['text']}\n\n"
                       for e in entries)
    out = [f"# Historique VoixFlash\n\n## Exporté le {now:%d/%m/%Y} à {now:%H:%M}\n\n"]
    day = None
    for e in entries:
        label = _full_date(e["ts"])
        if label != day:
            day = label
            out.append(f"\n### {label}\n\n")
        out.append(f"**{clock_label(e['ts'])} · {mode_label(e['mode'])}**\n\n{e['text']}\n\n")
    return "".join(out)
