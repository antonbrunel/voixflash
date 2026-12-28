"""Touche de dictée : lecture, comparaison, libellé, et écoute clavier globale."""

from typing import Any

from pynput import keyboard
from pynput._util import darwin as pynput_darwin
from Quartz import CGEventTapEnable, CGEventTapIsEnabled

from voixflash.config import log

DEFAULT_KEY = keyboard.Key.alt_r

# Libellé et valeur des préréglages du menu.
CHOICES = [("Option droite", "alt_r"), ("Cmd droite", "cmd_r"),
           ("Ctrl droite", "ctrl_r"), ("Touche F5", "f5")]

_LABELS = {
    "alt_r": "Option droite", "alt_l": "Option gauche", "alt": "Option",
    "cmd_r": "Cmd droite", "cmd_l": "Cmd gauche", "cmd": "Cmd",
    "ctrl_r": "Ctrl droite", "ctrl_l": "Ctrl gauche", "ctrl": "Ctrl",
    "shift_r": "Maj droite", "shift_l": "Maj gauche", "shift": "Maj",
    "space": "Espace", "tab": "Tabulation", "caps_lock": "Verr. Maj",
}
_MODIFIERS = frozenset(k for k in keyboard.Key
                       if k.name.split("_")[0] in ("alt", "cmd", "ctrl", "shift"))


def parse(value: str) -> Any:
    """Touche pynput à partir de la configuration : « vk:50 » (code physique), « char:² »,
    un nom (« alt_r », « f5 ») ou un caractère seul. Valeur illisible : Option droite."""
    value = (value or "").strip()
    if value.startswith("vk:"):
        return (keyboard.KeyCode.from_vk(int(value[3:])) if value[3:].isdecimal()
                else DEFAULT_KEY)
    if value.startswith("char:") and len(value) > 5:
        return keyboard.KeyCode.from_char(value[5:])
    if value.lower() in keyboard.Key.__members__:
        return keyboard.Key[value.lower()]
    return keyboard.KeyCode.from_char(value) if len(value) == 1 else DEFAULT_KEY


def serialize(key: Any) -> str | None:
    """Forme enregistrée d'une touche captée. Le code physique passe avant le caractère :
    il ne dépend pas de la disposition du clavier."""
    if isinstance(key, keyboard.Key):
        return str(key.name)
    if getattr(key, "vk", None) is not None:
        return f"vk:{key.vk}"
    return f"char:{key.char}" if getattr(key, "char", None) else None


def matches(key: Any, target: Any) -> bool:
    if isinstance(target, keyboard.Key) or not isinstance(key, keyboard.KeyCode):
        return bool(key == target)
    if target.vk is not None and key.vk is not None:
        return bool(key.vk == target.vk)
    return key.char is not None and key.char == target.char


def label(key: Any) -> str:
    if isinstance(key, keyboard.Key):
        return _LABELS.get(key.name, key.name.replace("_", " ").upper())
    if (getattr(key, "char", None) or "").strip():
        return f"« {key.char} »"
    return f"touche (code {key.vk})" if getattr(key, "vk", None) is not None else "touche"


def is_modifier(key: Any) -> bool:
    """Un modificateur n'écrit rien, mais se combine : lui seul s'annule quand une autre
    touche arrive ou quand l'appui est très bref."""
    return key in _MODIFIERS


V_KEYCODE_QWERTY = 9


def v_keycode() -> int:
    """Code physique de la touche qui fait « v » avec Cmd dans la disposition courante.

    En Bépo, Dvorak ou Colemak, le code 9 est une autre lettre, et le « collage »
    déclencherait un autre raccourci. À appeler sur le thread principal : ailleurs, macOS 26
    tue l'app pendant cette lecture."""
    try:
        with pynput_darwin.keycode_context() as context:
            cmd = 1           # masque Carbon cmdKey (0x100), décalé pour UCKeyTranslate
            return next((code for code in range(128)
                         if pynput_darwin.keycode_to_string(context, code, cmd) == "v"),
                        V_KEYCODE_QWERTY)
    except Exception as e:
        log(f"disposition du clavier illisible : {e}")
        return V_KEYCODE_QWERTY


class KeyListener(keyboard.Listener):  # type: ignore[misc]
    """Écoute clavier de pynput (version épinglée : deux méthodes internes sont reprises).

    - La disposition du clavier est lue à la création, donc sur le thread principal. pynput
      la lit dans son propre thread, ce qui fait tuer l'app par macOS 26 (EXC_BREAKPOINT
      dans TSMGetInputSourceProperty), surtout au réveil du Mac.
    - La prise d'événements est gardée, pour la réactiver quand macOS la coupe."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tap: Any = None
        with pynput_darwin.keycode_context() as context:
            self._main_context = context

    def _run(self) -> None:
        self._context = self._main_context
        try:
            super(keyboard.Listener, self)._run()       # saute la lecture de pynput
        finally:
            self._context = None

    def _create_event_tap(self) -> Any:
        self._tap = super()._create_event_tap()
        return self._tap

    def revive(self) -> bool:
        """Réactive la prise si macOS l'a coupée (un rappel trop lent suffit). Le thread
        d'écoute reste vivant dans ce cas, et la touche serait muette sans explication."""
        if self._tap is None or CGEventTapIsEnabled(self._tap):
            return False
        CGEventTapEnable(self._tap, True)
        return True
