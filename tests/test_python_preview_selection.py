"""Compare the numbered sources and the UTF-8 history of a preview to a simulated provider request."""
import json
from unicodedata import normalize

import pytest

from anaconda_harness import providers
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply

ANSWER = 'O preço inclui "café".\n🍞'
REPORT = "from ..preços import preço\n\ndef resumo(n):\n    return preço(n)\n\ndef ano(n): return n * 81\n" + "# lista\n" * 80
PRICE = "def preço(n):\n    return n * 17\n"


@pytest.fixture
def sent(monkeypatch):
    prompts = []

    def capture(prompt, model, *, authorized, **options):
        assert authorized
        prompts.append(str(prompt))
        return Reply(ANSWER)

    for provider in providers.PROVIDERS.values():
        monkeypatch.setattr(provider, "_complete", capture)
    return prompts


def shop(tmp_path, root="loja", name="painel", extra=None, *, report_text=REPORT, price_text=PRICE):
    report, price = f"{root}/dados/{name}.py", f"{root}/preços.py"
    files = {report: report_text, price: price_text, "src/" + report: REPORT, "src/" + price: PRICE.replace("17", "23"),
             **(extra or {})}
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Daily sales")
    return GitScope(repo, ".", tmp_path / "profile"), files, report, price


def message(role, text):
    return json.dumps({"role": role, "content": text}, ensure_ascii=False, separators=(",", ":"))


def turn(chat, settings, shop, question, expected, sent, approvals, history=()):
    scope, files, *_ = shop
    before = chat.history.copy()
    previewed = []
    sent.clear()
    preview = chat.preview(question, settings, scope, count_tokens=lambda text: previewed.append(text) or 1)
    assert chat.history == before and not sent
    assert preview.lines_by_path == expected
    answer = chat.ask(question, settings, scope, confirm=lambda sources: approvals.append(sources) or True)
    assert answer["commit"] == preview.commit and answer["selected"] == [path for path, _ in expected]
    assert previewed == sent
    wire, = sent
    assert len(wire.encode()) == preview.prompt_bytes == answer["prompt_bytes"] <= settings.budget
    prior = "".join(message("user", user) + "\n" + message("assistant", reply) + "\n" for user, reply in history)
    assert (preview.turns, preview.history_bytes) == (len(history), len(prior.encode()))
    prefix, suffix = settings.instructions + "\n", "\n" + prior + message("user", question)
    assert wire.startswith(prefix) and wire.endswith(suffix)
    source = wire[len(prefix):-len(suffix)]
    assert len(source.encode()) == preview.source_bytes
    blocks = {}
    for line in source.split("\n"):
        if line.startswith("@@ "):
            path = line[3:].rsplit(" (", 1)[0]
            assert path not in blocks
            blocks[path] = []
        elif line.partition("|")[0].isdigit():
            number, text = line.split("|", 1)
            assert text == files[path].splitlines()[int(number) - 1]
            blocks[path].append(int(number))
    assert tuple((path, tuple(rows)) for path, rows in blocks.items()) == expected
    approved = approvals[-1]
    allowed, imports = dict(approved.lines_by_path), dict(approved.restorable)
    for path, rows in expected:
        assert set(rows) <= set(allowed[path]) | set(imports.get(path, ()))
    return preview


@pytest.mark.parametrize("root,name,extra", [
    ("loja", "balanço", "o.py"),
    ("loja", normalize("NFD", "balanço"), "o.py"),
    (normalize("NFD", "cafédodia"), "painel", "dodia/dados/painel.py"),
    (normalize("NFD", "café"), "painel", "dados/painel.py"),
    ("loja", "किताब", "ब.py"),
    (normalize("NFD", "café"), "売上2", "dados/売上2.py"),
])
@pytest.mark.parametrize("style", ["posix", "windows", "quoted"])
def test_literal_path_beats_a_suffix_in_another_package(tmp_path, sent, root, name, extra, style):
    project = shop(tmp_path, root, name, {extra: "def resumo(n): return n * 38\n"})
    _, _, report, price = project
    typed = {"posix": report, "windows": report.replace("/", "\\"), "quoted": f"`{report}`"}[style]
    accepted = []
    expected = ((report, (3, 4)), (price, (1, 2)))
    turn(Conversation(), ChatSettings(budget=2200), project, f"Explique resumo() em {typed}.", expected, sent, accepted)
    approval, = accepted
    assert approval.lines_by_path == expected and approval.restorable == ((report, (1,)),)


def test_missing_literal_does_not_select_a_shorter_name(tmp_path, sent):
    project = shop(tmp_path, extra={"o.py": "def resumo(n): return n * 38\n"})
    scope = project[0]
    question = "Explain resumo() in " + normalize("NFD", "loja/dados/balanço.py")
    chat, settings, approvals = Conversation(), ChatSettings(budget=2200), []
    with pytest.raises(ValueError, match="ausente"):
        chat.preview(question, settings, scope)
    with pytest.raises(ValueError, match="ausente"):
        chat.ask(question, settings, scope, confirm=lambda sources: approvals.append(sources) or True)
    assert not sent and not approvals and not chat.history


@pytest.mark.parametrize("delta,keep_pair,restore_import", [(0, True, False), (1, False, False), (1, False, True)])
def test_one_byte_changes_the_history_or_the_dependency(tmp_path, sent, delta, keep_pair, restore_import):
    project = shop(tmp_path, "cafédodia", "balanço")
    _, _, report, price = project
    first = f"Explique resumo() em {report}"
    chat, settings, approvals = Conversation(), ChatSettings(budget=2280), []
    both = ((report, (3, 4)), (price, (1, 2)))
    initial = turn(chat, settings, project, first, both, sent, approvals)
    pair = len((message("user", first) + "\n" + message("assistant", ANSWER) + "\n").encode())
    lead = "E esta lista? "
    fixed = len((settings.instructions + "\n\n" + message("user", lead)).encode()) + initial.source_bytes
    space = settings.budget - fixed - (0 if restore_import else pair) + delta
    assert space > 0
    question = lead + "🍞" * (space // 4) + "." * (space % 4)
    selected = ((report, (1, 3, 4)),) if restore_import else both
    final = turn(chat, settings, project, question, selected, sent, approvals, [(first, ANSWER)] if keep_pair else [])
    assert final.prompt_bytes == settings.budget + delta + final.source_bytes - initial.source_bytes - (
        0 if keep_pair or restore_import else pair)
    assert approvals == [chat.context] and chat.approved


@pytest.mark.parametrize("style", ["posix", "windows"])
def test_switching_to_the_full_literal_path_requires_its_own_approval_and_history(tmp_path, sent, style):
    root = normalize("NFD", "cafédodia")
    shorter, old_price = "dodia/dados/painel.py", "dodia/preços.py"
    project = shop(tmp_path, root, extra={shorter: REPORT, old_price: PRICE.replace("17", "31")})
    _, _, report, price = project
    chat, settings, approvals = Conversation(), ChatSettings(budget=2400), []
    turn(chat, settings, project, f"Explain resumo() in {shorter}", ((shorter, (3, 4)), (old_price, (1, 2))), sent, approvals)
    path = report if style == "posix" else report.replace("/", "\\")
    question = f"Explique resumo() em {path}."
    turn(chat, settings, project, question, ((report, (3, 4)), (price, (1, 2))), sent, approvals)
    assert [entry.paths for entry in approvals] == [(shorter, old_price), (report, price)]
    assert chat.history == [(question, ANSWER)]


@pytest.mark.parametrize("size", [0, 145])
@pytest.mark.parametrize("declared,typed", [
    ("orçamento", normalize("NFD", "orçamento")),
    (normalize("NFD", "orçamento"), "orçamento"),
    ("ﬂuxo", "fluxo"),
    ("valor", "ｖａｌｏｒ"),
    ("receita", "receita"),
])
def test_python_function_uses_the_same_identity_before_and_after_filtering(tmp_path, sent, declared, typed, size):
    notes = {f"notas/dia{i}.py": f"DIA = {i}\n" for i in range(size)}
    project = shop(tmp_path, extra=notes, report_text=REPORT.replace("resumo", declared))
    _, _, report, price = project
    question = f"Explain {typed}()" if size else f"Explique a função `{typed}`"
    expected = ((report, (3, 4)), (price, (1, 2)))
    turn(Conversation(), ChatSettings(budget=2200), project, question, expected, sent, [])


@pytest.mark.parametrize("declared,imported,matched", [
    (normalize("NFD", "preço"), "preço", True),
    ("preço", normalize("NFD", "preço"), True),
    ("ﬂuxo", "fluxo", True),
    ("fluxo", "ﬂuxo", True),
    ("preço", "Preço", False),
    ("preço", "preco", False),
])
def test_a_relative_import_preserves_the_original_definition_and_question(tmp_path, sent, declared, imported, matched):
    summary = REPORT.replace("import preço", f"import {imported}").replace("return preço(", f"return {imported}(")
    project = shop(tmp_path, report_text=summary, price_text=PRICE.replace("preço", declared))
    _, _, report, price = project
    expected = ((report, (3, 4)), (price, (1, 2))) if matched else ((report, (1, 3, 4)),)
    turn(Conversation(), ChatSettings(budget=2200), project, f"Explain resumo() in {report}", expected, sent, [])
