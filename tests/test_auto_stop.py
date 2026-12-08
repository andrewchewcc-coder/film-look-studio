"""The engine must not stop under an open window just because the Mac slept (pings can't arrive then)."""
import time

import pytest

from filmlook import server


class _Clock:
    def __init__(self, steps):
        self.now, self.steps = 1000.0, list(steps)

    def time(self):
        return self.now

    def sleep(self, _s):
        if not self.steps:
            raise _Done
        self.now += self.steps.pop(0)


class _Done(Exception):
    pass


def _run(monkeypatch, steps, last_seen):
    clock = _Clock(steps)
    monkeypatch.setattr(time, "time", clock.time)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    monkeypatch.setattr(server, "_busy", lambda: False)
    stopped = []
    monkeypatch.setattr(server, "_stop_soon", lambda: stopped.append(clock.now))
    server._last_seen[0] = 1000.0 + last_seen
    try:
        server._auto_stop_watch()
    except _Done:
        pass
    return stopped


def test_sleep_does_not_stop_the_engine(monkeypatch):
    # 2 hours asleep, then a few normal checks: the window gets its 10 minutes again
    assert _run(monkeypatch, [7200, 30, 30, 30], 0) == []


def test_no_window_still_stops(monkeypatch):
    assert _run(monkeypatch, [30] * 25, 0)          # 12.5 minutes awake with no ping
