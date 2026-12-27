"""Match script import evidence to the resolved file, even when several modules share a name."""
import pytest

from anaconda_harness import dependency_context, import_links, project_graph
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


def ask(tmp_path, files, question):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Compras")
    scope = GitScope(repo, ".", tmp_path / "profile")
    prompts = []

    def count(text):
        prompts.append(text)
        return len(text.split())

    preview = Conversation().preview(question, ChatSettings(), scope, count_tokens=count)
    text, = prompts
    assert preview.commit == commit and preview.prompt_bytes == len(text.encode("utf-8"))
    return preview, text


def both(tmp_path, path):
    return dependency_context.both(tmp_path / "repo", ".", tmp_path / "profile", path)


@pytest.mark.parametrize("question,language,command", [
    ("quem importa site/src/sales/total.ts?", "pt", "/arquitetura"),
    ("what imports site/src/sales/total.ts?", "en", "/architecture"),
])
def test_the_line_is_chosen_by_module_before_the_limit(tmp_path, question, language, command, monkeypatch, capsys):
    source, target = "site/src/app.ts", "site/src/sales/total.ts"
    files = {
        source: """import { total as tax } from "@/tax/total";
import { total as fee } from "elsewhere";
export { total } from "./freight/total";
import { total as cost } from "@/cost";
import { total as price } from "@/sales/total.js";
export const load = () => import("./sales/total");
""",
        target: "export const total = 5;\n",
        "site/src/freight/total.ts": "export const total = 2;\n",
        "site/src/tax/total.ts": "export const total = 1;\n",
        "site/src/cost.ts": "export const total = 3;\n",
    }
    result, text = ask(tmp_path, files, question)
    assert result.lines_by_path == ((source, (5, 6)),)
    assert '5|import { total as price } from "@/sales/total.js";' in text
    assert '6|export const load = () => import("./sales/total");' in text
    assert all(name not in text for name in ("@/tax", "elsewhere", "./freight", "@/cost"))
    assert both(tmp_path, target.replace("/", "\\")) == {"path": target, "imports": [], "importers": [(source, [5, 6])]}
    monkeypatch.setenv("ANACONDA_LANG", language)
    Session(repo=tmp_path / "repo", data_dir=tmp_path / "profile").execute(f"{command} {target}")
    assert f"{source}:5" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["cash", "@shop/cash"])
def test_package_entrypoint_can_have_an_unrelated_folder_name(tmp_path, name):
    source, target = "client/cart.cjs", "libraries/accounting/src/index.js"
    files = {
        source: f'const x = require("unrelated");\nconst {{ sum: subtotal }} = require("{name}");\n',
        target: "exports.sum = () => 42;\n",
        "libraries/accounting/package.json": f'{{"name":"{name}"}}',
    }
    result, text = ask(tmp_path, files, f"who imports {target}?")
    assert result.lines_by_path == ((source, (2,)),)
    assert f'2|const {{ sum: subtotal }} = require("{name}");' in text and "unrelated" not in text
    assert both(tmp_path, target)["importers"] == [(source, [2])]
    assert both(tmp_path, source)["imports"] == [target]


@pytest.mark.parametrize("name", ["cart", "@shop/cart"])
def test_duplicate_package_names_never_pick_the_first_manifest(tmp_path, name):
    source = "client/use.js"
    files = {
        source: f'const cart = require("{name}");\nconst tax = require("{name}/tax");\nconst old = require("../legacy/src/tax");\n',
        **{f"{folder}/package.json": f'{{"name":"{name}"}}' for folder in ("legacy", "current")},
        **{f"{folder}/src/{stem}.js": "exports.amount = 2;\n" for folder in ("legacy", "current") for stem in ("index", "tax")},
    }
    result, _ = ask(tmp_path, files, f"what does {source} import?")
    assert result.notes == (f"arquivos do escopo que {source} importa ou usa: legacy/src/tax.js",)
    assert result.lines_by_path == ((source, (1, 2, 3)),)
    assert both(tmp_path, "legacy/src/tax.js")["importers"] == [(source, [3])]
    graph = project_graph.module_graph(tmp_path / "repo", ".", tmp_path / "profile")["other_languages"]
    assert graph["edges"] == [{"source": source, "target": "legacy/src/tax.js"}] and graph["missing"] == []


@pytest.mark.parametrize("alias", ["@", "~"])
@pytest.mark.parametrize("suffix,other", [("ts", "js"), ("js", "ts")])
def test_a_nearby_alias_wins_but_a_tie_has_no_fallback(tmp_path, alias, suffix, other):
    source, target = f"store/view.{suffix}", f"store/lib/amount.{other}"
    files = {
        source: f'import {{ amount as sum }} from "{alias}/lib/amount";\nimport {{ rate }} from "{alias}/tax/rate";\n',
        target: "export const amount = 1;\n",
        f"other/lib/amount.{suffix}": "export const amount = 2;\n",
        f"first/tax/rate.{suffix}": "export const rate = 3;\n",
        f"second/tax/rate.{suffix}": "export const rate = 4;\n",
        f"archive/tax/rate.{other}": "export const rate = 5;\n",
    }
    result, _ = ask(tmp_path, files, f"quem importa {target}?")
    assert result.lines_by_path == ((source, (1,)),)
    assert both(tmp_path, source)["imports"] == [target]
    assert import_links.link(files).edges == {(source, target): False}


def test_a_loading_cycle_uses_its_own_lines(tmp_path):
    one, two = "app/entry.ts", "app/billing/total.ts"
    files = {
        one: 'import { total as tax } from "./tax/total";\nimport type { Tax } from "./billing/total";\nimport { total } from "./billing/total";\n',
        two: 'import "../entry";\nexport type Tax = number;\nexport const total = 1;\n',
        "app/tax/total.ts": "export const total = 2;\n",
    }
    result, text = ask(tmp_path, files, "existe alguma dependência circular?")
    assert dict(result.lines_by_path) == {one: (3,), two: (1,)}
    assert "import type" not in text and "./tax/total" not in text
    assert both(tmp_path, two)["importers"] == [(one, [2, 3])]


@pytest.mark.parametrize("target,operand", [
    ("site/src/price.d.ts", "@/price.js"),
    ("site/src/price.d.mts", "./price.mjs"),
    ("site/src/price.d.cts", "./price.cjs"),
    ("site/src/index.d.ts", "@shop/money"),
])
def test_a_type_import_can_name_the_compiled_path_or_package(tmp_path, target, operand):
    source = "site/src/app.ts"
    files = {
        source: f'import type {{ Price as Amount }} from "{operand}";\nexport const cost: Amount = 2;\n',
        target: "export type Price = number;\n",
        "site/package.json": '{"name":"@shop/money"}',
    }
    result, _ = ask(tmp_path, files, f"quem importa {target}?")
    assert result.lines_by_path == ((source, (1,)),)
    assert both(tmp_path, source)["imports"] == [target]
    assert both(tmp_path, target)["importers"] == [(source, [1])]


@pytest.mark.parametrize("suffix,chosen", [("ts", "ts"), ("js", "js"), ("cts", "ts"), ("mjs", "js")])
def test_a_single_alias_root_keeps_the_language_preference(suffix, chosen):
    source, target = f"web/app.{suffix}", f"web/utils/calc.{chosen}"
    files = {source: 'import { sum as total } from "@/utils/calc.js";\n',
             "web/utils/calc.ts": "", "web/utils/calc.js": ""}
    assert import_links.link(files).edges == {(source, target): False}


def test_distinct_lines_of_one_module_still_have_the_original_limit(tmp_path):
    source, target = "store/main.js", "store/price.js"
    files = {
        source: 'import "./price"; import "./price.js";\n' + 'require("./price");\n' * 5,
        target: "exports.price = 2;\n",
    }
    result, _ = ask(tmp_path, files, f"who imports {target}?")
    assert result.lines_by_path == ((source, (1, 2, 3, 4)),)
    assert both(tmp_path, target)["importers"] == [(source, [1, 2, 3, 4])]
