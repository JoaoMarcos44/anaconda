"""Independently verify Windows updates while the official Git channel may advance."""
import json
import re
import subprocess


REPOSITORY = "https://github.com/JoaoMarcos44/anaconda.git"
REFS = ("refs/heads/main", "refs/heads/stable")
UPDATED = "ANACONDA updated from the official revision."
CURRENT = "ANACONDA is already up to date with the official revision."
_READ_ORIGIN = ("from importlib.metadata import distribution; "
                "print(distribution('anaconda-research-harness').read_text('direct_url.json'))")


def installed_origin(root, python):
    raw = subprocess.check_output([python, "-I", "-c", _READ_ORIGIN], cwd=root, timeout=60)
    try:
        origin = json.loads(raw)
    except ValueError:
        raise SystemExit("Invalid installed origin metadata") from None
    if not isinstance(origin, dict):
        raise SystemExit("Missing installed origin metadata")
    return origin


def _channel(root):
    output = subprocess.check_output(["git", "ls-remote", "--exit-code", "--refs", REPOSITORY, *REFS],
                                     cwd=root, text=True, timeout=60)
    heads = {}
    for row in output.splitlines():
        fields = row.split()
        if (len(fields) != 2 or fields[1] not in REFS or fields[1] in heads
                or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", fields[0])):
            raise SystemExit("Invalid or duplicate official channel reference")
        heads[fields[1]] = fields[0]
    if "refs/heads/main" not in heads:
        raise SystemExit("The official main branch is missing")
    ref = "refs/heads/stable" if "refs/heads/stable" in heads else "refs/heads/main"
    return ref.rsplit("/", 1)[-1], heads[ref]


def _field(output, label):
    # The interactive console may print a prompt before the first label.
    if output.count(label) != 1:
        raise SystemExit(f"Expected exactly one {label.strip()} in the update output")
    return output.partition(label)[2].partition("\n")[0].strip()


def verify_updates(root, python, exe, kind, modes):
    """Require both interfaces and an unchanged launcher on a stable second-mode run."""
    previous = None
    for turn in range(4):
        mode = modes[0] if turn == 0 else modes[1]
        before = _channel(root)
        stamp = exe.stat().st_mtime_ns
        cmd, line = (["update"], None) if mode == "terminal" else (["--console"], "anaconda update\n")
        output = subprocess.check_output([exe, *cmd], cwd=root, input=line, encoding="utf-8", timeout=900)
        after = _channel(root)
        branch = _field(output, "Update channel: ")
        revision = _field(output, "Official revision verified: ")
        if (branch, revision) not in (before, after):
            raise SystemExit(f"Unobserved channel revision for {kind} via {mode}. Observed {before} and {after}")
        # The first call replaces a local archive. Each subsequent change must replace the prior Git revision.
        statuses = [line.strip() for line in output.splitlines() if UPDATED in line or CURRENT in line]
        if statuses != [CURRENT if previous == revision else UPDATED]:
            raise SystemExit(f"Missing or inconsistent update status for {kind} via {mode} at {revision}")
        origin = installed_origin(root, python)
        url, vcs = origin.get("url"), origin.get("vcs_info")
        if (not isinstance(url, str) or url.rstrip("/").casefold() != REPOSITORY.casefold()
                or not isinstance(vcs, dict) or vcs.get("vcs") != "git" or vcs.get("commit_id") != revision):
            raise SystemExit(f"Installed origin differs from the verified revision for {kind} via {mode}")
        if previous == revision and exe.stat().st_mtime_ns != stamp:
            raise SystemExit(f"Redundant installation for {kind} via {mode} at {revision}")
        print(f"Verified Windows update {kind} {mode} {turn + 1} {branch} {revision}", flush=True)
        if previous == revision and before == after:
            return
        previous = revision
    raise SystemExit(f"The official channel did not stabilize for {kind} within four calls")
