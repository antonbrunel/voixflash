"""Logique de la touche de dictée, sans clavier ni micro : appuis en entrée, actions en sortie."""

from collections.abc import Callable
from enum import Enum, auto
from typing import Any

from pynput import keyboard

from voixflash import hotkeys

# En deçà, l'appui est bref : touche effleurée, ou engagement du mode mains libres.
SHORT_TAP_S = 0.3
# Deux appuis sans relâchement et plus rapprochés que cela sont la répétition automatique
# du clavier. Au-delà, c'est le relâchement qui s'est perdu (veille, saisie sécurisée).
_REPEAT_MAX_S = 1.0


class Action(Enum):
    START = auto()      # ouvrir le micro
    STOP = auto()       # fermer et transcrire
    CANCEL = auto()     # fermer et jeter
    LOCK = auto()       # mains libres : continuer sans tenir la touche


class _State(Enum):
    IDLE = auto()
    HELD = auto()
    LOCKED = auto()


class PushToTalk:
    def __init__(self, target: Any, handsfree: Callable[[], bool]) -> None:
        self.target = target
        self._handsfree = handsfree
        self.reset()

    def reset(self) -> None:
        """Plus rien de tenu ni de verrouillé (refus du micro, arrêt automatique, réveil)."""
        self._state = _State.IDLE
        self._since = 0.0
        self._down = False
        self._last_press = 0.0

    @property
    def locked(self) -> bool:
        return self._state is _State.LOCKED

    @property
    def active(self) -> bool:
        return self._state is not _State.IDLE

    def press(self, key: Any, now: float) -> Action | None:
        hit = hotkeys.matches(key, self.target)
        if hit:
            repeated = self._down and now - self._last_press < _REPEAT_MAX_S
            self._down, self._last_press = True, now
            if repeated:
                return None

        if self._state is _State.IDLE:
            if not hit:
                return None
            self._state, self._since = _State.HELD, now
            return Action.START

        if key == keyboard.Key.esc:
            self._state = _State.IDLE
            return Action.CANCEL

        if self._state is _State.LOCKED:
            # La garde absorbe un double appui juste après l'engagement.
            if hit and now - self._since >= SHORT_TAP_S:
                self._state = _State.IDLE
                return Action.STOP
            return None

        # Touche tenue. « Option + A » est un raccourci que l'utilisateur voulait taper.
        if not hit and hotkeys.is_modifier(self.target) and not hotkeys.is_modifier(key):
            self._state = _State.IDLE
            return Action.CANCEL
        return None

    def release(self, key: Any, now: float) -> Action | None:
        if not hotkeys.matches(key, self.target):
            return None
        self._down = False
        if self._state is not _State.HELD:
            return None
        if now - self._since < SHORT_TAP_S:
            if self._handsfree():
                self._state, self._since = _State.LOCKED, now
                return Action.LOCK
            # Seuls les modificateurs s'effleurent sans intention.
            if hotkeys.is_modifier(self.target):
                self._state = _State.IDLE
                return Action.CANCEL
        self._state = _State.IDLE
        return Action.STOP
