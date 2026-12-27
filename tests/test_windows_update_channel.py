"""The Windows update check follows observed channel changes without skipping its no-op proof."""
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess

import pytest


REPOSITORY = "https://github.com/JoaoMarcos44/anaconda.git"
A, B, C, D = (letter * 40 for letter in "abcd")
MODES = [("wheel", ("terminal", "console")), ("sdist", ("console", "terminal"))]


def refs(main=A, stable=None):
    rows = f"{main}\trefs/heads/main\n"
    if stable is not None:
        rows += f"{stable}\trefs/heads/stable\n"
    return rows


def origin(commit=A, *, url=REPOSITORY, vcs="git"):
    return {"url": url, "vcs_info": {"vcs": vcs, "commit_id": commit}}


def update(commit=A, *, channel="main", changes_launcher=False, installed=None, output=None):
    return {"commit": commit, "channel": channel, "changes_launcher": changes_launcher,
            "installed": installed, "output": output}


class Simulation:
    def __init__(self, root, snapshots, updates):
        self.root = root
        self.python = root / "python.exe"
        self.exe = root / "anaconda.exe"
        self.exe.write_bytes(b"synthetic launcher")
        self.timestamp = 1_600_000_000_000_000_000
        os.utime(self.exe, ns=(self.timestamp, self.timestamp))
        self.snapshots = list(snapshots)
        self.updates = list(updates)
        self.queries = 0
        self.calls = []
        self.reads = 0
        self.installed = {"url": "file:///local-package.whl", "archive_info": {}}

    def check_output(self, command, **options):
        command = [str(part) for part in command]
        assert Path(options["cwd"]) == self.root

        if Path(command[0]).name.lower() in ("git", "git.exe"):
            assert "ls-remote" in command and "--refs" in command
            assert REPOSITORY in command
            assert "refs/heads/main" in command and "refs/heads/stable" in command
            assert self.queries in (2 * len(self.calls), 2 * len(self.calls) - 1)
            assert self.snapshots, "unexpected channel lookup"
            self.queries += 1
            return self.snapshots.pop(0)

        if command[0] == str(self.python):
            assert command[1:3] == ["-I", "-c"] and "direct_url.json" in command[3]
            self.reads += 1
            return json.dumps(self.installed).encode("utf-8")

        assert command[0] == str(self.exe), f"unexpected command: {command!r}"
        assert self.queries == 2 * len(self.calls) + 1, "missing lookup before update"
        assert self.updates, "unexpected update invocation"
        if command[1:] == ["update"]:
            mode = "terminal"
            assert options.get("input") is None
        else:
            assert command[1:] == ["--console"]
            mode = "console"
            assert options.get("input") == "anaconda update\n"
        self.calls.append(mode)
        step = self.updates.pop(0)
        self.installed = step["installed"] if step["installed"] is not None else origin(step["commit"])
        if step["changes_launcher"]:
            self.timestamp += 1_000_000_000
            os.utime(self.exe, ns=(self.timestamp, self.timestamp))
        if step["output"] is not None:
            return step["output"]
        prompt = "ANACONDA> " if mode == "console" else ""
        status = ("ANACONDA updated from the official revision." if step["changes_launcher"]
                  else "ANACONDA is already up to date with the official revision.")
        return (f"{prompt}Update channel: {step['channel']}\n{status}\n"
                f"Official revision verified: {step['commit']}\n")

    def verify(self, monkeypatch, kind, modes):
        monkeypatch.setattr(subprocess, "check_output", self.check_output)

        def forbidden(*args, **kwargs):
            pytest.fail("the verifier started an actual subprocess")

        monkeypatch.setattr(subprocess, "run", forbidden)
        monkeypatch.setattr(subprocess, "Popen", forbidden)
        monkeypatch.setattr(socket, "socket", forbidden)
        monkeypatch.setattr(socket, "create_connection", forbidden)
        verifier = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_windows_update.py"))
        return verifier["verify_updates"](self.root, self.python, self.exe, kind, modes)


@pytest.mark.parametrize("kind,modes", MODES)
def test_constant_channel_checks_both_interfaces_and_noop(tmp_path, monkeypatch, kind, modes):
    sim = Simulation(tmp_path, [refs()] * 4, [update(changes_launcher=True), update()])
    sim.verify(monkeypatch, kind, modes)
    assert sim.calls == list(modes)
    assert sim.queries == 4 and sim.reads >= 2


@pytest.mark.parametrize("kind,modes", MODES)
def test_channel_advance_between_interfaces_requires_another_noop(tmp_path, monkeypatch, kind, modes):
    sim = Simulation(tmp_path, [refs(A)] * 2 + [refs(B)] * 4,
                     [update(A, changes_launcher=True), update(B, changes_launcher=True), update(B)])
    sim.verify(monkeypatch, kind, modes)
    assert sim.calls == [*modes, modes[1]]
    assert sim.queries == 6


@pytest.mark.parametrize("selected", [A, B], ids=["before", "after"])
def test_update_can_select_either_independently_observed_revision(tmp_path, monkeypatch, selected):
    snapshots = [refs(A), refs(B)] + [refs(B)] * (4 if selected == A else 2)
    steps = [update(selected, changes_launcher=True)]
    if selected == A:
        steps.append(update(B, changes_launcher=True))
    steps.append(update(B))
    sim = Simulation(tmp_path, snapshots, steps)
    sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == (["terminal", "console", "console"] if selected == A else ["terminal", "console"])
    assert sim.queries == 2 * len(sim.calls)


def test_main_can_move_while_the_selected_stable_channel_stays_fixed(tmp_path, monkeypatch):
    snapshots = [refs(A, C), refs(B, C), refs(B, C), refs(D, C)]
    sim = Simulation(tmp_path, snapshots,
                     [update(C, channel="stable", changes_launcher=True), update(C, channel="stable")])
    sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal", "console"] and sim.queries == 4


def test_stable_creation_replaces_main_and_still_requires_noop(tmp_path, monkeypatch):
    snapshots = [refs(A)] * 2 + [refs(B, C)] * 4
    sim = Simulation(tmp_path, snapshots, [update(A, changes_launcher=True),
                                          update(C, channel="stable", changes_launcher=True),
                                          update(C, channel="stable")])
    sim.verify(monkeypatch, "sdist", MODES[1][1])
    assert sim.calls == ["console", "terminal", "terminal"] and sim.queries == 6


def test_unobserved_intermediate_revision_never_counts_as_verified(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A), refs(C)] * 4,
                     [update(B, changes_launcher=True)] + [update(B)] * 3)
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert len(sim.calls) <= 4


def test_wrong_revision_is_rejected_when_both_snapshots_agree(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A)] * 2, [update(B, changes_launcher=True)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal"]


def test_main_is_not_selected_when_stable_exists(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A, B)] * 2, [update(A, changes_launcher=True)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal"]


@pytest.mark.parametrize("bad_origin", [
    origin(A, url="https://example.invalid/anaconda.git"),
    origin(A, url=REPOSITORY + "/other"),
    origin(A, vcs="hg"),
    origin(B),
    {"url": REPOSITORY, "vcs_info": {"vcs": "git"}},
    {"vcs_info": {"vcs": "git", "commit_id": A}},
], ids=["wrong-url", "url-prefix", "wrong-vcs", "wrong-commit", "missing-commit", "missing-url"])
def test_invalid_installed_origin_fails_without_retry(tmp_path, monkeypatch, bad_origin):
    sim = Simulation(tmp_path, [refs(A)] * 2,
                     [update(A, changes_launcher=True, installed=bad_origin)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal"]


def test_origin_is_checked_after_the_second_interface_too(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A)] * 4, [update(A, changes_launcher=True),
                                              update(A, installed=origin(A, vcs="hg"))])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "sdist", MODES[1][1])
    assert sim.calls == ["console", "terminal"]


@pytest.mark.parametrize("output", [
    f"Update channel: stable\nANACONDA updated from the official revision.\nOfficial revision verified: {A}\n",
    f"Update channel: main\nANACONDA updated from the official revision.\nOfficial revision verified: {B}\n",
    f"Update channel: main\nANACONDA updated from the official revision.\nOfficial revision verified: {A}f\n",
    "Update channel: main\nANACONDA updated from the official revision.\n",
    (f"Update channel: main\nANACONDA updated from the official revision.\n"
     f"Official revision verified: {A}\nOfficial revision verified: {B}\n"),
    (f"Update channel: main\nUpdate channel: stable\nANACONDA updated from the official revision.\n"
     f"Official revision verified: {A}\n"),
], ids=["wrong-channel", "wrong-sha", "sha-prefix", "missing-sha", "ambiguous-sha", "ambiguous-channel"])
def test_invalid_reported_channel_or_revision_is_rejected(tmp_path, monkeypatch, output):
    sim = Simulation(tmp_path, [refs(A)] * 2, [update(A, changes_launcher=True, output=output)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal"]


@pytest.mark.parametrize("response", [
    "",
    f"{A}\trefs/heads/stable\n",
    f"short\trefs/heads/main\n",
    refs(A) + refs(B),
    refs(A) + f"{B}\trefs/heads/other\n",
], ids=["empty", "missing-main", "bad-sha", "duplicate-main", "unexpected-ref"])
def test_malformed_channel_snapshot_fails_closed(tmp_path, monkeypatch, response):
    sim = Simulation(tmp_path, [response], [])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == []


def test_reinstalling_the_same_revision_is_not_a_noop(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A)] * 4,
                     [update(A, changes_launcher=True), update(A, changes_launcher=True)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal", "console"]


def test_an_update_report_cannot_count_as_a_noop_even_with_the_same_timestamp(tmp_path, monkeypatch):
    report = (f"Update channel: main\nANACONDA updated from the official revision.\n"
              f"Official revision verified: {A}\n")
    sim = Simulation(tmp_path, [refs(A)] * 4, [update(A, changes_launcher=True), update(A, output=report)])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "sdist", MODES[1][1])
    assert sim.calls == ["console", "terminal"]


def test_an_advance_during_the_noop_requires_rechecking_the_selected_channel(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A)] * 3 + [refs(B)] * 5, [
        update(A, changes_launcher=True), update(A), update(B, changes_launcher=True), update(B),
    ])
    sim.verify(monkeypatch, "sdist", MODES[1][1])
    assert sim.calls == ["console", "terminal", "terminal", "terminal"]
    assert sim.queries == 8 and sim.reads == 4


def test_continuously_moving_channel_fails_after_four_updates(tmp_path, monkeypatch):
    commits = [A, B, C, D]
    sim = Simulation(tmp_path, [row for commit in commits for row in (refs(commit), refs(commit))],
                     [update(commit, changes_launcher=True) for commit in commits])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal", "console", "console", "console"]
    assert sim.queries == 8


UPDATED = "ANACONDA updated from the official revision."
CURRENT = "ANACONDA is already up to date with the official revision."


def reported_update(status, *, commit=A, channel="main"):
    lines = [f"Update channel: {channel}"]
    if status:
        lines.append(status)
    lines.append(f"Official revision verified: {commit}")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("kind,modes", MODES)
def test_real_update_message_order_is_accepted(tmp_path, monkeypatch, kind, modes):
    sim = Simulation(tmp_path, [refs(A)] * 4, [
        update(A, changes_launcher=True, output=reported_update(UPDATED)),
        update(A, output=reported_update(CURRENT)),
    ])
    sim.verify(monkeypatch, kind, modes)
    assert sim.calls == list(modes)


@pytest.mark.parametrize("kind,modes", MODES)
@pytest.mark.parametrize("status", ["", CURRENT, f"{UPDATED}\n{UPDATED}", f"{UPDATED}\n{CURRENT}"],
                         ids=["missing", "already-current", "duplicate", "contradictory"])
def test_initial_archive_install_requires_one_update_report(tmp_path, monkeypatch, kind, modes, status):
    sim = Simulation(tmp_path, [refs(A)] * 4, [
        update(A, changes_launcher=True, output=reported_update(status)),
        update(A),
    ])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, kind, modes)
    assert sim.calls == [modes[0]]


@pytest.mark.parametrize("status", [f"{CURRENT}\n{CURRENT}", f"{CURRENT}\n{UPDATED}"],
                         ids=["duplicate", "contradictory"])
def test_noop_requires_one_unambiguous_status(tmp_path, monkeypatch, status):
    sim = Simulation(tmp_path, [refs(A)] * 4, [
        update(A, changes_launcher=True),
        update(A, output=reported_update(status)),
    ])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal", "console"]


def test_negated_noop_status_is_not_accepted_as_a_noop(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, [refs(A)] * 4, [
        update(A, changes_launcher=True),
        update(A, output=reported_update(f"NOT {CURRENT}")),
    ])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, "wheel", MODES[0][1])
    assert sim.calls == ["terminal", "console"]


@pytest.mark.parametrize("kind,modes", MODES)
@pytest.mark.parametrize("channel,snapshot", [("main", refs(B)), ("stable", refs(A, B))],
                         ids=["main-advances", "stable-appears"])
@pytest.mark.parametrize("status", ["", CURRENT], ids=["missing", "already-current"])
def test_new_channel_revision_requires_update_report(tmp_path, monkeypatch, kind, modes, channel, snapshot, status):
    sim = Simulation(tmp_path, [refs(A)] * 2 + [snapshot] * 4, [
        update(A, changes_launcher=True),
        update(B, channel=channel, changes_launcher=True,
               output=reported_update(status, commit=B, channel=channel)),
        update(B, channel=channel),
    ])
    with pytest.raises(SystemExit):
        sim.verify(monkeypatch, kind, modes)
    assert sim.calls == list(modes)
