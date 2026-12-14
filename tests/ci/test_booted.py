"""testing.booted() keeps a never-healthy container long enough to explain it."""

import pytest

from unifi_containers import testing


class _Wrapped:
    def __init__(self, states):
        self.states = list(states)
        self.attrs = {}

    def reload(self):
        self.attrs = {"State": self.states.pop(0) if len(self.states) > 1 else self.states[0]}


class _Container:
    """Records the order of start, diagnostics and stop."""

    def __init__(self, events, states):
        self.events = events
        self.wrapped = _Wrapped(states)

    def start(self):
        self.events.append("start")
        return self

    def stop(self):
        self.events.append("stop")

    def get_wrapped_container(self):
        return self.wrapped


STARTING = {
    "Status": "running",
    "StartedAt": "2026-12-13T19:00:00Z",
    "Health": {"Status": "starting"},
}
UNHEALTHY = {
    "Status": "running",
    "StartedAt": "2026-12-13T19:00:00Z",
    "Health": {
        "Status": "unhealthy",
        "Log": [{"Start": "2026-12-13T19:05:00Z", "ExitCode": 1}],
    },
}


@pytest.mark.parametrize(
    "states,error",
    [([STARTING], TimeoutError), ([STARTING, UNHEALTHY], RuntimeError)],
    ids=["timed-out", "unhealthy"],
)
def test_diagnostics_run_before_the_container_is_removed(monkeypatch, states, error):
    # testcontainers' own wait removed the container before raising, so every
    # diagnostic exec met "No such container".
    events = []
    monkeypatch.setattr(testing, "dump_boot_diagnostics", lambda c: events.append("dump"))
    monkeypatch.setattr(testing.time, "sleep", lambda seconds: None)
    clock = iter(range(0, 10_000, 10))
    monkeypatch.setattr(testing.time, "monotonic", lambda: next(clock))
    container = _Container(events, states)
    with pytest.raises(error):
        with testing.booted(container, timeout=15):
            pass
    assert events == ["start", "dump", "stop"]


def test_a_healthy_boot_is_handed_over_and_then_removed(monkeypatch):
    events = []
    healthy = dict(STARTING, Health={"Status": "healthy"})
    container = _Container(events, [healthy])
    with testing.booted(container, timeout=1) as running:
        assert running is container
        events.append("test")
    assert events == ["start", "test", "stop"]
