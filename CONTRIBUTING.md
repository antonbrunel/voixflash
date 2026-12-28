# Contributing

Issues and pull requests are welcome, in French or English. For anything larger than a fix, open an
issue first so nobody works for nothing.

## Set up

You need an Apple Silicon Mac and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run ruff check .
uv run mypy
uv run pytest
```

The tests use no microphone, no speech model and no real keyboard, and run in a temporary home
folder. CI runs the same three commands.

To try the app itself, first quit the installed one: two copies would both react to the dictation
key. `uv run python -m voixflash` uses the same settings and history as the installed app, and macOS
will ask for its permissions again.

## What helps

- A bug fix comes with a test that fails without it.
- The interface, comments and log messages are in French, identifiers in English.
- The log never contains dictated text.
- A change of engine, model or decoding setting comes with a measurement on real recordings: error
  rate, time and memory.
- New dependencies need a good reason. After changing one, run `uv lock` and commit `uv.lock`.

For a bug report, **Aide & autorisations > Copier les informations système** gives the version,
settings and audio state. It includes your microphone names: read it before posting.
