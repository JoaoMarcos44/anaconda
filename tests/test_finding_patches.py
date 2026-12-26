"""A patch that was asked for a finding is remembered by both screens: that of the finding and that of the applied patch."""
from contextlib import closing
import json
import subprocess

from anaconda_harness import finding_patches, ledger, terminal_history
from anaconda_harness.snapshot import repository_root
from anaconda_harness.workflow import status, transition
from tests.test_finding_request import console  # noqa: F401 - the fixture

DIFF = """diff --git a/loja/preco.py b/loja/preco.py
--- a/loja/preco.py
+++ b/loja/preco.py
@@ -2,4 +2,4 @@ import os
 
 
 def total(itens):
-    return sum(itens)
+    return sum(itens or [0])
diff --git a/tests/test_total_vazio.py b/tests/test_total_vazio.py
new file mode 100644
--- /dev/null
+++ b/tests/test_total_vazio.py
@@ -0,0 +1,5 @@
+from loja.preco import total
+
+
+def test_total_vazio():
+    assert total([]) == 0
"""


def proposal():
    return json.dumps({"justificativa": "Recusa a lista vazia", "arquivos_tocados": ["loja/preco.py", "tests/test_total_vazio.py"], "testes_novos": ["tests/test_total_vazio.py"], "riscos": [], "patch": DIFF})


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def _asked(console, path="loja/preco.py"):  # noqa: F811
    console.session.execute(f"corrija {console.short[path]}")
    return ledger.patches(console.session.data_dir)[0]


def test_the_record_of_the_patch_has_the_finding_and_its_screen_shows_it(console):  # noqa: F811
    console = console(answers=[proposal()])
    finding = console.findings["loja/preco.py"]["finding_id"]
    record = _asked(console)
    assert record["desfechos"]["achados"] == [finding] and "import" not in str(record["desfechos"]["achados"])
    session, root = console.session, repository_root(console.session.repo)
    def patches(finding_id):
        return [block.value for block in terminal_history._state_blocks(session, status(session.data_dir, finding_id, repository=root)) if getattr(block, "label", "") == "Patches"]
    [shown] = patches(finding)
    assert shown.startswith(f"{record['id'][6:14]}  VALID") and patches(console.findings["loja/caixa.py"]["finding_id"]) == []


def test_a_patch_of_the_conversation_has_no_finding(console):  # noqa: F811
    console = console(answers=[proposal()])
    console.session.execute("/implementar --alvo=loja/preco.py Recuse uma lista vazia em total")
    assert "achados" not in ledger.patches(console.session.data_dir)[0]["desfechos"]


def test_asking_again_says_that_a_patch_is_ready(console, capsys):  # noqa: F811
    console = console(answers=[proposal(), proposal()])
    first = _asked(console)
    capsys.readouterr()
    _asked(console)
    out = capsys.readouterr().out
    assert f"Patch {first['id'][6:14]} for finding {console.short['loja/preco.py']} is waiting for your review" in " ".join(out.split())


def test_the_decision_after_the_patch(console):  # noqa: F811
    console = console(answers=[proposal()])
    session, finding = console.session, console.findings["loja/preco.py"]["finding_id"]
    patch, root = _asked(console)["id"], repository_root(session.repo)
    [line] = finding_patches.to_record(session.data_dir, patch, root)
    command = line.text.split(": ", 1)[1]
    assert command == f"/decide {console.short['loja/preco.py']} under-review fixed by patch {patch[6:14]}" or command.startswith("/decide") and "em-revisao" in command
    session.execute(command)
    assert status(session.data_dir, finding, repository=root)["state"] == "UNDER_REVIEW"
    assert finding_patches.to_record(session.data_dir, patch, root) == []  # only the person knows what comes next
    transition(session.data_dir, finding, "SUPPORTED", "confirmado", repository=root)
    transition(session.data_dir, finding, "HUMAN_VERIFIED", "visto", repository=root)
    assert "fixed by patch" in finding_patches.to_record(session.data_dir, patch, root)[0].text


def test_the_note_after_an_applied_patch_of_this_commit(console):  # noqa: F811
    console = console(answers=[proposal()])
    session, finding = console.session, console.findings["loja/preco.py"]["finding_id"]
    patch, head = _asked(console)["id"], _head(console.session.repo)
    ledger.transition_patch(session.data_dir, patch, "APLICADO", expected_state="VALIDADO")
    [note] = finding_patches.earlier(session.data_dir, (finding,), head)
    assert "already applied on this commit" in note.text and "git diff" in note.text
    assert finding_patches.earlier(session.data_dir, (finding,), "f" * 40) == []


def test_a_repair_belongs_to_the_findings_of_its_patch(tmp_path):
    def patch(**outcomes):
        pid = ledger.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64, files=["a.py"])
        ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"diff": "x\n", **outcomes})
        return pid
    first = patch(achados=["finding_" + "1" * 32])
    second = patch(corrige=first)
    third, other = patch(corrige=second), patch(corrige="patch_" + "0" * 32)
    records = finding_patches._records(tmp_path)
    assert finding_patches._findings(records[third], records) == ("finding_" + "1" * 32,)
    assert finding_patches._findings(records[other], records) == () and finding_patches._findings(None, records) == ()
    assert [record["id"] for record in finding_patches._of(tmp_path, "finding_" + "1" * 32)] == [third, second, first]


def test_a_damaged_record_hides_the_patches_and_not_the_finding(tmp_path):
    import sqlite3
    pid = ledger.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64, files=["a.py"])
    ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"achados": ["finding_1"]})
    [database] = [path for path in tmp_path.iterdir() if path.suffix in (".db", ".sqlite", ".sqlite3")]
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE anaconda_patches SET motivo='trocado'")
    assert finding_patches.fields(tmp_path, "finding_1", str) == []
