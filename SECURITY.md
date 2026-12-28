# Security

## Report a problem

Use **Security > Report a vulnerability** on the GitHub page if the button is there. Otherwise open
an issue that says you have a security problem, without the details. Only the latest version is
fixed.

## What the app can do

- **See keystrokes.** The global dictation key needs Input Monitoring. Keys are compared with the
  chosen one in memory; none is stored or logged.
- **Send Cmd+V.** Pasting needs Accessibility.
- **Record the microphone**, only while the icon shows it. A recording stops by itself after 2
  minutes with the key held, 10 minutes hands-free, 3 hours in a meeting.

macOS gives these permissions to the Python binary in
`~/Library/Application Support/VoixFlash/venv`, not to a signed app. Any program able to run that
binary could use them too. This is the main weakness of an unsigned Python app.

## What is stored

Everything is in `~/Library/Application Support/VoixFlash`, unencrypted: history, vocabulary,
settings, logs without any dictated text, and the audio of meetings not transcribed yet. Exports go
to `~/Documents/VoixFlash Transcriptions`. Turn on FileVault if this matters to you.

## What is downloaded

| What | From | Checked by |
|---|---|---|
| uv, if missing | astral.sh, fixed version | HTTPS only |
| Python 3.12 | python-build-standalone, through uv | hash, by uv |
| Libraries | PyPI | hashes in `uv.lock` |
| Speech model | Hugging Face, fixed revision | HTTPS only |
| Speaker models, optional | Hugging Face, fixed revision | SHA-256 in `speakers.py` |
| sherpa-onnx, optional | PyPI, fixed version | HTTPS only |
