"""Manual restore advice and direct edits must agree with the original checkout."""
from __future__ import annotations

import errno
import hashlib
import os
import stat

import pytest

from anaconda_harness import apply_answer, i18n, implementation, ledger, patch_ui, terminal
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import CALC, DIFF_CALC, git
from tests.test_patch_ui import count_inputs

_RESTORE = "git --literal-pathspecs restore -- calc.py"
_APPLIED = CALC.replace("a - b", "a + b")


def _proposal(tmp_path, *, bom=False, eol="\n", final=True, executable=False, delete=False):
    root, profile = tmp_path / "repo", tmp_path / "profile"
    preamble = "\ufeff" if bom else ""
    source = preamble + CALC.replace("\n", eol)
    diff = DIFF_CALC.format(op="+").replace(" def soma", " " + preamble + "def soma")
    if not final:
        source = source.removesuffix(eol)
        marker = "\\ No newline at end of file\n"
        diff = diff.replace("a - b\n", "a - b\n" + marker) + marker
    if eol == "\r\n":
        diff = implementation.with_crlf(diff, lambda name: True)
    commit = fixture_repository(root, {"calc.py": source, "sibling.py": "VALUE = 10\n"}, "basic arithmetic")
    if executable:
        git(root, "update-index", "--chmod=+x", "--", "calc.py")
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "command line program")
        commit = git(root, "rev-parse", "HEAD").strip()
        assert git(root, "ls-tree", "HEAD", "calc.py").startswith("100755 ")
        (root / "calc.py").unlink()
        git(root, "restore", "--", "calc.py")
    if delete:
        mode = "100755" if executable else "100644"
        diff = (f"diff --git a/calc.py b/calc.py\ndeleted file mode {mode}\n"
                "--- a/calc.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-def soma(a, b):\n-    return a - b\n")
    with ledger.patch_attempt(profile, commit_base=commit, request_sha256=hashlib.sha256(b"sum").hexdigest()) as pid:
        ledger.transition_patch(profile, pid, "VALIDADO", diff_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                                files=["calc.py"], outcomes={"diff": diff})
    return root, profile, pid


def _state(root):
    files = {p.name: (p.read_bytes(), p.stat().st_mode) for p in root.iterdir() if p.is_file()}
    return git(root, "rev-parse", "HEAD"), (root / ".git/index").read_bytes(), files


def _later_advice(root, profile, lang, capsys):
    capsys.readouterr()
    with i18n.using(lang):
        terminal.Session(repo=root, data_dir=profile).execute("undo" if lang == "en" else "desfaça")
    return " ".join(capsys.readouterr().out.split())


def _conflict(output, lang, name="calc.py"):
    assert "restore --" not in output and "manually remove" not in output and "apague os caminhos" not in output
    assert name in output and "/patches " in output
    assert ("conflict" if lang == "en" else "conflito") in output.lower()


def _stage_only(root, name):
    target = root / name
    saved = target.read_bytes()
    target.write_bytes(b"INDEX = 31\n")
    git(root, "add", "--", name)
    target.write_bytes(saved)
    assert git(root, "show", ":" + name) == "INDEX = 31\n"
    assert target.read_bytes() == saved


@pytest.mark.parametrize("lang", ["en", "pt"])
@pytest.mark.parametrize("when", ["already-staged", "applying", "later-console"])
def test_advice_observes_staging_until_reconstruction_finishes(tmp_path, monkeypatch, capsys, lang, when):
    root, profile, pid = _proposal(tmp_path)
    target = root / "calc.py"
    if when != "applying":
        assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    staged = []
    if when == "already-staged":
        _stage_only(root, target.name)
        staged.append(_state(root))
    else:
        reconstruct = implementation._postimages

        def staging_during_reconstruction(*args, **kwargs):
            images = reconstruct(*args, **kwargs)
            assert target.read_bytes() == _APPLIED.encode()
            _stage_only(root, target.name)
            staged.append(_state(root))
            return images

        monkeypatch.setattr(implementation, "_postimages", staging_during_reconstruction)
    if when == "applying":
        answers = count_inputs(monkeypatch, ["yes" if lang == "en" else "sim", implementation.short_id(pid)])
        capsys.readouterr()
        with i18n.using(lang):
            patch_ui.handle_patch(terminal.Session(repo=root, data_dir=profile), "/aplicar", pid)
        assert len(answers) == 2
        output = " ".join(capsys.readouterr().out.split())
    else:
        output = _later_advice(root, profile, lang, capsys)
    assert staged == [_state(root)]
    assert ledger.patch_record(profile, pid)["estado"] == "APLICADO"
    _conflict(output, lang)


@pytest.mark.parametrize("bom, eol, final", [
    (False, "\n", True), (True, "\n", False), (True, "\r\n", True), (True, "\r\n", False),
])
def test_an_offered_restore_recreates_original_bytes_and_mode(tmp_path, capsys, bom, eol, final):
    root, profile, pid = _proposal(tmp_path, bom=bom, eol=eol, final=final)
    _stage_only(root, "sibling.py")
    before = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    changed = _state(root)
    original, mode = before[2]["calc.py"]
    assert changed == (*before[:2], {**before[2], "calc.py": (original.replace(b"a - b", b"a + b"), mode)})
    output = _later_advice(root, profile, "en", capsys)
    assert _RESTORE in output and "sibling.py" not in output
    assert _state(root) == changed
    git(root, "--literal-pathspecs", "restore", "--", "calc.py")
    assert _state(root)[2] == before[2]
    assert git(root, "show", ":sibling.py") == "INDEX = 31\n"


@pytest.mark.parametrize("autocrlf, eol", [("false", "\r\n"), ("true", "\n")])
@pytest.mark.parametrize("final", [True, False])
def test_do_not_recommend_an_implicit_conversion_that_changes_the_original(tmp_path, capsys, autocrlf, eol, final):
    root, profile, pid = _proposal(tmp_path, bom=True, final=final)
    git(root, "config", "core.autocrlf", autocrlf)
    target = root / "calc.py"
    original = target.read_bytes().replace(b"\n", eol.encode())
    target.write_bytes(original)
    before = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    assert target.read_bytes() == original.replace(b"a - b", b"a + b")
    changed = _state(root)
    assert changed[:2] == before[:2]
    _conflict(_later_advice(root, profile, "pt", capsys), "pt")
    assert _state(root) == changed


@pytest.mark.parametrize("change", ["line-endings", "permissions"])
def test_a_later_edit_can_match_the_checkout_defaults_but_not_the_original(tmp_path, capsys, change):
    root, profile, pid = _proposal(tmp_path, bom=True)
    target = root / "calc.py"
    default = target.stat().st_mode
    if change == "permissions" and os.name == "posix":
        target.chmod(default ^ stat.S_IRGRP)
    if change == "line-endings":
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    initial = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    assert target.stat().st_mode == initial[2]["calc.py"][1]
    if change == "permissions":
        target.chmod(stat.S_IREAD if os.name == "nt" else default)
    else:
        target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
    changed = _state(root)
    _conflict(_later_advice(root, profile, "en", capsys), "en")
    assert _state(root) == changed


@pytest.mark.parametrize("eol, final", [("\n", False), ("\r\n", True), ("\r\n", False), ("\r", False)])
def test_direct_replacement_and_undo_do_not_consume_staged_only_changes(tmp_path, eol, final):
    root, profile = tmp_path / "repo", tmp_path / "profile"
    name = "price.ts"
    source = "\ufeff// preço" + eol + "export function amount() { return 1; }" + (eol if final else "")
    fixture_repository(root, {name: source}, "pricing")
    _stage_only(root, name)
    before = _state(root)
    reply = "```ts\nexport function amount() { return 2; }\n```"
    session = terminal.Session(repo=root, data_dir=profile, last_answer=reply)
    plan = apply_answer.plan(session, path=name)
    assert not plan.refused and list(plan.files) == [name]
    apply_answer.write(session, root, plan)
    original, mode = before[2][name]
    assert _state(root) == (*before[:2], {name: (original.replace(b"return 1", b"return 2"), mode)})
    assert apply_answer.undo(session)
    assert _state(root) == before


@pytest.mark.parametrize("delete", [False, True])
def test_a_regular_executable_keeps_its_original_type_and_can_be_restored(tmp_path, capsys, delete):
    root, profile, pid = _proposal(tmp_path, executable=True, delete=delete)
    original = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    target = root / "calc.py"
    assert target.exists() != delete
    if not delete:
        assert target.read_bytes() == _APPLIED.encode()
        assert target.stat().st_mode == original[2]["calc.py"][1]
    changed = _state(root)
    assert changed[:2] == original[:2]
    output = _later_advice(root, profile, "pt", capsys)
    assert _RESTORE in output and _state(root) == changed
    git(root, "--literal-pathspecs", "restore", "--", "calc.py")
    assert _state(root)[2] == original[2]


def test_an_original_mode_missing_from_git_stops_whole_file_advice_after_deletion(tmp_path, capsys):
    root, profile, pid = _proposal(tmp_path, delete=True)
    target = root / "calc.py"
    original = target.stat().st_mode
    if os.name == "nt":
        git(root, "config", "core.autocrlf", "true")
    else:
        target.chmod(original ^ stat.S_IRGRP)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    assert not target.exists()
    before = _state(root)
    _conflict(_later_advice(root, profile, "en", capsys), "en")
    assert _state(root) == before


def test_a_regular_file_with_an_existing_second_name_is_not_split_by_a_patch(tmp_path):
    root, profile, pid = _proposal(tmp_path)
    target = root / "calc.py"
    link = root / "other.py"
    os.link(target, link)
    before = _state(root), ledger.patch_record(profile, pid)
    with pytest.raises(OSError) as refused:
        implementation.apply(profile, root, pid)
    assert refused.value.errno == errno.ELOOP
    assert target.samefile(link)
    assert (_state(root), ledger.patch_record(profile, pid)) == before


def test_compatible_crlf_restore_preserves_bom_and_absent_last_newline(tmp_path, capsys):
    root, profile, pid = _proposal(tmp_path, bom=True, final=False)
    target = root / "calc.py"
    git(root, "config", "core.autocrlf", "true")
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
    before = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    assert target.read_bytes() == before[2]["calc.py"][0].replace(b"a - b", b"a + b")
    changed = _state(root)
    assert _RESTORE in _later_advice(root, profile, "pt", capsys)
    assert _state(root) == changed
    git(root, "--literal-pathspecs", "restore", "--", "calc.py")
    assert _state(root)[2] == before[2]


@pytest.mark.parametrize("staged", [False, True])
def test_a_legacy_application_remains_sealed_readable_and_aware_of_the_index(tmp_path, capsys, staged):
    root, profile, pid = _proposal(tmp_path)
    (root / "calc.py").write_bytes(_APPLIED.encode())
    old = ledger.transition_patch(profile, pid, "APLICADO")
    assert "originais" not in old["desfechos"]
    if staged:
        _stage_only(root, "calc.py")
    before = _state(root)
    text = _later_advice(root, profile, "en", capsys)
    if staged:
        _conflict(text, "en")
    else:
        assert _RESTORE in text
    assert ledger.patch_record(profile, pid) == old
    assert ledger.verify_patch(old)["status"] == "verified"
    assert _state(root) == before


def test_undo_fingerprints_do_not_export_source_or_add_filenames_to_the_history(tmp_path, capsys):
    import json
    import re

    from anaconda_harness import cli, ledger_patches

    root, profile = tmp_path / "repo", tmp_path / "profile"
    names = ["z_calc.py", "a_calc.py"]
    markers = ["DistinctOriginalAlpha", "DistinctOriginalBeta"]
    files = {name: f"# {marker}\n\n" + CALC for name, marker in zip(names, markers, strict=True)}
    commit = fixture_repository(root, files, "two formulas")
    note = root / "private-draft.local"
    note.write_bytes(b"OnlyInTheWorkingTree\r\n")
    report = ledger.save(profile, {
        "repository": str(root), "commit": commit, "scope": ".", "model": "fixture",
        "summary": "Review of an arithmetic function.",
        "findings": [{"path": names[0], "line": 4, "quote": "return a - b",
                      "observation": "The sum subtracts.", "recommendation": "Use addition."}],
    })
    finding = report["findings"][0]["finding_id"]

    def exported(path):
        session = terminal.Session(repo=root, data_dir=profile)
        session.execute(f'/exportar {report["audit_id"]} "{path}"')
        capsys.readouterr()
        assert cli.main(["--report", report["audit_id"], "--format", "json", "--ledger-dir", str(profile)]) == 0
        return path.read_bytes(), json.loads(capsys.readouterr().out)

    initial = exported(tmp_path / "before.md")
    diff = "".join(DIFF_CALC.format(op="+").replace("calc.py", name).replace("-1,2 +1,2", "-3,2 +3,2")
                   for name in names)
    with ledger.patch_attempt(profile, commit_base=commit, request_sha256=hashlib.sha256(b"two").hexdigest()) as pid:
        pending = ledger.transition_patch(profile, pid, "VALIDADO", files=names,
                                          diff_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                                          outcomes={"diff": diff, "achados": [finding], "testes_solicitados": ["tests"]})
    ledger_patches.record_verification(profile, pid, pending["selo"]["root"], base=None, candidate=0)
    prior = ledger.patch_record(profile, pid)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    applied = ledger.patch_record(profile, pid)
    assert ledger.verify_patch(applied)["status"] == "verified"
    assert applied["arquivos"] == names
    assert all((root / name).read_bytes() == source.replace("a - b", "a + b").encode() for name, source in files.items())
    values = applied["desfechos"]["originais"]
    assert isinstance(values, list) and len(values) == len(set(values)) == len(names)
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in values)
    assert applied["desfechos"] == {**prior["desfechos"], "originais": values}
    assert [entry["desfechos"] for entry in ledger_patches.finding_links(profile)] == [{"achados": [finding]}]
    session = terminal.Session(repo=root, data_dir=profile)
    session.execute(f"/patches {pid}")
    screen = capsys.readouterr().out
    assert "return a + b" in screen
    advice = _later_advice(root, profile, "en", capsys)
    assert "git --literal-pathspecs restore -- z_calc.py a_calc.py" in advice
    final = exported(tmp_path / "after.md")
    assert initial == final
    assert ledger.load(profile, report["audit_id"]) == report
    assert ledger.patch_record(profile, pid) == applied
    visible = screen + advice + final[0].decode() + json.dumps(final[1])
    hidden = [*markers, note.name, "OnlyInTheWorkingTree"]
    assert all(text not in visible for text in [*values, *hidden])
    for file in profile.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            assert all(text.encode(encoding) not in data for text in hidden
                       for encoding in ("utf-8", "utf-16-le", "utf-16-be"))


@pytest.mark.parametrize("origin", ["tree", "info", "forced-lf", "exempt"])
def test_advice_accounts_for_live_git_attributes_without_applying_them_to_the_user(tmp_path, capsys, origin):
    root, profile, pid = _proposal(tmp_path, bom=True, final=False)
    before = _state(root)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    attributes = root / ".git/info/attributes" if origin == "info" else root / ".gitattributes"
    if origin in ("forced-lf", "exempt"):
        git(root, "config", "core.autocrlf", "true")
    rule = {"forced-lf": "text eol=lf", "exempt": "-text"}.get(origin, "text eol=crlf")
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_bytes(f"*.py {rule}\n".encode())
    staged = _state(root)
    output = _later_advice(root, profile, "en", capsys)
    assert _state(root) == staged
    if origin in ("forced-lf", "exempt"):
        assert _RESTORE in output
    else:
        _conflict(output, "en")
    git(root, "--literal-pathspecs", "restore", "--", "calc.py")
    old, mode = before[2]["calc.py"]
    expected = old if origin in ("forced-lf", "exempt") else old.replace(b"\n", b"\r\n")
    assert _state(root)[2]["calc.py"] == (expected, mode)


def test_advice_does_not_project_a_path_marked_for_a_custom_filter(tmp_path, capsys):
    root, profile, pid = _proposal(tmp_path)
    assert implementation.apply(profile, root, pid)["estado"] == "APLICADO"
    (root / ".gitattributes").write_bytes(b"*.py filter=synthetic\n")
    before = _state(root)
    _conflict(_later_advice(root, profile, "pt", capsys), "pt")
    assert _state(root) == before
