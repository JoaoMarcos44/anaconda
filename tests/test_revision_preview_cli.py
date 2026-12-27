"""Offline CLI controls for changed rows, file moves and the exact-byte audit inventory."""
import hashlib

import pytest

from anaconda_harness import changes_context, cli, i18n
from anaconda_harness.conversation import GitScope
from anaconda_harness.question_changes import Changes
from .test_recent_changes import Repo


def args(repo):
    return ["--repo", str(repo.path), "--scope", "src", "--ledger-dir", str(repo.profile)]


def preview(repo, capsys, language, question):
    command = ["orcamento", "prever"] if language == "pt" else ["budget", "preview"]
    with i18n.using(language):
        assert cli.main([*args(repo), "--budget-bytes=4000", *command, question]) == 0
    shown = capsys.readouterr().out
    assert ("Nada foi enviado." if language == "pt" else "No data was sent.") in shown
    return shown


@pytest.mark.parametrize("insert", [False, True])
def test_repeated_rows_cannot_displace_later_edits_from_a_short_preview(tmp_path, capsys, insert):
    repo = Repo(tmp_path / "repo")
    old = ["# em revisão", *(f"produto_{n} = {n}" for n in range(150)), "# em revisão", "total = 30"]
    new = ["# conferido", *(["# novo"] if insert else []), *old[1:-1], "total = 44"]
    endings = {"src/antigo.py": "\r", "src/normal.py": "\n"}
    repo.commit({path: eol.join(old) for path, eol in endings.items()})
    commit = repo.commit({path: eol.join(new) for path, eol in endings.items()})
    shown = preview(repo, capsys, "pt", "revise o último commit")
    for path in endings:
        assert f"{path} (linhas 1–{4 + insert}, {150 + insert}–{153 + insert})" in shown.replace("-", "–")
    assert "falta de espaço" not in shown
    scope = GitScope(repo.path, "src", repo.profile)
    changed = (1, 2, 154) if insert else (1, 153)
    assert changes_context.changed_lines(scope, Changes("last", "1")) == (commit[:12], {p: changed for p in endings})
    body = repo.sources("revise o último commit", budget=4000).text
    assert body.count(f"-|total = 30\n+{153 + insert}|total = 44") == 2
    assert body.count("\n-|") == 4


@pytest.fixture
def revisions(tmp_path):
    repo = Repo(tmp_path / "repo")
    price = "# preços do mês\n# loja de teste\n# cálculo em reais\npreço = 19\n# revisado"
    files = {"src/índice.py": price, "src/número.py": "# posição\nvalor = 2\n", "src/fixo.py": "# igual",
             "src/obsoleto.py": "# removido\n", "src/total.py": "# soma\nvalor = 9\n"}
    repo.commit(files, "Antes")

    def change():
        (repo.path / "src/índice.py").rename(repo.path / "src/custo.py")
        (repo.path / "src/número.py").rename(repo.path / "src/posição.py")
        repo.commit({"src/custo.py": price.replace("19", "23"), "src/total.py": files["src/total.py"].rstrip("\n")},
                    "Depois", remove=["src/obsoleto.py"])

    return repo, files, change


@pytest.mark.parametrize("language,question,moved,edited", [
    ("pt", "revise o último commit", "Arquivos movidos sem mudança", "Arquivos movidos com alterações"),
    ("en", "review the last commit", "Files moved without changes", "Files moved with changes"),
])
def test_preview_distinguishes_moves_with_and_without_text_edits(revisions, capsys, language, question, moved, edited):
    repo, _, change = revisions
    change()
    shown = preview(repo, capsys, language, question)
    assert f"{moved}: src/número.py -> src/posição.py." in shown
    assert f"{edited}: src/índice.py -> src/custo.py." in shown
    assert "src/obsoleto.py" in shown and "src/total.py" in shown
    assert not any(word in shown for word in ("# removido", "# revisado", "valor = 2", "valor = 9"))
    sources = repo.sources(question)
    assert sources.paths == ("src/custo.py",)
    assert "src/índice.py -> src/custo.py" in sources.text
    assert "-|preço = 19\n+4|preço = 23\n5|# revisado" in sources.text


def test_cli_inventory_keeps_original_paths_and_counts_final_newline_bytes(revisions, capsys):
    repo, files, change = revisions

    def read(*options):
        rows = []
        assert cli.main([*args(repo), "--authorized", *options], on_json=rows.append) == 0
        return rows[0]

    report = read("--forensic")
    audit = report["audit_id"]
    assert cli.main(["--ledger-dir", str(repo.profile), "--report", audit, "--format", "markdown"]) == 0
    saved = capsys.readouterr().out
    assert "5 linhas" in saved and hashlib.sha256(files["src/índice.py"].encode()).hexdigest() in saved
    assert read("--compare", audit)["source_comparison"]["unchanged"] == len(files)
    change()
    comparison = read("--compare", audit)["source_comparison"]
    assert (comparison["changed"], comparison["unchanged"], comparison["unavailable"]) == (1, 1, 3)
    same, changed = comparison["files"]
    assert same["path"] == "src/fixo.py" and same["status"] == "unchanged"
    assert changed["path"] == "src/total.py" and changed["status"] == "changed"
    raw = files["src/total.py"].encode()
    assert changed["original_sha256"] == hashlib.sha256(raw).hexdigest()
    assert changed["current_sha256"] == hashlib.sha256(raw[:-1]).hexdigest()
    assert cli.main(["--ledger-dir", str(repo.profile), "--report", audit, "--format", "markdown"]) == 0
    assert capsys.readouterr().out == saved
