"""Services macOS : autorisations, sons, veille, réglages, commandes système."""

import ctypes
import subprocess
from collections.abc import Callable
from typing import Any

import objc
from AppKit import NSApplication, NSObject, NSSound, NSUserDefaults, NSWorkspace
from ApplicationServices import AXIsProcessTrusted
from Foundation import NSActivityUserInitiated, NSProcessInfo

from voixflash import APP_NAME
from voixflash.config import log

OPEN = "/usr/bin/open"
_PRIVACY = "x-apple.systempreferences:com.apple.preference.security?Privacy_"


def run(args: list[str], timeout: float = 10) -> None:
    """Lance un utilitaire macOS sans jamais bloquer l'app plus que `timeout`."""
    try:
        subprocess.run(args, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"{args[0]} : {type(e).__name__}")


def open_privacy_settings(pane: str) -> None:
    """`pane` : Microphone, Accessibility ou ListenEvent (Surveillance des entrées)."""
    run([OPEN, _PRIVACY + pane])


def accessibility_trusted() -> bool:
    """Autorisation « Accessibilité », sans laquelle le Cmd+V simulé est ignoré."""
    return bool(AXIsProcessTrusted())


def secure_input_enabled() -> bool | None:
    """True si une application a activé la « saisie sécurisée » (champ mot de passe).

    macOS cesse alors de livrer les touches ordinaires mais livre encore les modificateurs :
    Option marche, F5 devient muette. None si l'information n'est pas lisible."""
    try:
        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
        return bool(carbon.IsSecureEventInputEnabled())
    except (OSError, AttributeError) as e:
        log(f"saisie sécurisée illisible : {e}")
        return None


def app_to_front() -> None:
    """Passe l'app au premier plan. À appeler avant TOUTE fenêtre modale.

    Une app de barre des menus n'est jamais active : sa fenêtre s'ouvrirait derrière celle
    où l'on travaille, et l'app semblerait gelée en attendant un clic invisible."""
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)


class WakeObserver(NSObject):  # type: ignore[misc]
    """Prévient l'application quand le Mac sort de veille."""

    def initWithCallback_(self, callback: Callable[[], None]) -> Any:
        self = objc.super(WakeObserver, self).init()
        if self is not None:
            self._callback = callback
            NSWorkspace.sharedWorkspace().notificationCenter() \
                .addObserver_selector_name_object_(
                    self, b"onWake:", "NSWorkspaceDidWakeNotification", None)
        return self

    def onWake_(self, _notification: Any) -> None:
        try:
            self._callback()
        except Exception as e:
            log(f"réveil : {e}")


class KeepAwake:
    """Repousse la mise en veille pendant un enregistrement ou une transcription. L'écran
    peut s'éteindre ; fermer le capot endort quand même le Mac."""

    def __init__(self) -> None:
        self._activity: Any = None

    def set(self, busy: bool) -> None:
        info = NSProcessInfo.processInfo()
        if busy and self._activity is None:
            self._activity = info.beginActivityWithOptions_reason_(
                NSActivityUserInitiated, f"{APP_NAME} enregistre ou transcrit")
        elif not busy and self._activity is not None:
            info.endActivity_(self._activity)
            self._activity = None


class Sounds:
    """Retours sonores. Les lecteurs sont préparés d'avance : un son n'aide que s'il est
    immédiat. Respecte « Émettre les effets sonores de l'interface » de macOS."""

    NAMES = {"start": "Tink", "stop": "Pop", "error": "Basso"}

    def __init__(self, enabled: Callable[[], bool], volume: float = 0.3) -> None:
        self._enabled = enabled
        self._players = {}
        for key, name in self.NAMES.items():
            player = NSSound.soundNamed_(name)
            if player is not None:
                player.setVolume_(volume)
                self._players[key] = player
        prefs = NSUserDefaults.standardUserDefaults().persistentDomainForName_(
            "Apple Global Domain") or {}
        self._allowed = bool(prefs.get("com.apple.sound.uiaudio.enabled", True))

    def play(self, which: str) -> None:
        player = self._players.get(which)
        if player is None or not self._allowed or not self._enabled():
            return
        try:
            if player.isPlaying():
                player.stop()
            player.play()
        except Exception as e:         # un son raté ne doit jamais empêcher un arrêt du micro
            log(f"son « {which} » : {e}")
