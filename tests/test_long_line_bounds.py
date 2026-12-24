"""One very long line must not stall the lens scan or the statement focus, nor hide code from them.

Several patterns have optional parts separated by ``\\s*``. A run of thousands of spaces, typed or left by a masked
comment, used to take minutes to reject."""
import time

import pytest

from anaconda_harness import lens_verifier, lenses, question_focus
from anaconda_harness._lenses import syntax

PYTHON = ("import os, subprocess\ndef ler(request, nome):\n    caminho = os.path.join(BASE, nome)\n    if not nome:\n"
          "        return None\n    subprocess.run(\"ls \" + nome, shell=True)\n    return open(caminho).read()\n")
SCRIPT = ("const app = express();\napp.get(\"/u\", async (req, res) => {\n  const id = req.query.id;\n"
          "  const r = await db.query(\"SELECT * FROM u WHERE id = \" + id);\n  if (!r) { return res.end(); }\n"
          "  res.redirect(req.query.next);\n});\n")
LONG = "x" * 5000
SECONDS = 10  # each case takes under 0.2 s; before the fix it took more than a minute


def _selected(path, text):
    start = time.process_time()
    selection = lenses.select({path: text})
    lens_verifier_signals = [s for signals in selection.signals_by_lens.values() for s in signals]
    if lens_verifier_signals:
        lens_verifier.build_snippet({path: text}, lens_verifier_signals)
    assert time.process_time() - start < SECONDS
    assert not selection.exhausted
    return {lens.id for lens in selection.lenses}


def _each_line(source, suffix):
    return "\n".join(line + suffix for line in source.splitlines()) + "\n"


@pytest.mark.parametrize("path, source, long", [
    ("a.py", PYTHON, _each_line(PYTHON, "  # " + LONG)),
    ("a.py", PYTHON, _each_line(PYTHON, " " * 5000)),
    ("a.py", PYTHON, PYTHON.replace("(BASE, nome)", "(BASE," + " " * 5000 + "nome)")),
    ("a.py", PYTHON, PYTHON.replace("(BASE, nome)", "(BASE," + "\t" * 5000 + "nome)")),
    ("a.py", PYTHON, PYTHON.replace("(BASE, nome)", "(BASE," + "\u00a0" * 5000 + "nome)")),
    ("a.js", SCRIPT, _each_line(SCRIPT, " // " + LONG)),
    ("a.js", SCRIPT, SCRIPT.replace("= req.query.id", "= /* " + LONG[:3000] + " */ req.query.id")),
    ("a.js", SCRIPT, SCRIPT + "//# sourceMappingURL=data:application/json;base64," + LONG + "\n"),
], ids=["py-comment", "py-trailing", "py-spaces", "py-tabs", "py-nbsp", "js-comment", "js-block", "js-source-map"])
def test_long_gaps_and_comments_keep_the_same_lenses(path, source, long):
    assert _selected(path, long) == _selected(path, source) != set()


def test_code_after_a_wide_gap_is_still_read():
    """The scan reads 4096 columns, so spaces before a call used to push it out of sight."""
    call = "os.system(request.args['c'])\n"
    plain = _selected("a.py", "import os\ndef f(request):\n    x = 1; " + call)
    assert "injecao" in plain
    assert _selected("a.py", "import os\ndef f(request):\n    x = 1;" + " " * 6000 + call) == plain


def test_lines_within_the_limit_are_read_as_written():
    aligned = "valor" + " " * 200 + "= 1  # " + "c" * 40
    assert syntax._scan_lines("python", aligned) == [aligned]
    text = "x = \"" + " " * 30 + "a" * 400 + "\"  # curto"
    assert syntax._scan_lines("python", text) == [text]


def test_many_adjacent_literals_do_not_stall_the_operand_scan():
    _selected("a.go", "package x\nfunc f(db *sql.DB, c string) {\n\tdb.Query(\"select \" + c" + "+\"\"" * 1200 + ")\n}\n")


@pytest.mark.parametrize("gap", [" " * 1500, "/* " + "x" * 1500 + " */"], ids=["spaces", "comment"])
@pytest.mark.parametrize("statement", ["for@(let i = 0; i < 3; i++) { total += i; }", "let q@;", "Foo@bar baz;"])
def test_statement_focus_is_bounded_on_wide_gaps(statement, gap):
    source = ("class Conta {\n  somar(ids: number[]): number {\n    let total = 0;\n    " + statement
              + "\n    const extra = 5;\n    registrar(extra);\n    total = total + 1;\n    return total;\n  }\n}\n")

    def kept(text):
        rows = {n: line for n, line in enumerate(text.split("\n"), 1) if line.strip()}
        terms = question_focus.focus_terms("Por que o total em somar() sai errado?", ("somar", "a.ts"))
        return question_focus.question_focus("a.ts", "somar", terms, {"a.ts": (text, rows)})

    start = time.process_time()
    wide = kept(source.replace("@", gap))
    assert time.process_time() - start < SECONDS
    assert wide is not None and list(wide.rows["a.ts"]) == list(kept(source.replace("@", " ")).rows["a.ts"])
