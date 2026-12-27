"""An interrupted update must always own its child until stopping it or finishing the exchange."""
import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import processes, updater


@pytest.mark.parametrize("read_error", [FileNotFoundError, ProcessLookupError, PermissionError])
@pytest.mark.parametrize("second, expected", [(ProcessLookupError, False), (PermissionError, True), (None, True)])
def test_linux_process_reaped_between_signal_probe_and_stat(monkeypatch, read_error, second, expected):
    # The same error reading stat can mean a reaped child or a host with a restricted /proc.
    probe = Mock(side_effect=[None, second() if second else None])
    read = Mock(side_effect=read_error)
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="posix", kill=probe))
    monkeypatch.setattr(processes, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes, "Path", lambda path: SimpleNamespace(read_bytes=read))
    assert processes.process_alive(12345) is expected
    read.assert_called_once_with()
    assert probe.call_count == 2
    assert all(call.args == (12345, 0) for call in probe.call_args_list)


@pytest.mark.parametrize("state, expected", [(b"Z", False), (b"X", False), (b"R", True), (b"S", True)])
def test_linux_state_is_after_the_entire_command_name(monkeypatch, state, expected):
    check = Mock()
    read = Mock(return_value=b"12345 (a) Z name) " + state + b" 1 12345 1")
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="posix", kill=check))
    monkeypatch.setattr(processes, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes, "Path", lambda path: SimpleNamespace(read_bytes=read))
    assert processes.process_alive(12345) is expected
    check.assert_called_once_with(12345, 0)


@pytest.fixture
def ctrl_c():
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield lambda: signal.raise_signal(signal.SIGINT)
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    finally:
        signal.signal(signal.SIGINT, previous)


def _program(monkeypatch, tmp_path, event, *, exchange=False):
    # Enforce a finite number of polls, and finish on our own if still running after two ticks.
    child = SimpleNamespace(returncode=None, stopped=False)
    ticks = 0
    folders = {"~older"}

    def start(*args, **kwargs):
        if exchange:
            folders.add("~install")
        event("spawn")
        return child

    def poll():
        event("poll")
        if ticks == 2:
            child.returncode = 0
        return child.returncode

    def sleep(seconds):
        nonlocal ticks
        ticks += 1
        assert ticks <= 2
        event("sleep")

    def stop(process):
        assert process is child and process.returncode is None
        event("stop")
        process.stopped = True
        process.returncode = 1

    child.poll = poll
    monkeypatch.setattr(updater, "subprocess", SimpleNamespace(Popen=start, DEVNULL=-1, CREATE_NO_WINDOW=0x08000000))
    monkeypatch.setattr(updater, "_set_aside", lambda: set(folders))
    monkeypatch.setattr(updater, "_stop", stop)
    monkeypatch.setattr(updater, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: 0.1 * ticks))

    def run(**options):
        updater._apart(["simulated"], description="atualizar", env={}, scratch=tmp_path, **options)

    return child, run


@pytest.mark.parametrize("phase", ["spawn", "poll", "sleep", "stop"])
def test_ctrl_c_even_during_launch_or_cleanup_stops_the_download(tmp_path, monkeypatch, ctrl_c, phase):
    interrupts = []

    def event(point):
        if point == phase or (phase == "stop" and point == "sleep"):
            interrupts.append(point)
            ctrl_c()

    child, run = _program(monkeypatch, tmp_path, event)
    with pytest.raises(KeyboardInterrupt):
        run()
    assert interrupts == (["sleep", "stop"] if phase == "stop" else [phase])
    assert child.stopped and child.returncode == 1


@pytest.mark.parametrize("phase", ["spawn", "poll", "sleep"])
@pytest.mark.parametrize("whole", [False, True])
def test_ctrl_c_even_during_launch_or_polling_finishes_the_exchange(tmp_path, monkeypatch, ctrl_c, phase, whole):
    interrupted = False

    def event(point):
        nonlocal interrupted
        if point == phase and not interrupted:
            interrupted = True
            ctrl_c()

    tell = Mock()
    monkeypatch.setattr(updater, "say", tell)
    child, run = _program(monkeypatch, tmp_path, event, exchange=not whole)
    try:
        run(whole=whole)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C abandoned the exchange")
    assert interrupted and not child.stopped and child.returncode == 0
    tell.assert_called_once_with("Trocando os arquivos da instalação. Espere alguns segundos.", flush=True)


def test_second_ctrl_c_while_reporting_the_exchange_keeps_waiting(tmp_path, monkeypatch, ctrl_c):
    tell = Mock(side_effect=lambda *args, **kwargs: ctrl_c())
    monkeypatch.setattr(updater, "say", tell)
    child, run = _program(monkeypatch, tmp_path, lambda point: ctrl_c() if point == "sleep" else None, exchange=True)
    try:
        run()
    except KeyboardInterrupt:
        pytest.fail("Repeated Ctrl+C abandoned the exchange")
    assert not child.stopped and child.returncode == 0
    tell.assert_called_once()


def test_custom_interrupt_handler_is_respected(tmp_path, monkeypatch, ctrl_c):
    handler = Mock()
    previous = signal.signal(signal.SIGINT, handler)
    try:
        child, run = _program(monkeypatch, tmp_path, lambda point: ctrl_c() if point == "spawn" else None)
        run()
        assert signal.getsignal(signal.SIGINT) is handler
        handler.assert_called_once()
        assert handler.call_args.args[0] == signal.SIGINT
        assert child.returncode == 0 and not child.stopped
    finally:
        signal.signal(signal.SIGINT, previous)


@pytest.mark.parametrize("whole", [False, True])
def test_repeated_ctrl_c_does_not_extend_the_exchange_deadline(tmp_path, monkeypatch, ctrl_c, whole):
    ticks = []

    def event(point):
        if point == "sleep":
            ticks.append(point)
            if len(ticks) == 1:
                ctrl_c()

    # The exchange gets one further tick, even if Ctrl+C is repeated while showing the warning.
    tell = Mock(side_effect=lambda *args, **kwargs: ctrl_c())
    monkeypatch.setattr(updater, "say", tell)
    monkeypatch.setattr(updater, "_EXCHANGE_SECONDS", 0.1)
    child, run = _program(monkeypatch, tmp_path, event, exchange=not whole)
    try:
        with pytest.raises(updater.UpdateError) as error:
            run(whole=whole)
    except KeyboardInterrupt:
        pytest.fail("Second Ctrl+C abandoned the exchange before its deadline")
    assert str(error.value) == "Tempo esgotado ao atualizar."
    assert ticks == ["sleep", "sleep"]
    assert child.stopped and child.returncode == 1
    tell.assert_called_once()


def test_failed_launch_restores_ctrl_c(tmp_path, monkeypatch, ctrl_c):
    def event(point):
        assert point == "spawn"
        raise OSError("should not escape")

    child, run = _program(monkeypatch, tmp_path, event)
    with pytest.raises(updater.UpdateError) as error:
        run()
    assert str(error.value) == "Não foi possível atualizar."
    assert not child.stopped and child.returncode is None
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_update_off_main_thread_does_not_replace_signal_handler(tmp_path, monkeypatch, ctrl_c):
    from concurrent.futures import ThreadPoolExecutor

    observations = []
    child, run = _program(monkeypatch, tmp_path, lambda point: observations.append(signal.getsignal(signal.SIGINT)))
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(run).result()
    assert observations and all(handler is signal.default_int_handler for handler in observations)
    assert not child.stopped and child.returncode == 0
