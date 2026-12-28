"""L'application de barre des menus : état, menus, et enchaînement des étapes.

Threads :
  - principal : tout ce qui touche à l'interface. Les autres passent par _post / _post_dialog ;
  - écoute clavier (pynput) : décide vite et délègue, un rappel lent fait couper l'écoute ;
  - commandes (_commands) : ouvre et ferme le micro, dans l'ordre des appuis ;
  - garde-fous : durées maximales, écoute clavier, veille ;
  - un thread par transcription. Une seule à la fois (_job) : le moteur n'est pas réentrant.
"""

import datetime
import os
import platform
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import rumps
import sounddevice as sd
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSImage,
    NSImageSymbolConfiguration,
)
from Foundation import NSDefaultRunLoopMode, NSRunLoop, NSRunLoopCommonModes
from PyObjCTools import AppHelper

from voixflash import (
    APP_NAME,
    APP_VERSION,
    dialogs,
    engine,
    history,
    hotkeys,
    macos,
    media,
    speakers,
    transcription,
)
from voixflash.clipboard import Clipboard
from voixflash.config import (
    CONFIG_PATH,
    CPU_THREADS,
    DIAG_PATH,
    STARTED_PATH,
    TRANSCRIPTS_DIR,
    VOCAB_PATH,
    ensure_transcripts_dir,
    load_config,
    log,
    save_json,
    save_text,
    trim_logs,
)
from voixflash.guide import guide_text
from voixflash.ptt import Action, PushToTalk
from voixflash.recorder import (
    Backup,
    Capture,
    Recorder,
    input_is_bluetooth,
    interrupted_meetings,
)
from voixflash.text import empty_vocabulary, read_vocabulary, save_vocabulary
from voixflash.transcript import (
    clock_label,
    day_label,
    detect_speaker_labels,
    export_entry,
    export_history,
    fmt_duration,
    fmt_ts,
    mode_label,
    rename_speakers,
    search_excerpt,
)

LAUNCHD_LABEL = "com.voixflash.agent"      # aussi dans install.command

# L'état se lit à la FORME du symbole : une icône de barre des menus est monochrome.
STATE_SYMBOLS = {
    "loading": "mic",
    "idle": "mic.fill",
    "recording": "record.circle",
    "transcribing": "waveform",
    "pasting": "doc.on.clipboard",
}

MEETING_START = "Démarrer une réunion"
MEETING_STOP = "Arrêter la réunion"
MEETING_STOPPING = "Arrêt de la réunion…"
IMPORT_START = "Importer un fichier audio…"
CANCEL_JOB = "Annuler la transcription"
DIARIZATION = "Séparer les locuteurs (réunions)"
LANGUAGES = [("Français", "fr"), ("Anglais", "en"), ("Automatique (détection)", "auto")]

MAX_MEETING_S = 3 * 3600
MAX_HELD_S = 120             # touche tenue : relâchement perdu
MAX_HANDSFREE_S = 600        # mains libres : micro oublié
CLOSE_WAIT_S = 15.0          # micro disparu : on transcrit ce qui a été reçu
RELEASE_TAIL_S = 0.2         # le dernier mot est encore dans les tampons au relâchement
IMPORT_WARN_S = 30 * 60
# Au-delà, le champ de rumps (sans défilement) fige l'interface : on passe par TextEdit.
LONG_TEXT_CHARS = 4000

BUSY = "Une transcription est déjà en cours, réessaie dans un instant."
DOCUMENTS_REFUSED = (
    "macOS ne laisse pas VoixFlash utiliser le dossier Documents. La dictée et les réunions "
    "marchent, mais les exports et les longs textes ne peuvent pas y être écrits.\n\nPour "
    "l'autoriser : Réglages Système › Confidentialité et sécurité › Fichiers et dossiers › "
    "Python › Documents, puis « Redémarrer VoixFlash ».")
NOT_READY = "Le moteur de transcription se charge encore, réessaie dans un instant."


class VoixFlashApp(rumps.App):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(APP_NAME, title=None, quit_button=None)
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory)           # pas d'icône dans le Dock

        first_run = not os.path.exists(CONFIG_PATH)
        self.config = load_config()
        trim_logs()
        history.init()

        self._lock = threading.Lock()              # protège _job et son lien avec l'enregistrement
        self._job: str | None = None               # "flash", "meeting" ou "import"
        self._cancel_job = threading.Event()
        # Vrai quand le menu propose « Annuler ». Thread principal, comme le titre affiché :
        # un clic ne peut pas annuler ce que l'écran ne proposait pas d'annuler.
        self._cancel_offered = False
        self._ui: queue.Queue[tuple[Callable[..., Any], tuple[Any, ...]]] = queue.Queue()
        self._dialogs: queue.Queue[tuple[Callable[..., Any], tuple[Any, ...]]] = queue.Queue()
        self._dialog_open = False
        self._commands: queue.Queue[Callable[[], None]] = queue.Queue()

        self.engine = engine.Engine(self._engine_ready, self._engine_failed)
        self.recorder = Recorder()
        self.clipboard = Clipboard()
        self.sounds = macos.Sounds(enabled=lambda: self.config["sounds_enabled"])
        self.keep_awake = macos.KeepAwake()
        self.ptt = PushToTalk(hotkeys.parse(self.config["hotkey"]),
                              handsfree=lambda: self.config["handsfree_enabled"])
        self._listener: hotkeys.KeyListener | None = None
        self._rearm_needed = False
        self._capturing_key = False
        self._captured_key: Any = None
        self._installing_speakers = False
        self._search: tuple[str, list[history.Entry]] | None = None

        self._symbols: dict[str, Any] = {}
        self._show_state("loading")
        self._build_menu()

        self._timer = rumps.Timer(self._drain_ui, 0.15)
        self._timer.start()
        # rumps n'inscrit son minuteur que dans le mode normal : l'icône se figerait dès
        # qu'un menu est déroulé ou qu'une fenêtre est ouverte.
        NSRunLoop.currentRunLoop().addTimer_forMode_(self._timer._nstimer, NSRunLoopCommonModes)

        self._start_listener()
        self._wake_observer = macos.WakeObserver.alloc().initWithCallback_(self._on_wake)
        for loop in (self._command_loop, self._watchdog_loop):
            threading.Thread(target=loop, daemon=True).start()
        self.engine.request(self.config["model"])

        if first_run or not self.config["mic_primed"]:
            self._set("mic_primed", True)
            self._commands.put(self.recorder.request_permission)
        if first_run:
            self._post_dialog(self._show_welcome)
        self._recover_meetings()
        # À part : la demande d'accès à Documents bloque l'appel jusqu'à la réponse.
        self._recovery = threading.Thread(target=self._recover_imports, daemon=True)
        self._recovery.start()
        self._post(save_text, STARTED_PATH, f"{APP_VERSION}\n")      # la boucle principale tourne
        log(f"{APP_NAME} {APP_VERSION} démarré (modèle demandé : {self.config['model']}).")

    # ================================================================ thread principal ==
    def _post(self, func: Callable[..., Any], *args: Any) -> None:
        """Exécute `func` sur le thread principal, même si un menu est déroulé."""
        self._ui.put((func, args))

    def _post_dialog(self, func: Callable[..., Any], *args: Any) -> None:
        """Exécute `func` sur le thread principal quand rien n'est ouvert : fenêtres
        modales (jamais deux imbriquées) et reconstruction de menus (jamais sous la souris)."""
        self._dialogs.put((func, args))

    def _drain_ui(self, _timer: Any) -> None:
        while not self._ui.empty():
            func, args = self._ui.get_nowait()
            try:
                func(*args)
            except Exception as e:
                log(f"interface ({func.__name__}) : {e}")
        mode = NSRunLoop.currentRunLoop().currentMode()
        if self._dialog_open or self._dialogs.empty() or mode != NSDefaultRunLoopMode:
            return
        self._dialog_open = True
        # Au tour de boucle suivant : une fenêtre ouverte ICI figerait ce minuteur.
        AppHelper.callAfter(self._run_dialog, *self._dialogs.get_nowait())

    def _run_dialog(self, func: Callable[..., Any], args: tuple[Any, ...]) -> None:
        try:
            func(*args)
        except Exception as e:
            log(f"fenêtre ({func.__name__}) : {e}")
        finally:
            self._dialog_open = False

    def _error(self, message: str) -> None:
        self._post_dialog(dialogs.error, message)

    def _info(self, title: str, message: str) -> None:
        self._post_dialog(dialogs.alert, title, message)

    def _show_state(self, state: str) -> None:
        """Icône d'état, et mention « mains libres » : c'est le seul cas où le micro tourne
        sans que l'utilisateur tienne quoi que ce soit, il doit le voir."""
        name = STATE_SYMBOLS[state]
        if name not in self._symbols:
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, APP_NAME)
            size = NSImageSymbolConfiguration.configurationWithPointSize_weight_scale_(13.0, 0.0, 2)
            image = image.imageWithSymbolConfiguration_(size)
            image.setTemplate_(True)
            self._symbols[name] = image
        self._icon_nsimage = self._symbols[name]
        self.title = " mains libres" if state == "recording" and self.ptt.locked else None
        if hasattr(self, "_nsapp"):               # absent avant run()
            self._nsapp.setStatusBarIcon()
        if state == "recording":
            self.clipboard.paste_keycode = hotkeys.v_keycode()

    def _state(self, state: str) -> None:
        self._post(self._show_state, state)

    def _rest(self) -> None:
        self._post(self._show_rest)

    def _show_rest(self) -> None:
        """Icône de ce qui se passe vraiment à cet instant. Le micro ouvert passe avant tout."""
        if self.recorder.current is not None:
            self._show_state("recording")
        elif self._job is not None:
            self._show_state("transcribing")
        else:
            self._show_state("idle" if self.engine.loaded else "loading")

    # ================================================================= menus ==
    def _build_menu(self) -> None:
        item = rumps.MenuItem
        self.meeting_item = item(MEETING_START, callback=self.toggle_meeting)
        self.import_item = item(IMPORT_START, callback=self.toggle_import)
        self.diarization_item = item(DIARIZATION, callback=self.toggle_diarization)
        self.history_menu = item("Historique récent")
        self.quality_menu = item("Qualité / vitesse")
        self.language_menu = item("Langue")
        self.hotkey_menu = item("Touche de dictée")
        self.speakers_menu = item("Locuteurs attendus")
        meetings, dictated, help_menu = (item("Réunions"), item("Texte dicté"),
                                         item("Aide & autorisations"))
        self.menu = [
            self.meeting_item, rumps.separator,
            self.history_menu, rumps.separator,
            meetings, self.quality_menu, self.language_menu, dictated, self.hotkey_menu,
            self._toggle("Retour sonore (début et fin de dictée)", "sounds_enabled",
                         lambda _on: self.sounds.play("start")),       # aperçu, si activé
            self._toggle("Restaurer le presse-papiers après une dictée", "restore_clipboard"),
            item("Recoller la dernière dictée", callback=self.paste_last), rumps.separator,
            help_menu,
            item("Redémarrer VoixFlash", callback=self.restart_app),
            item("Quitter", callback=self.quit_app),
        ]
        meetings.update([
            self.import_item,
            item("Exporter la dernière réunion", callback=self.export_last_meeting),
            self._toggle("Exporter en markdown (titre et date)", "export_markdown"),
            self._toggle("Horodatage des passages", "meeting_timestamps"),
            rumps.separator,
            self.diarization_item, self.speakers_menu,
            self._toggle("Séparer aussi les fichiers importés", "diarize_imports",
                         self._explain_diarize_imports),
            item("Nommer les locuteurs de la dernière réunion…",
                 callback=self.name_last_meeting_speakers),
            item("Poser un repère…", callback=self.place_marker),
        ])
        dictated.update([
            item("Ajouter un mot au vocabulaire…", callback=self.add_word),
            item("Corriger une faute récurrente…", callback=self.add_correction),
            item("Ouvrir le fichier de vocabulaire…", callback=self.open_vocabulary),
            rumps.separator,
            self._toggle("Retirer les hésitations (euh, hmm)", "remove_hesitations"),
            self._toggle("Ajouter une espace après le texte collé", "paste_trailing_space"),
        ])
        help_menu.update([
            item("Mode d'emploi complet", callback=self.show_guide),
            item("La touche de dictée ne répond plus ?", callback=self.diagnose_hotkey),
            item("Copier les informations système", callback=self.copy_system_info),
            item("Voir le chemin à autoriser", callback=self.show_path),
            item("Ouvrir réglages › Microphone", callback=self.open_mic_settings),
            item("Ouvrir réglages › Accessibilité",
                 callback=lambda _: macos.open_privacy_settings("Accessibility")),
            item("Ouvrir réglages › Surveillance des entrées",
                 callback=lambda _: macos.open_privacy_settings("ListenEvent")),
        ])
        self._refresh_quality_menu()
        self._refresh_language_menu()
        self._refresh_hotkey_menu()
        self._refresh_speakers_menu()
        self._refresh_history_menu()

    def _set(self, key: str, value: Any) -> None:
        self.config[key] = value
        save_json(CONFIG_PATH, self.config)

    def _toggle(self, title: str, key: str,
                after: Callable[[bool], None] | None = None) -> rumps.MenuItem:
        """Ligne de menu à cocher, reliée à un réglage."""
        def flip(sender: rumps.MenuItem) -> None:
            self._set(key, not self.config[key])
            sender.state = self.config[key]
            if after:
                after(self.config[key])
        entry = rumps.MenuItem(title, callback=flip)
        entry.state = self.config[key]
        return entry

    @staticmethod
    def _fill(menu: rumps.MenuItem, items: list[Any]) -> None:
        if menu._menu is not None:          # None tant qu'il n'a jamais rien contenu
            menu.clear()
        menu.update(items)

    def _choices(self, options: list[tuple[str, Any]], current: Any,
                 choose: Callable[[Any], None]) -> list[rumps.MenuItem]:
        items = []
        for title, value in options:
            entry = rumps.MenuItem(title, callback=lambda _, v=value: choose(v))
            entry.state = value == current
            items.append(entry)
        return items

    def _refresh_quality_menu(self) -> None:
        self._fill(self.quality_menu, self._choices(
            [(label, name) for label, name, _ in engine.MODELS], self.config["model"],
            self._choose_quality))

    def _refresh_language_menu(self) -> None:
        self._fill(self.language_menu, self._choices(
            LANGUAGES, self.config["language"], self._choose_language))

    def _refresh_speakers_menu(self) -> None:
        self.diarization_item.state = self.config["diarization_enabled"]
        self._fill(self.speakers_menu, self._choices(
            speakers.SPEAKER_CHOICES, self.config["diarization_speakers"],
            self._choose_speakers))

    def _refresh_hotkey_menu(self) -> None:
        current = self.config["hotkey"]
        preset = current in dict(hotkeys.CHOICES).values()
        custom = rumps.MenuItem(
            "Choisir ma touche…" if preset
            else f"Ma touche : {self.config['hotkey_label']}  (changer…)",
            callback=self.capture_hotkey)
        custom.state = not preset
        self._fill(self.hotkey_menu, [
            *self._choices(hotkeys.CHOICES, current, self._choose_hotkey),
            rumps.separator, custom, rumps.separator,
            self._toggle("Mains libres : appui bref pour verrouiller", "handsfree_enabled",
                         self._explain_handsfree)])

    def _refresh_history_menu(self) -> None:
        results = rumps.MenuItem("Résultats de recherche")
        if self._search is None:
            results.add(rumps.MenuItem("(aucune recherche)"))
        else:
            query, found = self._search
            results.add(rumps.MenuItem(f"« {query} » : {len(found)} résultat·s"))
            for i, entry in enumerate(found):
                results.add(self._entry_item(
                    entry, i, f"{day_label(entry['ts'])} {clock_label(entry['ts'])}",
                    search_excerpt(entry["text"], query, width=70)))
        items: list[Any] = [rumps.MenuItem("Rechercher…", callback=self.search_history),
                            results]
        day = None
        for i, entry in enumerate(history.recent(20)):
            if day_label(entry["ts"]) != day:
                day = day_label(entry["ts"])
                items += [rumps.separator, rumps.MenuItem(day)]     # sans action : intertitre
            items.append(self._entry_item(entry, i, f"   {clock_label(entry['ts'])}",
                                          search_excerpt(entry["text"], "", width=40)))
        if day is None:
            items += [rumps.separator, rumps.MenuItem("(vide)")]
        items += [rumps.separator,
                  rumps.MenuItem("Exporter tout l'historique", callback=self.export_history),
                  rumps.MenuItem("Vider l'historique…", callback=self.clear_history)]
        self._fill(self.history_menu, items)

    def _entry_item(self, entry: history.Entry, index: int, when: str,
                    excerpt: str) -> rumps.MenuItem:
        def show(_sender: Any) -> None:
            current = history.get(entry["id"])
            if current is None:
                self._error("Cette entrée n'existe plus.")
            else:
                self._post_dialog(self._show_transcript, current)
        # rumps indexe ses menus par titre : des espaces de largeur nulle rendent uniques
        # deux dictées identiques de la même minute.
        return rumps.MenuItem(f"{when}   {mode_label(entry['mode'])} · {excerpt}"
                              + "\u200b" * index, callback=show)

    # ================================================================= moteur ==
    def _choose_quality(self, name: str) -> None:
        self._set("model", name)
        self._refresh_quality_menu()
        if not engine.model_is_cached(name):
            self._info("Téléchargement du modèle",
                       f"« {engine.model_label(name)} » se télécharge, une seule fois. L'icône "
                       "micro se remplit quand c'est prêt. Ensuite, tout est hors-ligne.")
        self.engine.request(name, announce=True)
        self._rest()

    def _engine_ready(self, name: str, announce: bool) -> None:
        self._rest()
        if announce:
            self._info("Modèle prêt", f"« {engine.model_label(name)} » est chargé.")

    def _engine_failed(self, name: str, error: str, fallback: str | None) -> None:
        message = f"Impossible de charger « {engine.model_label(name)} » : {error}."
        if fallback is None:
            message += " Choisis une autre qualité, ou « Redémarrer VoixFlash » plus tard."
        else:
            # Sans ce retour, l'app garderait une qualité absente du Mac et ne pourrait
            # plus rien transcrire tant qu'internet n'est pas revenu.
            message += f" VoixFlash reprend « {engine.model_label(fallback)} »."
            self._set("model", fallback)
            self._post_dialog(self._refresh_quality_menu)
        self._rest()
        self._error(message)

    def _ready_or_explain(self) -> bool:
        if self.engine.usable:
            return True
        self.engine.request(self.config["model"])      # sans effet si un chargement est en cours
        self._error(NOT_READY)
        return False

    # =========================================================== touche de dictée ==
    def _start_listener(self) -> None:
        """(Re)crée l'écoute clavier. Thread principal uniquement (cf. KeyListener)."""
        if self._listener is not None:
            self._listener.stop()
        self.ptt.reset()
        self._listener = hotkeys.KeyListener(on_press=self._on_press, on_release=self._on_release)
        self._listener.daemon = True
        self._listener.start()

    def _on_press(self, key: Any) -> None:
        # Une exception qui sort d'ici tue l'écoute clavier, donc la dictée.
        try:
            if self._capturing_key:
                self._captured_key = key
                return
            action = self.ptt.press(key, time.monotonic())
            if action is Action.START:
                self._press_start()
            elif action is not None:
                self._apply(action)
        except Exception as e:
            log(f"appui : {e}")
            self.ptt.reset()

    def _on_release(self, key: Any) -> None:
        try:
            action = None if self._capturing_key else self.ptt.release(key, time.monotonic())
            if action is not None:
                self._apply(action)
        except Exception as e:
            log(f"relâchement : {e}")
            self.ptt.reset()

    def _press_start(self) -> None:
        capture = self.recorder.current
        if capture is None and self._job is None and self._ready_or_explain():
            self._commands.put(self._start_dictation)
            return
        self.ptt.reset()
        if capture is not None and capture.mode == "meeting":
            # La touche ne dicte pas pendant une réunion : elle y note un instant.
            capture.mark(capture.elapsed)
            self.sounds.play("start")
        elif self._job == "flash":
            self.sounds.play("error")     # une fenêtre recevrait le collage en préparation
        elif self._job is not None:
            self._error(BUSY)

    def _apply(self, action: Action) -> None:
        if action is Action.LOCK:
            self.sounds.play("start")
            self._state("recording")
        elif action is Action.STOP:
            self.sounds.play("stop")
            self._commands.put(lambda: self._stop_recording("flash"))
        elif action is Action.CANCEL:
            self._commands.put(self._cancel_dictation)

    def _command_loop(self) -> None:
        while True:
            command = self._commands.get()
            try:
                command()
            except Exception as e:
                log(f"commande micro : {e}")

    def _start_dictation(self) -> None:
        if not self._start_recording("flash"):
            self.ptt.reset()

    def _cancel_dictation(self) -> None:
        capture = self.recorder.current
        if capture is None or capture.mode != "flash" or self.recorder.detach() is not capture:
            return
        # À part : un périphérique disparu bloquerait ici toutes les dictées suivantes.
        self.recorder.close_in_background(capture, "annulee")
        self.sounds.play("error")
        self._rest()

    # ============================================================= enregistrement ==
    def _start_recording(self, mode: str) -> bool:
        with self._lock:
            capture = None if self._job else self.recorder.reserve(mode)
        if capture is None:
            self._error(BUSY)
            return False
        if not self.recorder.open(capture):
            self._error("Impossible d'accéder au micro. Autorise le « Microphone » dans les "
                        "réglages, puis « Redémarrer VoixFlash ».")
            self._rest()
            return False
        self._state("recording")
        threading.Thread(target=self._announce_ready, args=(capture,), daemon=True).start()
        return True

    def _announce_ready(self, capture: Capture) -> None:
        """Son de départ au premier bloc RÉELLEMENT capté : l'ouverture du flux ne prouve
        rien, le matériel peut mettre plusieurs centaines de millisecondes."""
        if capture.ready.wait(timeout=2.0) and not input_is_bluetooth():
            self.sounds.play("start")

    def _stop_recording(self, mode: str) -> None:
        """Arrête la capture `mode` et lance sa transcription. Rend la main tout de suite."""
        with self._lock:
            current = self.recorder.current
            if current is None or current.mode != mode or self._job is not None:
                return
            capture = self.recorder.detach()
            self._job = mode
            self._cancel_job.clear()
        self._state("transcribing")
        if mode == "meeting":
            self._post(setattr, self.meeting_item, "title", MEETING_STOPPING)
        threading.Thread(target=self._finish_recording, args=(capture,), daemon=True).start()

    def _finish_recording(self, capture: Capture) -> None:
        try:
            if capture.mode == "flash":
                time.sleep(RELEASE_TAIL_S)
            closing = self.recorder.close_in_background(capture)
            closing.join(CLOSE_WAIT_S)
            if closing.is_alive():
                log("Fermeture du micro bloquée, transcription de ce qui a été reçu.")
            self._transcribe(capture.mode, capture.audio(), capture.marks, capture.backup)
        except Exception as e:
            self._transcription_failed(e, capture.backup)
        finally:
            self._end_job()

    def _begin_job(self, job: str) -> bool:
        with self._lock:
            if self._job is not None or self.recorder.current is not None:
                return False
            self._job = job
            self._cancel_job.clear()
        self._state("transcribing")
        return True

    def _end_job(self) -> None:
        with self._lock:
            self._job = None
        self._post(self._reset_job_titles)
        self._rest()

    def _reset_job_titles(self) -> None:
        if self._job is not None:
            return                    # un autre travail a déjà pris la place, avec ses titres
        self._cancel_offered = False
        if self.recorder.current is None:
            self.meeting_item.title = MEETING_START
        self.import_item.title = IMPORT_START

    def _offer_cancel(self, item: rumps.MenuItem, percent: int | None = None) -> None:
        if self._job is not None and not self._cancel_job.is_set():
            self._cancel_offered = True
            item.title = f"{CANCEL_JOB}…" + ("" if percent is None else f" ({percent} %)")

    def _cancel(self, item: rumps.MenuItem) -> None:
        if self._cancel_offered:
            self._cancel_offered = False
            self._cancel_job.set()
            item.title = "Annulation en cours…"

    def _progress(self, item: rumps.MenuItem) -> Callable[[int], None]:
        shown = -1

        def show(percent: int) -> None:
            nonlocal shown
            if percent != shown:
                shown = percent
                self._post(self._offer_cancel, item, percent)
        return show

    # ============================================================== transcription ==
    def _transcribe(self, mode: str, audio: media.Audio, marks: list[tuple[float, str]],
                    backup: Backup | None) -> None:
        """Audio vers texte, historique, puis collage ou fenêtre. Thread de fond.

        `backup` n'est effacé qu'une fois le texte ENTIER réellement en base."""
        if len(audio) < media.SR // 10:
            self._erase(backup)
            return
        if media.is_dead(audio):
            self._erase(backup)           # rien que des zéros
            self._error("Le micro n'a rien capté du tout (signal vide). Vérifie l'entrée dans "
                        "Réglages Système › Son, et qu'aucune autre application (visio, appel) "
                        "ne l'accapare.")
            return
        model = self.engine.wait()
        if model is None:
            raise RuntimeError("moteur de transcription indisponible")

        if mode == "flash":
            text = transcription.transcribe_dictation(model, audio, self.config)
            if text:
                self._save(mode, text)
                self._state("pasting")
                self._paste(text)
            return

        self._post(self._offer_cancel, self.meeting_item)
        text = transcription.transcribe_meeting(model, audio, self.config, marks,
                                                self._progress(self.meeting_item),
                                                self._cancel_job.is_set,
                                                backup.draft_path if backup else None)
        cancelled = self._cancel_job.is_set()
        if not text and cancelled:
            self._info("Transcription annulée",
                       f"Aucun texte n'avait encore été transcrit.{self._kept(backup)}")
            return
        if not text:
            self._error("Aucun texte n'a été détecté dans la réunion (micro trop faible, trop "
                        f"loin, ou silence).{self._kept(backup)} Tu pourras alors essayer une "
                        "autre qualité ou une autre langue.")
            return
        entry = self._save(mode, text)
        if entry["id"] is not None and not cancelled:
            self._erase(backup)
        elif entry["id"] is not None and backup:
            self._remove(backup.draft_path)      # ce texte-là est en base, l'audio reste
        self._show_result(entry, cancelled, self._kept(backup))

    @staticmethod
    def _kept(backup: Backup | None) -> str:
        """Ce qu'il reste de l'audio, à dire quand la transcription n'est pas complète."""
        if backup is None:
            return ""
        if backup.broken:
            return " Seul le début de l'enregistrement a pu être sauvegardé sur le disque."
        return " L'enregistrement est conservé : il te sera proposé au prochain démarrage."

    @staticmethod
    def _erase(backup: Backup | None) -> bool:
        """Efface une sauvegarde devenue inutile. Un refus ne remet pas le texte en cause :
        l'enregistrement sera seulement reproposé au prochain démarrage."""
        try:
            if backup is not None:
                backup.discard()
            return True
        except OSError as e:
            log(f"sauvegarde de réunion non effacée : {e}")
            return False

    @staticmethod
    def _remove(path: str) -> None:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            log(f"brouillon non effacé : {e}")

    def _save(self, mode: str, text: str) -> history.Entry:
        entry = history.add(mode, text)
        if entry["id"] is None:
            self._error("Le texte n'a pas pu être enregistré dans l'historique (disque plein ?).")
        self._post_dialog(self._refresh_history_menu)
        return entry

    def _show_result(self, entry: history.Entry, cancelled: bool, kept: str = "") -> None:
        if cancelled:
            where = (" est dans l'historique." if entry["id"] is not None
                     else " va s'afficher : copie-la, elle n'a pas pu être enregistrée.")
            self._info("Transcription interrompue", f"La partie déjà transcrite{where}{kept}")
        self._post_dialog(self._show_transcript, entry)

    def _transcription_failed(self, error: Exception, backup: Backup | None) -> None:
        log(f"transcription : {type(error).__name__} : {error}")
        self._error(f"La transcription a échoué : {error}.{self._kept(backup)}")

    # =================================================================== réunions ==
    def toggle_meeting(self, sender: rumps.MenuItem) -> None:
        capture = self.recorder.current
        if capture is not None:
            if capture.mode == "meeting":
                self._stop_recording("meeting")
        elif self._job == "meeting":
            self._cancel(sender)
        elif self._job is not None:
            self._error(BUSY)
        elif self._ready_or_explain() and self._start_recording("meeting"):
            self._cancel_offered = False
            sender.title = MEETING_STOP

    def place_marker(self, _sender: Any) -> None:
        capture = self.recorder.current
        if capture is None or capture.mode != "meeting":
            self._info("Aucune réunion en cours",
                       "Les repères se posent pendant une réunion, pour retrouver un passage. "
                       f"La touche « {self.config['hotkey_label']} » en pose un directement.")
            return
        moment = capture.elapsed             # avant la fenêtre : l'instant est celui du clic
        note = dialogs.ask("Poser un repère",
                           f"L'instant {fmt_ts(moment)} est noté. Ajoute un mot pour le "
                           "retrouver (« décision », « à revoir »), ou laisse vide.")
        if note is not None:
            capture.mark(moment, note)

    # Au démarrage : ce qu'un plantage ou une coupure a interrompu. Aucune exception ne doit
    # sortir d'ici : launchd relancerait l'app en boucle.
    def _recover_meetings(self) -> None:
        try:
            if transcription.recover_meeting_drafts():
                self._post_dialog(self._refresh_history_menu)
                self._info("Transcription de réunion interrompue",
                           "VoixFlash s'est fermé pendant la transcription d'une réunion. La "
                           "partie déjà transcrite est dans l'historique.")
        except OSError as e:
            log(f"récupération d'un brouillon de réunion : {e}")
        try:
            for backup in interrupted_meetings():
                self._post_dialog(self._offer_recovery, backup)
        except OSError as e:
            log(f"recherche des réunions interrompues : {e}")
            self._error("Le dossier où VoixFlash sauvegarde l'audio des réunions est illisible "
                        f"({e}). Une réunion coupée par un plantage ne serait pas récupérée.")

    def _recover_imports(self) -> None:
        try:
            ensure_transcripts_dir()
            imports = transcription.recover_interrupted_imports()
        except OSError as e:
            log(f"accès à Documents : {e}")
            self._error(DOCUMENTS_REFUSED)
            return
        if imports:
            self._post_dialog(self._refresh_history_menu)
            detail = "\n".join(f"• {name} ({words} mots)" for name, words in imports)
            self._info("Transcription interrompue",
                       "VoixFlash s'est fermé pendant une transcription. La partie déjà "
                       "transcrite est dans l'historique et dans le dossier "
                       f"« {os.path.basename(TRANSCRIPTS_DIR)} » :\n\n{detail}\n\n"
                       "Pour avoir la fin d'un fichier importé, relance son import.")

    def _offer_recovery(self, backup: Backup) -> None:
        if self._job is not None or self.recorder.current is not None:
            return                    # une autre est en cours : reproposée au prochain démarrage
        length = fmt_duration(backup.duration)
        choice = dialogs.alert(
            "Réunion interrompue retrouvée",
            f"Un enregistrement de {length} n'a jamais été transcrit. L'audio est intact.\n\n"
            "« Plus tard » le garde pour le prochain démarrage.",
            ok="Transcrire maintenant", cancel="Plus tard", other="Supprimer")
        if choice == dialogs.OTHER:
            if dialogs.confirm(f"Supprimer définitivement cet enregistrement de {length} ? "
                               "Il ne pourra plus être transcrit.",
                               ok="Supprimer", cancel="Le garder") and not self._erase(backup):
                dialogs.error("L'enregistrement n'a pas pu être supprimé.")
        elif choice == dialogs.OK:
            if self._begin_job("meeting"):
                threading.Thread(target=self._run_recovery, args=(backup,), daemon=True).start()
            else:
                self._error(BUSY)

    def _run_recovery(self, backup: Backup) -> None:
        try:
            self._transcribe("meeting", backup.read(), backup.marks, backup)
        except Exception as e:
            self._transcription_failed(e, backup)
        finally:
            self._end_job()

    # ==================================================================== imports ==
    def toggle_import(self, sender: rumps.MenuItem) -> None:
        if self._job == "import":
            self._cancel(sender)
            return
        if self._job is not None or self.recorder.current is not None:
            self._error(BUSY)
            return
        if not self._ready_or_explain():
            return
        path = dialogs.pick_media_file()
        if path is None:
            return
        duration, has_audio = media.probe(path)
        if not has_audio:
            self._error("Ce fichier ne contient pas de piste audio lisible (format non pris en "
                        "charge, fichier protégé ou corrompu).")
            return
        if duration and duration > IMPORT_WARN_S and not dialogs.confirm(
                f"Ce fichier dure {fmt_duration(duration)}. Transcription estimée à "
                f"{fmt_duration(self._estimate(duration))}, en arrière-plan. Tu peux l'annuler "
                "depuis le menu en gardant le texte déjà écrit.", ok="Lancer"):
            return
        if not self._begin_job("import"):
            self._error(BUSY)
            return
        self._offer_cancel(sender)
        threading.Thread(target=self._run_import, args=(path, duration), daemon=True).start()

    def _estimate(self, duration: float) -> float:
        factor = engine.RT_FACTOR.get(self.config["model"], 1.2)
        if self.config["diarization_enabled"] and self.config["diarize_imports"]:
            factor += 0.24                    # mesuré avec la pile de séparation actuelle
        return duration * factor

    def _run_import(self, path: str, duration: float | None) -> None:
        draft = transcription.partial_path()
        failure = None
        try:
            model = self.engine.wait()
            if model is None:
                raise RuntimeError("moteur de transcription indisponible")
            try:
                text = transcription.transcribe_file(
                    model, path, duration, self.config, draft,
                    self._progress(self.import_item), self._cancel_job.is_set)
            except transcription.ImportFailed as e:
                failure, text = e, e.text
            if text:
                entry = self._save("meeting", text)
                if entry["id"] is not None:
                    self._remove(draft)
                self._show_result(entry, self._cancel_job.is_set())
                if failure:
                    self._error(f"Lecture interrompue ({failure}). La partie déjà transcrite "
                                "est dans l'historique.")
            elif failure:
                self._error(f"Impossible de lire ce fichier : {failure}")
            elif self._cancel_job.is_set():
                self._info("Import annulé", "Aucun texte n'avait encore été transcrit.")
            else:
                self._error("Aucun texte n'a été détecté dans ce fichier (silence, musique "
                            "seule, ou parole inaudible).")
        except Exception as e:
            self._transcription_failed(e, None)
        finally:
            self._end_job()

    # ==================================================================== collage ==
    def _paste(self, text: str) -> None:
        """Écrit au curseur. Thread de fond."""
        if self.config["paste_trailing_space"]:
            text += " "
        if not macos.accessibility_trusted():
            self.clipboard.copy(text)
            self._error("Texte copié, mais collage automatique impossible : autorise "
                        "« Accessibilité » dans les réglages, puis « Redémarrer VoixFlash ».")
        elif not self.clipboard.paste(text, restore=self.config["restore_clipboard"]):
            self._error("Le presse-papiers n'a pas pu être écrit. Le texte est dans l'historique.")

    def paste_last(self, _sender: Any) -> None:
        """Rattrapage d'un collage raté (champ récalcitrant, mauvaise fenêtre active)."""
        entry = history.last("flash")
        if entry is None:
            self._info("Rien à recoller", "Aucune dictée dans l'historique.")
            return

        def paste() -> None:
            time.sleep(0.35)          # le menu encore déroulé recevrait le Cmd+V
            self._paste(entry["text"])
        threading.Thread(target=paste, daemon=True).start()

    # ================================================================== garde-fous ==
    def _on_wake(self) -> None:
        """macOS invalide la prise clavier pendant la veille sans que son thread meure."""
        def rearm() -> None:
            self._rearm_needed = True
        # Les services système ne sont pas tous revenus à l'instant du réveil.
        threading.Timer(1.0, rearm).start()

    def _watchdog_loop(self) -> None:
        """Thread dédié : une fenêtre modale ouverte ne doit pas suspendre ces contrôles."""
        ticks = 0
        while True:
            time.sleep(2.0)
            ticks += 1
            try:
                self._watch_listener(ticks)
                self._watch_recording(ticks)
                self.keep_awake.set(self.recorder.current is not None or self._job is not None)
                if ticks % 43200 == 0:         # une fois par jour
                    trim_logs()
            except Exception as e:
                log(f"garde-fous : {e}")

    def _watch_listener(self, ticks: int) -> None:
        listener = self._listener
        if listener is None:
            return
        # Au plus toutes les 10 s : sans autorisation, l'écoute s'arrête aussitôt relancée.
        dead = not listener.is_alive() and ticks % 5 == 0
        # Jamais pendant une capture, que la relance ferait oublier.
        if (dead or self._rearm_needed) and self.recorder.current is None \
                and not self.ptt.active:
            log("Écoute clavier relancée" + (" au réveil." if self._rearm_needed else "."))
            self._rearm_needed = False
            self._post(self._start_listener)
        elif listener.revive():
            log("Prise clavier coupée par macOS, réactivée.")

    def _watch_recording(self, ticks: int) -> None:
        capture = self.recorder.current
        if capture is None:
            return
        if ticks % 15 == 0:
            capture.report("battement")        # dit si un micro s'est tu en pleine réunion
        if capture.mode == "meeting":
            if capture.backup is not None and capture.backup.broken and not capture.warned:
                capture.warned = True
                self._error("La réunion ne se sauvegarde plus sur le disque (disque plein ?). "
                            "Elle continue de s'enregistrer en mémoire : ne quitte pas "
                            "VoixFlash avant la fin de la transcription.")
            if capture.elapsed > MAX_MEETING_S:
                self._stop_recording("meeting")
                self._error("Réunion arrêtée automatiquement après 3 h.")
        elif capture.elapsed > (MAX_HANDSFREE_S if self.ptt.locked else MAX_HELD_S):
            self.ptt.reset()
            self._stop_recording("flash")

    # ==================================================================== réglages ==
    def _choose_language(self, value: str) -> None:
        self._set("language", value)
        self._refresh_language_menu()

    def _choose_speakers(self, value: int) -> None:
        self._set("diarization_speakers", value)
        self._refresh_speakers_menu()

    def _choose_hotkey(self, value: str) -> None:
        # On change la touche comparée, jamais l'écoute : la recréer depuis un menu fait
        # planter l'app.
        key = hotkeys.parse(value)
        self._set("hotkey", value)
        self._set("hotkey_label", hotkeys.label(key))
        self.ptt.target = key
        self.ptt.reset()
        self._refresh_hotkey_menu()

    def capture_hotkey(self, _sender: Any) -> None:
        self._captured_key, self._capturing_key = None, True
        try:
            confirmed = dialogs.confirm(
                "Appuie MAINTENANT sur la touche voulue (une touche de fonction comme F6, ou un "
                "modificateur comme Option), puis clique « Valider » à la souris.\n\n"
                "Évite une lettre : tu l'écrirais en dictant.",
                ok="Valider", title="Choisir la touche de dictée")
        finally:
            self._capturing_key = False
        if not confirmed:
            return
        value = hotkeys.serialize(self._captured_key)
        if value is None:
            if dialogs.confirm("Aucune touche détectée.\n\nSoit tu n'as pas appuyé, soit "
                               "l'autorisation « Surveillance des entrées » manque (l'app y "
                               "apparaît sous le nom « Python »).", ok="Ouvrir le réglage",
                               cancel="Plus tard"):
                macos.open_privacy_settings("ListenEvent")
            return
        label = hotkeys.label(self._captured_key)
        self._choose_hotkey(value)
        self._set("hotkey_label", label)          # le caractère lu vaut mieux que son code
        self._refresh_hotkey_menu()
        note = ("\n\nAttention : cette touche écrit aussi un caractère, tu risques de "
                "l'insérer en dictant." if getattr(self._captured_key, "char", None) else "")
        dialogs.alert("Touche réglée", f"Touche de dictée : {label}{note}")

    def _explain_handsfree(self, enabled: bool) -> None:
        if not enabled:
            return
        note = ("\n\nAttention : ta touche est un modificateur, qu'on effleure sans le vouloir. "
                "Chaque effleurement lancera une dictée. Une touche de fonction est plus sûre."
                if hotkeys.is_modifier(self.ptt.target) else "")
        dialogs.alert(
            "Mains libres activé",
            "Un appui bref lance l'enregistrement sans rien tenir ; « mains libres » s'affiche "
            "à côté de l'icône. Un nouvel appui arrête et écrit le texte, Échap annule.\n\n"
            "Un appui maintenu garde le comportement habituel." + note)

    def _explain_diarize_imports(self, enabled: bool) -> None:
        if enabled:
            dialogs.alert(
                "Fichiers importés",
                "Compte environ un quart de la durée de l'audio EN PLUS de la transcription."
                + ("" if self.config["diarization_enabled"] else
                   f"\n\nSans effet tant que « {DIARIZATION} » n'est pas activé."))

    def toggle_diarization(self, _sender: Any) -> None:
        if self._installing_speakers:
            self._info("Installation en cours", "Un message s'affichera dès que ce sera prêt.")
        elif self.config["diarization_enabled"] or speakers.ready():
            self._set("diarization_enabled", not self.config["diarization_enabled"])
            self._refresh_speakers_menu()
        elif dialogs.confirm(
                "La séparation des locuteurs indique qui parle dans tes réunions "
                "(« Locuteur 1 », « Locuteur 2 »).\n\nVoixFlash doit télécharger un module et "
                "deux modèles, une seule fois. Aucun compte, et tout reste ensuite sur ton "
                "Mac.\n\nElle se dégrade quand plusieurs personnes parlent en même temps.",
                ok="Télécharger et activer", cancel="Plus tard"):
            self._installing_speakers = True
            self.diarization_item.title = "Installation de la séparation des locuteurs…"
            threading.Thread(target=self._install_speakers, daemon=True).start()

    def _install_speakers(self) -> None:
        installed = speakers.install()

        def done() -> None:
            self._installing_speakers = False
            self.diarization_item.title = DIARIZATION
            self._set("diarization_enabled", installed)
            self._refresh_speakers_menu()
            if installed:
                dialogs.alert("Séparation des locuteurs activée",
                              "Tes prochaines réunions distingueront les voix.")
            else:
                dialogs.error("Le module n'a pas pu être installé (connexion coupée ?). "
                              "Réessaie depuis « Réunions › Séparer les locuteurs ».")
        self._post_dialog(done)

    # ================================================================== vocabulaire ==
    def _edit_vocabulary(self, change: Callable[[dict[str, Any]], str | None]) -> None:
        """Applique `change` (qui renvoie le message de succès) et enregistre."""
        try:
            vocab = read_vocabulary()
        except (OSError, ValueError) as e:
            # Enregistrer par-dessus effacerait la liste de l'utilisateur.
            dialogs.error(f"Le fichier de vocabulaire est abîmé ({e}). Rien n'a été modifié : "
                          "corrige-le avec « Ouvrir le fichier de vocabulaire… ».")
            return
        message = change(vocab)
        if message and save_vocabulary(vocab):
            dialogs.alert("Vocabulaire mis à jour", message)
        elif message:
            dialogs.error("Le vocabulaire n'a pas pu être enregistré.")

    def add_word(self, _sender: Any) -> None:
        def change(vocab: dict[str, Any]) -> str | None:
            word = dialogs.ask("Ajouter un mot au vocabulaire",
                               "Écris-le comme tu veux le voir (nom propre, marque, terme "
                               "métier). Les variantes proches seront corrigées.")
            if not word:
                return None
            if word not in vocab["mots"]:
                vocab["mots"].append(word)
            return f"« {word} » sera respecté dans les transcriptions."
        self._edit_vocabulary(change)

    def add_correction(self, _sender: Any) -> None:
        def change(vocab: dict[str, Any]) -> str | None:
            wrong = dialogs.ask("Corriger une faute récurrente (1/2)",
                                "Écris le texte fautif, tel qu'il est transcrit.", ok="Suivant")
            if not wrong:
                return None
            right = dialogs.ask("Corriger une faute récurrente (2/2)",
                                f"Par quoi remplacer « {wrong} » ? Vide : le supprimer.")
            if right is None:
                return None
            vocab["corrections"][wrong] = right
            return f"« {wrong} » deviendra « {right} »."
        self._edit_vocabulary(change)

    def open_vocabulary(self, _sender: Any) -> None:
        if not os.path.exists(VOCAB_PATH):
            save_vocabulary(empty_vocabulary())
        macos.run([macos.OPEN, "-t", VOCAB_PATH])

    # =================================================================== historique ==
    def search_history(self, _sender: Any) -> None:
        query = dialogs.ask("Rechercher dans l'historique",
                            "Un ou plusieurs mots : les entrées qui les contiennent tous.",
                            ok="Chercher")
        if not query:
            return
        found = history.search(query)
        self._search = (query, found)
        self._refresh_history_menu()
        dialogs.alert(f"{len(found)} résultat·s pour « {query} »",
                      "Ils sont dans « Historique récent › Résultats de recherche »."
                      if found else "Aucune entrée ne correspond.")

    def clear_history(self, _sender: Any) -> None:
        if dialogs.confirm("Vider TOUT l'historique des transcriptions ? C'est irréversible.",
                           ok="Tout vider"):
            if not history.clear():
                dialogs.error("L'historique n'a pas pu être vidé.")
            self._search = None
            self._refresh_history_menu()

    def _write_export(self, prefix: str, content: str) -> str:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        extension = "md" if self.config["export_markdown"] else "txt"
        path = os.path.join(TRANSCRIPTS_DIR, f"{prefix}_{stamp}.{extension}")
        ensure_transcripts_dir()
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def _export(self, prefix: str, content: str) -> str | None:
        try:
            return self._write_export(prefix, content)
        except OSError as e:
            dialogs.error(f"Échec de l'export : {e}")
            return None

    def export_last_meeting(self, _sender: Any) -> None:
        entry = history.last("meeting")
        if entry is None:
            dialogs.error("Aucune réunion à exporter pour l'instant.")
        elif path := self._export("reunion", export_entry(entry, self.config["export_markdown"])):
            macos.run([macos.OPEN, "-R", path])

    def export_history(self, _sender: Any) -> None:
        entries = history.everything()
        if not entries:
            dialogs.error("L'historique est vide.")
        elif path := self._export("historique", export_history(
                entries, self.config["export_markdown"], datetime.datetime.now())):
            macos.run([macos.OPEN, path])

    def _show_transcript(self, entry: history.Entry) -> None:
        """Fenêtre d'une transcription. Ne touche jamais au presse-papiers d'elle-même."""
        text, title = entry["text"], f"Transcription · {mode_label(entry['mode']).lower()}"
        when = f"{day_label(entry['ts'])} {clock_label(entry['ts'])}"
        if len(text) > LONG_TEXT_CHARS:
            size = f"{when}\n\n{len(text.split())} mots"
            stored = entry["id"] is not None
            try:
                path = self._write_export("reunion" if entry["mode"] == "meeting" else "dictee",
                                          export_entry(entry, self.config["export_markdown"]))
            except OSError as e:
                log(f"export automatique : {e}")
                if dialogs.alert(title, f"{size}. Le texte est trop long pour cette fenêtre et n'a "
                                 f"pas pu être écrit dans Documents ({e.strerror}).\n\n"
                                 + ("Il est dans l'historique." if stored else
                                    "Il n'est PAS dans l'historique non plus : copie-le."),
                                 ok="Copier", cancel="Fermer") == dialogs.OK:
                    self.clipboard.copy(text)
                return
            choice = dialogs.alert(title, size + (", dans l'historique et" if stored else ",")
                                   + f" dans un fichier :\n{path}",
                                   ok="Ouvrir le texte", cancel="Fermer", other="Copier")
            if choice == dialogs.OK:
                macos.run([macos.OPEN, "-e", path])
            elif choice == dialogs.OTHER:
                self.clipboard.copy(text)
            return
        copy, save, remove, name = ("Copier", "Enregistrer les modifications", "Supprimer",
                                    "Nommer les locuteurs")
        saved = entry["id"] is not None
        buttons = [copy, save] + [remove] * saved
        if saved and detect_speaker_labels(text):
            buttons.append(name)
        clicked, edited = dialogs.edit(title, f"{when}\n\nLe texte est modifiable.", text, buttons)
        if clicked == copy:
            self.clipboard.copy(edited)
        elif clicked == save and edited.strip() and edited != text:
            self._save(entry["mode"], edited)          # nouvelle entrée, l'original reste
        elif clicked == remove and dialogs.confirm("Supprimer cette entrée de l'historique ?",
                                                   ok="Supprimer"):
            if not history.delete(entry["id"]):
                dialogs.error("L'entrée n'a pas pu être entièrement effacée.")
            self._refresh_history_menu()
        elif clicked == name:
            self._name_speakers(entry, edited)

    def name_last_meeting_speakers(self, _sender: Any) -> None:
        entry = history.last("meeting")
        if entry is None:
            dialogs.error("Aucune réunion dans l'historique.")
        else:
            self._name_speakers(entry, entry["text"])

    def _name_speakers(self, entry: history.Entry, text: str) -> None:
        """Demande un nom par locuteur. Annuler en route n'enregistre rien."""
        labels = detect_speaker_labels(text)
        if not labels:
            dialogs.error("Cette transcription ne distingue pas les locuteurs.")
            return
        mapping = {}
        for i, label in enumerate(labels, 1):
            name = dialogs.ask(f"Nommer les locuteurs ({i}/{len(labels)})",
                               f"Vrai nom de « {label} » ? Vide : ne rien changer.\n\n"
                               "Donne le MÊME nom à deux locuteurs pour les regrouper.",
                               ok="Suivant" if i < len(labels) else "Enregistrer", default=label)
            if name is None:
                return
            if name and name != label:
                mapping[label] = name
        if mapping and not history.update_text(entry["id"], rename_speakers(text, mapping)):
            dialogs.error("Les noms n'ont pas pu être enregistrés.")
        self._refresh_history_menu()

    # ========================================================= aide et diagnostic ==
    def show_guide(self, _sender: Any) -> None:
        dialogs.edit("VoixFlash : mode d'emploi", "Fais défiler pour tout lire.",
                     guide_text(self.config), [])

    def _hotkey_facts(self) -> tuple[str, bool, bool, bool | None]:
        kind = "modificateur" if hotkeys.is_modifier(self.ptt.target) else "touche ordinaire"
        alive = self._listener is not None and self._listener.is_alive()
        trusted, secure = macos.accessibility_trusted(), macos.secure_input_enabled()
        secure_label = "inconnue" if secure is None else "OUI" if secure else "non"
        report = (f"Touche : {self.config['hotkey_label']} ({kind})\n"
                  f"Écoute clavier active : {'oui' if alive else 'NON'}\n"
                  f"Accessibilité : {'accordée' if trusted else 'MANQUANTE'}\n"
                  f"Saisie sécurisée : {secure_label}")
        return report, alive, trusted, secure

    def diagnose_hotkey(self, _sender: Any) -> None:
        """Trois causes se ressemblent de l'extérieur (« rien ne se passe »)."""
        report, alive, trusted, secure = self._hotkey_facts()
        if secure:
            advice = ("Une application a activé la SAISIE SÉCURISÉE (champ mot de passe ouvert, "
                      "ou réglage du Terminal). macOS n'envoie plus les touches ordinaires : "
                      "ferme ce champ, ou quitte l'application où tu tapais un mot de passe.")
        elif not trusted:
            advice = "Autorise « Accessibilité » (menu d'aide), puis « Redémarrer VoixFlash »."
        else:
            self._rearm_needed = True
            advice = ("L'écoute s'était arrêtée. " if not alive else "") + (
                "Elle va être relancée : réessaie dans quelques secondes. Si la touche reste "
                "muette, c'est presque toujours l'autorisation « Surveillance des entrées » "
                "qui manque ou a expiré.")
        dialogs.alert("Diagnostic de la touche de dictée", f"{report}\n\n{advice}")

    def copy_system_info(self, _sender: Any) -> None:
        """Bloc à coller dans un signalement. Aucun texte dicté, vocabulaire ni historique ;
        les noms des micros y figurent, l'utilisateur en est averti."""
        chip = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
                              capture_output=True, text=True, timeout=5, check=False).stdout.strip()
        try:
            default = sd.query_devices(kind="input")
            inputs = [d["name"] for d in sd.query_devices() if d["max_input_channels"]]
            audio = (f"Entrée : {default['name']} ({default['max_input_channels']} canaux, "
                     f"{default['default_samplerate']:.0f} Hz)\nDisponibles : {', '.join(inputs)}")
        except (sd.PortAudioError, ValueError) as e:
            audio = f"Entrées audio illisibles : {e}"
        try:
            with open(DIAG_PATH, encoding="utf-8") as f:
                tail = "".join(f.readlines()[-12:])
        except OSError:
            tail = "(vide)"
        settings = "\n".join(f"  {k} = {v}" for k, v in self.config.items())
        block = (f"{APP_NAME} {APP_VERSION}\n"
                 f"macOS {platform.mac_ver()[0]}, {chip}, {CPU_THREADS} threads, "
                 f"Python {platform.python_version()}\n"
                 f"Moteur chargé : {self.engine.loaded or 'aucun'}\n{audio}\n"
                 f"{self._hotkey_facts()[0]}\n"
                 f"Séparation des locuteurs : {'prête' if speakers.ready() else 'absente'}\n"
                 f"Recherche FTS5 : {'oui' if history.fts_available() else 'non'}\n"
                 f"Réglages :\n{settings}\n\nJournal audio :\n{tail}")
        self.clipboard.copy(block)
        dialogs.alert("Informations copiées",
                      "Le bloc est dans ton presse-papiers. Il ne contient aucun texte dicté, "
                      "mais il cite le nom de tes micros : relis-le avant de le publier.")

    def show_path(self, _sender: Any) -> None:
        dialogs.alert("Autorisations VoixFlash",
                      "Dans Réglages › Confidentialité, l'entrée à activer s'appelle « Python », "
                      "pour Microphone, Accessibilité et Surveillance des entrées.\n\n"
                      "S'il faut l'ajouter à la main (bouton +), vise ce fichier :\n"
                      f"{sys.executable}")

    def open_mic_settings(self, _sender: Any) -> None:
        if self.recorder.current is None:
            self._commands.put(self.recorder.request_permission)     # l'inscrit dans la liste
        macos.open_privacy_settings("Microphone")

    def _show_welcome(self) -> None:
        dialogs.alert("Bienvenue dans VoixFlash",
                      "Autorise trois choses, depuis le menu « Aide & autorisations » :\n\n"
                      "1) Microphone : pour entendre ta voix\n"
                      "2) Accessibilité : pour coller le texte\n"
                      "3) Surveillance des entrées : pour la touche de dictée\n\n"
                      "Puis « Redémarrer VoixFlash ». Pour dicter : maintiens "
                      f"« {self.config['hotkey_label']} », parle, relâche.", ok="J'ai compris")

    # ========================================================= quitter, redémarrer ==
    def _leave(self, verb: str) -> bool:
        """Prépare la fermeture. False si l'utilisateur préfère rester."""
        capture = self.recorder.current
        if capture is not None and capture.mode == "meeting":
            if not dialogs.confirm("Une réunion s'enregistre. Elle sera CONSERVÉE et proposée à "
                                   "la transcription au prochain démarrage.", ok=verb):
                return False
        elif self._job is not None:
            kept = {"meeting": "L'enregistrement est conservé et sera reproposé au prochain "
                               "démarrage.",
                    "import": "Le texte déjà transcrit sera récupéré au prochain démarrage."}
            if not dialogs.confirm("Une transcription est en cours et va s'arrêter. "
                                   + kept.get(self._job, ""), ok=verb):
                return False
        capture = self.recorder.detach()
        if capture is not None:
            # Attente bornée : un périphérique disparu peut bloquer la fermeture.
            self.recorder.close_in_background(capture, "fermeture").join(timeout=5.0)
        if self._listener is not None:
            self._listener.stop()
        log(f"{verb}.")
        return True

    def restart_app(self, _sender: Any) -> None:
        if not self._leave("Redémarrer"):
            return
        # Seulement si CE processus est celui de launchd : sinon on relancerait l'autre
        # instance, et deux écoutes clavier se disputeraient la touche.
        if os.environ.get("XPC_SERVICE_NAME") == LAUNCHD_LABEL:
            subprocess.run(["/bin/launchctl", "kickstart", "-k",
                            f"gui/{os.getuid()}/{LAUNCHD_LABEL}"], timeout=10, check=False)
        os.execv(sys.executable, [sys.executable, "-m", "voixflash"])

    def quit_app(self, _sender: Any) -> None:
        if self._leave("Quitter"):
            rumps.quit_application()
