import threading

from voixflash.engine import Engine

WAIT = 5


class Loader:
    """Chargeur dont chaque appel attend un feu vert, pour rejouer les courses."""

    def __init__(self, failing=()):
        self.failing = set(failing)
        self.calls = []
        self.started = threading.Semaphore(0)
        self.go = threading.Semaphore(0)
        self.running = self.most = 0

    def __call__(self, name):
        self.calls.append(name)
        self.running += 1
        self.most = max(self.most, self.running)
        self.started.release()
        assert self.go.acquire(timeout=WAIT)
        self.running -= 1
        if name in self.failing:
            raise RuntimeError("absent")
        return f"moteur {name}"


def build(loader):
    events = []
    arrived = threading.Semaphore(0)

    def ready(*args):
        events.append(("ready", *args))
        arrived.release()

    def failed(*args):
        events.append(("failed", *args))
        arrived.release()
    return Engine(ready, failed, loader), events, arrived


def test_loads_then_serves():
    loader = Loader()
    engine, events, arrived = build(loader)
    engine.request("small")
    assert engine.loading and not engine.usable
    loader.go.release()
    assert engine.wait(WAIT) == "moteur small"
    assert arrived.acquire(timeout=WAIT)
    assert events == [("ready", "small", False)]
    engine.request("small")
    assert loader.calls == ["small"]


def test_latest_choice_wins_and_loads_never_overlap():
    loader = Loader()
    engine, events, arrived = build(loader)
    engine.request("small")
    assert loader.started.acquire(timeout=WAIT)
    engine.request("medium")
    engine.request("tiny", announce=True)
    loader.go.release(2)
    assert arrived.acquire(timeout=WAIT)
    assert engine.wait(WAIT) == "moteur tiny"
    assert loader.calls == ["small", "tiny"]
    assert loader.most == 1
    assert events == [("ready", "tiny", True)]


def test_failure_falls_back_to_the_last_working_model():
    loader = Loader(failing={"medium"})
    loader.go.release(10)
    engine, events, arrived = build(loader)
    engine.request("small")
    assert arrived.acquire(timeout=WAIT)
    engine.request("medium", announce=True)
    assert arrived.acquire(timeout=WAIT) and arrived.acquire(timeout=WAIT)
    assert events[1:] == [("failed", "medium", "absent", "small"), ("ready", "small", False)]
    assert engine.wait(WAIT) == "moteur small"
    assert engine.loaded == "small"


def test_first_failure_leaves_no_engine_and_can_be_retried():
    loader = Loader(failing={"small"})
    loader.go.release(10)
    engine, events, arrived = build(loader)
    engine.request("small")
    assert arrived.acquire(timeout=WAIT)
    assert events == [("failed", "small", "absent", None)]
    assert engine.wait(WAIT) is None and not engine.usable
    loader.failing.clear()
    engine.request("small")
    assert engine.wait(WAIT) == "moteur small"


def test_recording_is_allowed_while_changing_model():
    loader = Loader()
    engine, _, arrived = build(loader)
    engine.request("small")
    loader.go.release()
    assert arrived.acquire(timeout=WAIT)
    engine.request("tiny")
    assert engine.usable
    loader.go.release()
    assert engine.wait(WAIT) == "moteur tiny"
