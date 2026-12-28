"""The Windows job must confirm every process within one shared deadline."""
from types import SimpleNamespace

import pytest

from anaconda_harness import windows_job


WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
WAIT_FAILED = 0xFFFFFFFF
JOB = 73


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class Kernel:
    def __init__(self, clock, wait):
        self.clock = clock
        self.wait = wait
        self.opened = []
        self.closed = []
        self.waited = []
        self.terminated = []
        self.confirmed = set()

    def TerminateJobObject(self, job, code):
        self.terminated.append((job, code))

    def WaitForSingleObject(self, handle, milliseconds):
        assert type(milliseconds) is int and 0 <= milliseconds <= 5000
        self.waited.append((handle, milliseconds, self.clock.now))
        assert len(self.waited) <= 5008, "cleanup kept waiting after its deadline"
        result = self.wait(self, handle, milliseconds)
        if result == WAIT_OBJECT_0:
            self.confirmed.add(handle)
        return result

    def CloseHandle(self, handle):
        self.closed.append(handle)


def _setup(monkeypatch, wait, members=(11,)):
    clock = Clock()
    kernel = Kernel(clock, wait)

    def member(api, job, pid, stack):
        assert api is kernel and job == JOB
        kernel.opened.append(pid)
        stack.callback(kernel.CloseHandle, pid)
        return pid

    monkeypatch.setattr(windows_job, "time", clock)
    monkeypatch.setattr(windows_job, "_process_ids", lambda *_: [pid for pid in members if pid not in kernel.confirmed])
    monkeypatch.setattr(windows_job, "_member_handle", member)
    return clock, kernel


def _closed(kernel):
    assert sorted(kernel.opened) == sorted(kernel.closed)
    assert len(kernel.closed) == len(set(kernel.closed))


def test_timeout_just_before_deadline_requires_another_confirmation(monkeypatch):
    def wait(kernel, handle, milliseconds):
        if len(kernel.waited) == 1:
            kernel.clock.now = 4.9996
            return WAIT_TIMEOUT
        assert kernel.clock.now < 5
        return WAIT_OBJECT_0

    clock, kernel = _setup(monkeypatch, wait)
    windows_job._terminate_and_wait(kernel, JOB)
    assert kernel.terminated == [(JOB, 1)]
    assert [handle for handle, _, _ in kernel.waited] == [11, 11]
    assert 0 <= kernel.waited[1][1] <= 1 and clock.now < 5
    _closed(kernel)


def test_five_seconds_are_shared_across_all_processes(monkeypatch):
    def wait(kernel, handle, milliseconds):
        if handle == 11:
            assert milliseconds >= 4125
            kernel.clock.now = 4.125
        else:
            assert handle == 22 and 500 <= milliseconds <= 875
            kernel.clock.now = 4.625
        return WAIT_OBJECT_0

    clock, kernel = _setup(monkeypatch, wait, members=(11, 22))
    windows_job._terminate_and_wait(kernel, JOB)
    assert [handle for handle, _, _ in kernel.waited] == [11, 22]
    assert kernel.terminated == [(JOB, 1)] and clock.now == 4.625
    _closed(kernel)


def test_unconfirmed_process_fails_at_the_shared_deadline(monkeypatch):
    def wait(kernel, handle, milliseconds):
        if kernel.clock.now < 4:
            kernel.clock.now = 4.0
        elif kernel.clock.now < 5:
            assert milliseconds <= 1000
            kernel.clock.now = min(5.0, kernel.clock.now + max(milliseconds, 1) / 1000)
        else:
            assert milliseconds == 0
        return WAIT_TIMEOUT

    clock, kernel = _setup(monkeypatch, wait)
    with pytest.raises(OSError):
        windows_job._terminate_and_wait(kernel, JOB)
    assert clock.now == 5.0
    assert all(milliseconds == 0 for _, milliseconds, at in kernel.waited if at >= 5)
    _closed(kernel)


def test_an_exhausted_deadline_never_restarts_for_the_next_process(monkeypatch):
    def wait(kernel, handle, milliseconds):
        if handle == 11:
            kernel.clock.now = 5.0
            return WAIT_OBJECT_0
        assert handle == 22 and milliseconds == 0
        return WAIT_TIMEOUT

    clock, kernel = _setup(monkeypatch, wait, members=(11, 22))
    with pytest.raises(OSError):
        windows_job._terminate_and_wait(kernel, JOB)
    assert clock.now == 5.0
    assert all(milliseconds == 0 for _, milliseconds, at in kernel.waited if at >= 5)
    _closed(kernel)


def test_descendant_seen_after_termination_also_needs_confirmation(monkeypatch):
    clock, kernel = _setup(monkeypatch, lambda *_: WAIT_OBJECT_0, members=(11,))

    def snapshots(*_):
        members = (11, 22) if kernel.terminated else (11,)
        return [pid for pid in members if pid not in kernel.confirmed]

    monkeypatch.setattr(windows_job, "_process_ids", snapshots)
    windows_job._terminate_and_wait(kernel, JOB)
    assert kernel.terminated == [(JOB, 1)] and clock.now == 0
    assert [handle for handle, _, _ in kernel.waited] == [11, 22]
    _closed(kernel)


@pytest.mark.parametrize("stage", ["member", "terminate", "second-snapshot", "wait-exception", "wait-failed"])
def test_other_errors_propagate_and_close_acquired_handles(monkeypatch, stage):
    failure = OSError("synthetic job failure")
    _, kernel = _setup(monkeypatch, lambda *_: WAIT_FAILED, members=(11, 22))
    if stage == "member":
        original = windows_job._member_handle

        def failing_member(api, job, pid, stack):
            if pid == 22:
                raise failure
            return original(api, job, pid, stack)

        monkeypatch.setattr(windows_job, "_member_handle", failing_member)
    elif stage == "terminate":
        def failing_terminate(*_):
            raise failure

        monkeypatch.setattr(kernel, "TerminateJobObject", failing_terminate)
    elif stage == "second-snapshot":
        calls = []

        def failing_snapshot(*_):
            calls.append(1)
            if len(calls) == 2:
                raise failure
            return [11, 22]

        monkeypatch.setattr(windows_job, "_process_ids", failing_snapshot)
    elif stage == "wait-exception":
        def failing_wait(*_):
            raise failure

        kernel.wait = failing_wait
    else:
        def win_error(code):
            assert code == 123
            return failure

        fake_ctypes = SimpleNamespace(get_last_error=lambda: 123, WinError=win_error)
        monkeypatch.setattr(windows_job, "ctypes", fake_ctypes)

    with pytest.raises(OSError) as caught:
        windows_job._terminate_and_wait(kernel, JOB)
    assert caught.value is failure
    assert kernel.opened == ([11] if stage == "member" else [11, 22])
    _closed(kernel)
