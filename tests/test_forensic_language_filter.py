"""Focus a mixed commit before reading blobs, independent of global file-count limits."""
import json

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import repository_actions
from anaconda_harness import cli, console_ui, snapshot, terminal, triage
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load
from anaconda_harness.languages import language_selection
from anaconda_harness.policy import set_policy


@pytest.mark.parametrize("selector,labels", [
    ("C++", {"C++", "C / C++ / Objective-C header"}),
    (".c", {"C", "C / C++ / Objective-C header"}),
    ("objective-c", {"Objective-C / MATLAB / Octave", "C / C++ / Objective-C header"}),
    ("MATLAB", {"Objective-C / MATLAB / Octave"}),
    ("Perl", {"Perl", "Perl / Prolog"}),
    ("F#", {"F#", "F# / Forth"}),
    ("OCaml", {"OCaml", "OCaml / Standard ML"}),
    ("R", {"R / Rebol"}),
    (".h", {"C / C++ / Objective-C header"}),
])
def test_ambiguous_source_names_remain_visible_as_candidates(selector, labels):
    resolved = language_selection([selector])
    assert set(resolved) == labels
    assert language_selection([",".join(resolved).replace(" ", "_")]) == resolved


def test_headers_in_a_cpp_project_are_candidates_with_an_explicitly_ambiguous_label(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/main.cpp": "#include \"item.h\"\n", "src/item.h": "struct Item {};\n",
                              "src/other.c": "int x;\n"}, "Headers")
    reports = []
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(tmp_path / "profile"),
                     "--language=C++", "--index"], on_json=reports.append) == 0
    assert reports[0]["languages"] == {"C++": 1, "C / C++ / Objective-C header": 1}


@pytest.fixture
def mixed(tmp_path):
    repo = tmp_path / "repo"
    profile = tmp_path / "profile"
    files = {f"src/a{i}.py": "pass\n" for i in range(snapshot.MAX_FILES + 2)}
    files.update({"src/Z.java": "class Conta {}\n", "src/last.rs": "fn ultima() {}\n",
                  "src/deny.rs": "fn denied() {}\n", "src/page.tsx": "export const Page = () => <main/>;\n"})
    fixture_repository(repo, files, "Focus")
    set_policy(profile, repo, ["src"], ["src/deny.rs"], False)
    return repo, profile, ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]


def test_source_filter_precedes_read_and_remains_in_saved_evidence(mixed, monkeypatch, capsys):
    _, profile, args = mixed
    original = triage.read_inventory
    seen = []

    def tracked(index, paths, *rest, **options):
        seen.extend(paths)
        return original(index, paths, *rest, **options)

    monkeypatch.setattr(triage, "read_inventory", tracked)
    assert cli.main([*args, "--authorized", "--forense", "--linguagem", "rust", "--language=.java"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert sorted(seen) == sorted(report["coverage"]["scanned"]) == ["src/Z.java", "src/last.rs"]
    assert report["forensics"]["language_filter"] == ["Java", "Rust"]
    assert load(profile, report["audit_id"])["forensics"] == report["forensics"]
    assert report["eligible_count"] == 2
    assert report["resource_usage"]["provider_calls"] == 0


def test_filter_uses_language_of_extension_and_works_in_search_and_index(mixed, capsys):
    _, _, args = mixed
    assert cli.main([*args, "--authorized", "--index", "--language=ts,java"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["languages"] == {"Java": 1, "TypeScript": 1}
    assert report["language_filter"] == ["Java", "TypeScript"]
    assert cli.main([*args, "--authorized", "--search=ultima", "--linguagem=.rs"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["results"][0]["path"] == "src/last.rs"
    assert report["coverage"]["language_filter"] == ["Rust"] and report["coverage"]["read_files"] == 1


def test_local_aliases_and_interactive_filter_do_not_change_scope(mixed, capsys):
    repo, profile, args = mixed
    assert cli.main(["forense", "--language", "rust", *args]) == 0
    out = capsys.readouterr().out
    assert "src/last.rs" in out and "src/Z.java" not in out
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/forense --linguagem=Rust")
    before = load(profile, session.audit_id)
    assert before["coverage"]["scanned"] == ["src/last.rs"]
    capsys.readouterr()
    session.execute("/buscar --linguagem=rs ultima")
    assert "src/last.rs" in capsys.readouterr().out
    session.execute("/forense --language=Java src/Z.java")
    assert session.scope == "src" and load(profile, session.audit_id)["coverage"]["scanned"] == ["src/Z.java"]


def test_language_completion_is_based_on_index_and_is_offline():
    ui = console_ui._ConsoleCompleter({"/analisar": "Analisar", "/buscar": "Buscar"})
    ui.paths = ["src/mod.rs", "src/Conta.java", "src/test.rs"]
    for command in ("/forense", "/buscar"):
        items = list(ui.get_completions(Document(command + " --linguagem=R"), CompleteEvent()))
        assert [item.text for item in items] == ["Rust"]


@pytest.mark.parametrize("action", [
    ["--forensic", "--language=unknown"], ["--forensic", "--language=java,"],
    ["--forensic", "--language=Rust", "--rule=ANA104"], ["--plan", "--language=Rust"],
    ["--language=Rust"], ["--language=Rust", "--slice=1"],
])
def test_invalid_language_never_reads_a_blob_or_contacts_provider(mixed, capsys, monkeypatch, action):
    _, _, args = mixed
    monkeypatch.setattr(repository_actions, "inventory", lambda *_a, **_k: pytest.fail("invalid filter read the tree"))
    assert cli.main([*args, "--authorized", *action]) == 1
    assert "language" in capsys.readouterr().err.casefold()
