"""Fenêtres modales. Thread principal uniquement : toutes bloquent jusqu'au clic.

Les notifications macOS ne marchent pas hors d'une app empaquetée, d'où ces alertes."""

import rumps
from AppKit import NSModalResponseOK, NSOpenPanel

from voixflash import APP_NAME
from voixflash.macos import app_to_front

OK, CANCEL, OTHER = 1, 0, -1

# PyAV décode la piste audio de tous ces formats.
_MEDIA_EXTENSIONS = ["mp3", "m4a", "aac", "wav", "aif", "aiff", "caf", "flac", "ogg", "oga",
                     "opus", "wma", "amr", "mp4", "m4v", "mov", "avi", "mkv", "webm"]


def alert(title: str, message: str, ok: str = "OK", cancel: str | None = None,
          other: str | None = None) -> int:
    """Renvoie OK, CANCEL ou OTHER."""
    app_to_front()
    clicked = int(rumps.alert(title=title, message=message, ok=ok, cancel=cancel, other=other))
    if clicked < 1000:
        return clicked
    # Selon la version de macOS, les boutons sont numérotés 1000, 1001… dans l'ordre
    # d'affichage : un « Annuler » ne doit jamais passer pour un « Confirmer ».
    shown = [OK] + [OTHER] * bool(other) + [CANCEL] * bool(cancel)
    return shown[clicked - 1000] if clicked - 1000 < len(shown) else CANCEL


def error(message: str) -> None:
    alert(APP_NAME, message)


def confirm(message: str, ok: str, cancel: str = "Annuler", title: str = APP_NAME) -> bool:
    return alert(title, message, ok=ok, cancel=cancel) == OK


def ask(title: str, message: str, ok: str = "Ajouter", default: str = "") -> str | None:
    """Ligne de saisie. None si annulé, chaîne vide si validé sans rien écrire."""
    app_to_front()
    response = rumps.Window(title=title, message=message, ok=ok, cancel="Annuler",
                            default_text=default, dimensions=(300, 22)).run()
    return response.text.strip() if response.clicked == 1 else None


def edit(title: str, message: str, text: str, buttons: list[str]) -> tuple[str | None, str]:
    """Texte modifiable. Renvoie (bouton cliqué, ou None pour « Fermer » ; texte final)."""
    app_to_front()
    window = rumps.Window(title=title, message=message, default_text=text, ok="Fermer",
                          dimensions=(480, 360))
    window.add_buttons(buttons)
    response = window.run()
    index = response.clicked - 2          # 1 = « Fermer », puis dans l'ordre d'ajout
    return (buttons[index] if 0 <= index < len(buttons) else None), response.text


def pick_media_file() -> str | None:
    app_to_front()
    panel = NSOpenPanel.openPanel()
    panel.setCanChooseFiles_(True)
    panel.setCanChooseDirectories_(False)
    panel.setAllowsMultipleSelection_(False)
    panel.setAllowedFileTypes_(_MEDIA_EXTENSIONS)
    if panel.runModal() != NSModalResponseOK:
        return None
    return str(panel.URLs()[0].path())
