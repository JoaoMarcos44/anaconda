"""Read disjoint local source batches with the same commit, filters and permissions."""
import json

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, console_ui, snapshot, terminal, triage
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.integrity import verify_seal
from anaconda_harness.ledger import load
from anaconda_harness.policy import set_policy
from anaconda_harness.reporting import markdown
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    sources = {f"src/lib{i:02}.rs": f"pub fn item{i:02}() {{}}\n" for i in range(snapshot.MAX_FILES + 3)}
    files = {**sources, "src/other.py": "pass\n", "src/other.java": "class Other {}\n",
             "src/hidden.rs": "fn hidden() {}\n", "other/file.rs": "fn outside() {}\n"}
    fixture_repository(repo, files, "Batches")
    set_policy(profile, repo, ["src"], ["src/hidden.rs"], False)
    args = ["--repo", str(repo), "--ledger-dir", str(profile), "--scope", "src", "--authorized", "--language=Rust"]
    return repo, profile, args, sources


def run(args, *action):
    output = []
    assert cli.main([*args, *action], on_json=output.append) == 0
    return output[0]


def test_index_search_analysis_and_compare_agree_on_second_batch(project, monkeypatch):
    repo, profile, args, sources = project
    original = triage.read_inventory
    reads = []

    def tracked(index, paths, *rest, **opts):
        reads.extend(paths)
        return original(index, paths, *rest, **opts)

    monkeypatch.setattr(triage, "read_inventory", tracked)
    first = run(args, "--index", "--batch", "1")
    second = run(args, "--index", "--lote=2")
    selected = sorted(sources)[snapshot.MAX_FILES:]
    assert [item["path"] for item in first["files"]] == sorted(sources)[:snapshot.MAX_FILES]
    assert [item["path"] for item in second["files"]] == selected
    assert second["source_batch"] == {"number": 2, "count": 2, "eligible_files": len(sources),
                                     "files": 3, "bytes": sum(len(sources[path]) for path in selected)}
    report = run(args, "--forense", "--batch=2")
    assert set(reads) == set(report["coverage"]["scanned"]) == set(selected)
    assert report["selection_status"] == "partial"
    assert report["coverage"]["source_batch"] == second["source_batch"]
    assert report["resource_usage"]["provider_calls"] == 0 and not report["coverage"]["submitted"]
    assert verify_seal(report)["status"] == "verified"
    assert load(profile, report["audit_id"]) == report
    assert "Lote 2 de 2" in markdown(report)
    search = run(args, "--search", "item34", "--lote=2")
    assert search["results"][0]["path"] == "src/lib34.rs"
    assert search["coverage"]["source_batch"] == second["source_batch"]
    assert run(args, "--search", "item34", "--lote=1")["results"] == []
    comparison = run(args[:-1], "--compare", report["audit_id"])
    assert comparison["source_comparison"]["unchanged"] == len(selected)
    assert not any(key in json.dumps(report["forensics"]) for key in ("src/hidden.rs", "src/other.py"))


@pytest.mark.parametrize("rich", [False, True])
def test_console_batch_filters_can_be_reordered(project, request, rich, capsys):
    if rich:
        request.getfixturevalue("rich_tty")
    repo, profile, _, _ = project
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/forense --lote=2 --linguagem=Rust")
    out = " ".join(capsys.readouterr().out.split())
    assert "Batch 2 of 2" in out and "src/lib34.rs" in out and "src/lib00.rs" not in out
    assert "Committed sources" in out and "Languages" in out and "Rust" in out
    assert "No source code was executed" in out and "Python rules" in out
    assert "Fontes" not in out and "Linguagens" not in out
    session.execute("/buscar --language rs --batch 1 item34")
    out = " ".join(capsys.readouterr().out.split())
    assert "Batch 1 of 2" in out and "--batch=2" in out and "src/lib34.rs" not in out
    session.execute("/buscar --lote=2 --linguagem=rs item34")
    assert "src/lib34.rs:1" in capsys.readouterr().out
    assert session.scope == "src"


def test_shell_alias_and_completion(project, capsys):
    _, _, args, _ = project
    assert cli.main(["forense", *args, "--lote=2"]) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "Batch 2 of 2" in text and "src/lib34.rs" in text
    ui = console_ui._ConsoleCompleter({"/analisar": "Analisar", "/buscar": "Buscar"})
    ui.paths = ["src/lib34.rs", "src/Other.java"]
    for query, wanted in [("/forense --lote=2 --linguagem=R", "Rust"),
                          ("/buscar --linguagem=Rust --lote=2 defs:item34@src/li", "src/lib34.rs")]:
        assert [item.text for item in ui.get_completions(Document(query), CompleteEvent())] == [wanted]


def test_filtered_index_updates_only_visible_path_suggestions_and_never_reads_blobs(project, capsys, monkeypatch):
    repo, profile, args, sources = project
    monkeypatch.setattr(snapshot, "_read_files", lambda *_a, **_k: pytest.fail("index read blobs"))
    monkeypatch.setattr(repository_actions.codex, "review", lambda *_a, **_k: pytest.fail("index contacted a provider"))
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/indexar --linguagem=Rust --lote=2")
    out = capsys.readouterr().out
    assert "Batch 2 of 2" in out and "src/lib34.rs" in out and "src/hidden.rs" not in out
    assert session.paths == tuple(sorted(sources)[snapshot.MAX_FILES:])
    assert session.indexed_directory == session.scope == "src"
    session.execute("/index --batch 1 --language Java")
    assert session.paths == ("src/other.java",)
    session.execute("/indexar")
    assert set(session.paths) == {*sources, "src/other.py", "src/other.java"}
    capsys.readouterr()
    assert cli.main(["indexar", *args, "--lote=2"]) == 0
    out = capsys.readouterr().out
    assert "Batch 2 of 2" in out and "src/lib34.rs" in out and "src/lib00.rs" not in out


def test_index_completion_can_switch_language_after_a_filtered_batch():
    ui = console_ui._ConsoleCompleter({"/indexar": "Índice", "/buscar": "Buscar"})
    ui.paths = ["src/store.rs"]
    for line in ("/indexar --lote=1 --linguagem=Jav", "/index --language Jav", "/indexar --linguagem=Rust,Jav"):
        choices = list(ui.get_completions(Document(line), CompleteEvent()))
        assert [(item.text, item.start_position) for item in choices] == [("Java", -3), ("JavaScript", -3)]
    assert not list(ui.get_completions(Document("/buscar --linguagem=Jav"), CompleteEvent()))


@pytest.mark.parametrize("arg", ["--lote=0", "--linguagem=unknown", "--language Rust --lote=1 extra"])
def test_index_rejects_invalid_filters_before_reading_the_tree(project, monkeypatch, arg):
    repo, profile, _, _ = project
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    monkeypatch.setattr(session, "repository_action", lambda *_a, **_k: pytest.fail("invalid index"))
    with pytest.raises(ValueError, match="batch|language|Use /index"):
        session.execute("/indexar " + arg)


@pytest.mark.parametrize("flags", [["--lote=0", "--forense"], ["--lote=-1", "--search=total"],
                                   ["--lote=3", "--forense"], ["--batch=1", "--plan"], ["--batch=1"]])
def test_invalid_batch_never_reads_blobs_or_contacts_provider(project, monkeypatch, capsys, flags):
    _, _, args, _ = project
    monkeypatch.setattr(snapshot, "_read_files", lambda *_a, **_k: pytest.fail("blob read"))
    monkeypatch.setattr(repository_actions.codex, "review", lambda *_a, **_k: pytest.fail("provider"))
    assert cli.main([*args[:-1], *flags]) == 1
    assert "batch" in capsys.readouterr().err.casefold()
