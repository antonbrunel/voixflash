# VoixFlash

[Lire en français](README.fr.md)

Offline dictation for Apple Silicon Macs. Hold a key, speak, let go: the text appears where your
cursor is. It also transcribes long meetings and existing audio or video files. Free, and your
voice never leaves your Mac.

VoixFlash lives in the menu bar. It is a small Python app built on
[faster-whisper](https://github.com/SYSTRAN/faster-whisper).

**Before you install:** the interface is in French only. It transcribes French and English, but
most of the text cleaning is written for French. The app is not signed or notarized by Apple. If
you want an English interface or another system, have a look at
[Handy](https://github.com/cjpais/Handy).

## What it does

- **Dictation** in any app, by holding a key or hands-free. Your clipboard is put back afterwards.
- **Meetings** up to 3 hours. The audio is written to disk as you go, so a crash does not lose the
  recording. Cancelling a transcription does not either. Press the dictation key during a meeting to
  mark a moment.
- **Files**: audio or video, transcribed block by block. You can cancel and keep the text so far.
- **Speakers** (optional): "Locuteur 1", "Locuteur 2", which you can rename or merge.
- **Your vocabulary**: names and jargon spelled your way, even when the model splits them.
- **French clean-up**: fillers ("euh"), stutters, and the subtitle credits Whisper invents on
  silence. Phone numbers and repeated digits are left alone.
- **History** on your Mac, with full-text search and text or Markdown export.

## Install

You need an Apple Silicon Mac, macOS 14 or later, and an internet connection for the setup.

```sh
git clone https://github.com/antonbrunel/voixflash.git
cd voixflash
./install.command
```

Or use **Code > Download ZIP**, unzip, and double-click `install.command`. macOS will block it
because it is not signed: open **System Settings > Privacy & Security** and click **Open Anyway**.

The installer sets up its own Python 3.12, installs the libraries at the versions and hashes in
[`uv.lock`](uv.lock), downloads the speech model and starts the app at login. It never asks for
your password. Run it again to update: permissions, settings and history are kept.

Then open the menu bar icon, **Aide & autorisations**, and grant three permissions:

| Permission | Why |
|---|---|
| Microphone | to hear you |
| Accessibility (Accessibilité) | to paste the text |
| Input Monitoring (Surveillance des entrées) | to notice the dictation key |

They appear under the name **Python**. macOS also asks for access to Documents, where exports go.
Finish with **Redémarrer VoixFlash**.

## Use

- **Dictate**: hold **right Option**, wait for the sound, speak, let go. Escape cancels. The key can
  be changed in **Touche de dictée**.
- **Meeting**: **Démarrer une réunion**, then **Arrêter la réunion**.
- **File**: **Réunions > Importer un fichier audio…**
- **Model**: *tiny* to *medium* in **Qualité / vitesse**. Bigger is slower and usually more
  accurate. The default is *small*.

## Privacy

The app goes online only to download a speech model or the speaker module, each once, from
Hugging Face and PyPI. No account and no telemetry.

Transcripts are stored unencrypted in `~/Library/Application Support/VoixFlash`. The logs never
contain what you said. Know what the permissions mean, though: like any dictation
app with a global key, it can see keystrokes. The code that handles them is in
[`hotkeys.py`](voixflash/hotkeys.py) and [`ptt.py`](voixflash/ptt.py); nothing is recorded.

See [SECURITY.md](SECURITY.md) for details and for reporting a problem.

## Limits

- No live preview: the text arrives when you let go.
- French and English mixed in one sentence come out badly.
- Speaker separation gets worse when people talk over each other.
- Whisper can mishear or invent words. Read a transcript again before relying on it.

## Uninstall

Double-click `uninstall.command`. It asks first, because it also deletes your history. Files
exported to Documents are kept.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE). The libraries keep their own licenses; pynput is LGPL-3.0.
