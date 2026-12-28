# VoixFlash

Menu bar dictation app for macOS, Python 3.12. Checks: `uv run ruff check .`, `uv run mypy`,
`uv run pytest`.

## Map

- `voixflash/app.py`: menus, state, threads (listed at the top of the file).
- `ptt.py`: dictation key logic, no keyboard. `hotkeys.py`: keyboard listener.
- `recorder.py`: microphone and crash-safe backup. `media.py`: files and samples.
- `engine.py`: Whisper loading. `transcription.py`: audio to text. `speakers.py`: who speaks.
- `text.py`: clean-up. `transcript.py`: layout, exports. `history.py`: SQLite.
- `guide.py`: the manual shown in the app. Update it with any visible change.

## Rules

- Never start the real app or load a model in a test. A second running copy reacts to the same key
  and pastes twice.
- UI work happens on the main thread, through `_post` or `_post_dialog`.
- The PortAudio callback does no disk access, no logging, no waiting.
- The keyboard callback returns at once: macOS disables a slow event tap.
- A meeting's audio is deleted only after its full text is in the database. Cancelling keeps it.
- Speaker separation runs in a child process: sherpa-onnx holds the GIL while it computes.
- Nothing at startup may raise or wait for `~/Documents`: launchd restarts a crashed app forever, and
  macOS blocks the first access until the user answers.
- `install.command` waits for the `demarre` file, written once the main loop runs.
- Dictated text never goes to a log.
- The installer reuses an existing Python environment: macOS permissions are tied to that binary.
- pynput internals are overridden in `hotkeys.py`: read its source before changing its version.
- Interface and comments in French, no em or en dashes, no emoji.
