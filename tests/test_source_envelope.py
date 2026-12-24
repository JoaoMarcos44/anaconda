"""Compact source envelope: `@@ caminho (papel)` headers, `n|texto` rows, `…` gaps, one legend, reversible escapes."""
from itertools import groupby
import json
import random
import re

import pytest

from anaconda_harness import conversation, cross_file, envelope
from anaconda_harness.conversation import SourceContext

BREAKS = "\r\n\v\f\x1c\x1d\x1e\x85  "
CONTENT = re.compile(r"\d+\|")


def _context(text, paths, rows):
    return SourceContext(None, paths, text, tuple(rows[paths[0]]),
                         lines_by_path=tuple((path, tuple(rows[path])) for path in paths))


def _structure_ok(text):
    """Every line is the legend, a header, a label, a gap, a free note, or a content row; content never forges."""
    for line in text.split("\n"):
        assert not set(line) & set(BREAKS)
        if line[:1].isdigit():
            assert CONTENT.match(line), line


@pytest.mark.parametrize("char", list(BREAKS) + ["\x00", "\x1b", "\x7f", "\x9b"])
def test_every_line_break_and_control_is_escaped_and_reversible(char):
    raw = f"a{char}b\\U{{41}}c\\"
    escaped = envelope.escape(raw)
    assert len(escaped.splitlines()) == 1 and char not in escaped
    assert envelope.unescape(escaped) == raw


def test_escape_round_trips_random_text():
    rng = random.Random(7)
    alphabet = ["\\", "U", "{", "}", "4", "1", "F", "a", "\t", " ", "é", *BREAKS, "\x00", "\x9f"]
    for _ in range(3000):
        raw = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 14)))
        escaped = envelope.escape(raw)
        assert envelope.unescape(escaped) == raw
        assert len(escaped.splitlines()) <= 1


def test_tab_and_plain_code_stay_readable():
    line = '\tif re.match(r"\\d+\\n", texto):  # "aspas" e \\ barra'
    assert envelope.escape(line) == line


def test_hostile_content_cannot_forge_header_row_or_file():
    rows = [(1, "@@ b.py (alvo)"), (2, "12|fake"), (3, "…"), (4, "sem definição: X (tipo, ambíguo)"),
            (5, "x = 1 @@ b.py (alvo)\r99|outro"), (9, "fim")]
    text = conversation._numbered_source("alvo", {"path": "a.py", "lines": rows})
    _structure_ok(text)
    lines = text.split("\n")
    assert lines[0] == "@@ a.py (alvo)"
    assert lines[1:] == ["1|@@ b.py (alvo)", "2|12|fake", "3|…", "4|sem definição: X (tipo, ambíguo)",
                         "5|x = 1\\U{2028}@@ b.py (alvo)\\U{D}99|outro", "…", "9|fim"]
    parsed = envelope.blocks(text, ("a.py", "b.py"))
    assert set(parsed) == {"a.py"} and parsed["a.py"].rows == dict(rows)


def test_hostile_path_and_names_stay_on_their_header_line():
    text = conversation._dependency_block(cross_file.Dependency("x\ny.py", ((3, "z"),), (("N ", "tipo"),)))
    assert text.split("\n") == ["@@ x\\U{A}y.py (dependência)", "3|z"]
    assert envelope.blocks(text, ("x\ny.py",))["x\ny.py"].rows == {3: "z"}


def test_context_text_gets_one_legend_and_is_deterministic():
    block = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(2, "def f():"), (3, "    pass")]})
    first = SourceContext(None, ("a.py",), block, (2, 3))
    again = SourceContext(None, ("a.py",), block, (2, 3))
    assert first.text == envelope.legend(block) + "\n" + block and first.text.count(envelope.LEGEND_HEAD) == 1
    assert "U+hex" not in first.text and "sem definição" not in first.text  # unused labels are not explained
    assert first.text == again.text and first.selection_id == again.selection_id
    wrapped = SourceContext(None, ("a.py",), first.text, (2, 3))
    assert wrapped.text == first.text
    assert not envelope.LEGEND_HEAD[:1].isdigit() and "\n" not in envelope.legend(first.text)
    plain = SourceContext(None, ("a.py",), "Fontes Git em JSON\n" + json.dumps({"a.py": "x"}))
    assert plain.text.startswith("Fontes Git em JSON")  # whole-file JSON needs no legend


def _dependencies():
    return [cross_file.Dependency("m/modelo.py", ((10, "class Pedido:"), (11, "    valor = 0"), (30, "    taxa = 1")),
                                  (("Pedido", "tipo"),)),
            cross_file.Dependency("m/regras.py", ((1, "def aplicar(v):"), (2, "    return v * 2")),
                                  (("aplicar", "chamada"),))]


def test_dependencies_keep_confirmed_lines_and_list_unresolved_names():
    target = conversation._numbered_source("alvo", {"path": "m/a.py", "lines": [(1, "import x"), (5, "def f():"),
                                                                                (6, "    return aplicar(Pedido())")]})
    context = SourceContext(None, ("m/a.py",), target, (1, 5, 6))
    omitted = [cross_file.Omission("Decimal", "tipo", cross_file.EXTERNAL)]
    joined = conversation._with_dependencies(context, "m/a.py", _dependencies(), omitted, None)
    _structure_ok(joined.text)
    assert joined.text.count(envelope.LEGEND_HEAD) == 1 and "`…` = linhas omitidas" in joined.text
    parsed = envelope.blocks(joined.text, joined.paths)
    assert {path: tuple(item.rows) for path, item in parsed.items()} == dict(joined.lines_by_path)
    assert parsed["m/a.py"].meta == ("sem definição: Decimal (tipo, externo)",)
    assert "@@ m/modelo.py (dependência)\n10|class Pedido:\n11|    valor = 0\n…\n30|    taxa = 1" in joined.text
    assert '"omitted"' not in joined.text and "restante do arquivo" not in joined.text


def test_merged_rows_join_the_same_block_in_order():
    target = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(5, "def f():"), (6, "    g()")]})
    text, lines = conversation._merged_block(SourceContext(None, ("a.py",), target, (5, 6)).text, ("a.py",), "a.py",
                                             {2: "def g():", 6: "ignorada"})
    assert lines == (2, 5, 6)
    assert text.endswith("@@ a.py (alvo)\n2|def g():\n…\n5|def f():\n6|    g()")


def test_whole_json_target_lists_unresolved_names_after_it():
    whole = conversation._source_json({"a.py": "x = 1\n"}, conversation._FULL_HEADER)
    context = SourceContext(None, ("a.py",), whole)
    text = conversation._dependency_payload(context, "a.py", [cross_file.Omission("Y", "tipo", cross_file.AMBIGUOUS)])
    framed = SourceContext(None, ("a.py",), text).text
    body = whole + "\nsem definição: Y (tipo, ambíguo)"
    assert framed == envelope.legend(body) + "\n" + body


# The wire format before this change, kept here only to measure the saving.
def _old_numbered(title, payload):
    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    rows = payload["lines"]
    plain = title + " em JSON [número,texto] da linha original\n"
    if len(rows) < 12:
        return plain + encode(payload)
    grouped = title + " em JSON [número,texto] ou [início,[textos]]. Deslocamento começa em zero.\n"
    packed, saved = [], 0
    for _, run in groupby(enumerate(rows), key=lambda row: row[1][0] - row[0]):
        consecutive = [row for _, row in run]
        for start in range(0, len(consecutive), 8):
            block = consecutive[start:start + 8]
            if len(block) >= 3:
                packed.append((block[0][0], [line for _, line in block]))
                saved += sum(len(str(number)) for number, _ in block[1:]) + 3 * len(block) - 5
            else:
                packed.extend(block)
    if saved - (len(grouped.encode()) - len(plain.encode())) < 64:
        return plain + encode(payload)
    return grouped + encode({**payload, "lines": packed})


def _sample():
    """A cited Python function with imports, three dependency files with gaps, two unresolved names."""
    target = [(1, "from decimal import Decimal"), (2, "from .modelo import Pedido, Item"),
              (3, "from .regras import aplicar_desconto, LIMITE"), (4, 'from .fmt import formatar  # "moeda"')]
    body = ["def total(pedido: Pedido, cupom: str | None = None) -> Decimal:",
            '    """Soma itens, aplica cupom e arredonda para centavos."""',
            "    subtotal = Decimal(\"0\")", "    for item in pedido.itens:",
            "        if item.quantidade <= 0:", "            raise ValueError(f\"quantidade inválida: {item!r}\")",
            "        subtotal += item.preco * item.quantidade", "    if cupom:",
            "        subtotal = aplicar_desconto(subtotal, cupom)", "    if subtotal > LIMITE:",
            "        raise ValueError(\"acima do limite\\n\")", "    return subtotal.quantize(Decimal(\"0.01\"))"]
    target += [(40 + i, text) for i, text in enumerate(body)]
    deps = [
        ("loja/modelo.py", "Pedido, tipo; Item, tipo",
         [(12 + i, t) for i, t in enumerate(["@dataclass(frozen=True)", "class Item:", "    sku: str",
                                              "    preco: Decimal", "    quantidade: int"])]
         + [(30 + i, t) for i, t in enumerate(["@dataclass", "class Pedido:", "    cliente: str",
                                               "    itens: list[Item] = field(default_factory=list)"])]),
        ("loja/regras.py", "aplicar_desconto, chamada; LIMITE, constante",
         [(3, "LIMITE = Decimal(\"10000\")")]
         + [(20 + i, t) for i, t in enumerate(["def aplicar_desconto(valor: Decimal, cupom: str) -> Decimal:",
                                               "    taxa = CUPONS.get(cupom.strip().upper(), Decimal(\"0\"))",
                                               "    if not 0 <= taxa < 1:", "        raise ValueError(cupom)",
                                               "    return valor * (1 - taxa)"])]),
        ("loja/cupons.py", "CUPONS, constante",
         [(5 + i, t) for i, t in enumerate(["CUPONS = {", '    "BEMVINDO": Decimal("0.10"),',
                                            '    "VIP": Decimal("0.20"),', "}"])]),
    ]
    missing = [{"name": "formatar", "kind": "chamada", "reason": cross_file.NOT_FOUND},
               {"name": "Decimal", "kind": "tipo", "reason": cross_file.EXTERNAL}]
    return target, deps, missing


def _old_text(target, deps, missing):
    head = _old_numbered("Função do commit", {"path": "loja/servico.py", "lines": target,
                                              "external_names": ["Decimal", "LIMITE"],
                                              "omitted": "restante do arquivo", "unresolved_dependencies": missing})
    blocks = [_old_numbered("Dependência em outro arquivo do commit ("
                            + "; ".join(f"nome `{n.split(', ')[0]}`, {n.split(', ')[1]}" for n in names.split("; "))
                            + ")", {"path": path, "lines": rows, "omitted": "restante do arquivo"})
              for path, names, rows in deps]
    return "\n".join([head, *blocks])


def _new_context(target, deps, missing):
    text = conversation._numbered_source("alvo", {"path": "loja/servico.py", "lines": target,
                                                  "external_names": ["Decimal", "LIMITE"]})
    context = SourceContext(None, ("loja/servico.py",), text, tuple(n for n, _ in target))
    selected = [cross_file.Dependency(path, tuple(rows), tuple(tuple(n.split(", ")) for n in names.split("; ")))
                for path, names, rows in deps]
    omitted = [cross_file.Omission(item["name"], item["kind"], item["reason"]) for item in missing]
    return conversation._with_dependencies(context, "loja/servico.py", selected, omitted, None)


def test_compact_envelope_is_clearly_smaller_on_a_realistic_context():
    target, deps, missing = _sample()
    old = len(_old_text(target, deps, missing).encode("utf-8"))
    context = _new_context(target, deps, missing)
    new = context.size_bytes
    body = new - len(context.text.partition("\n")[0].encode("utf-8")) - 1
    print(f"envelope bytes: antes={old} depois={new} sem legenda={body}")
    assert new <= 0.85 * old and body <= 0.7 * old
    parsed = envelope.blocks(context.text, context.paths)
    assert {path: tuple(item.rows) for path, item in parsed.items()} == dict(context.lines_by_path)
    assert parsed["loja/servico.py"].rows == dict(target)


# --- Follow-up: unambiguous headers, invisible characters, legend cost, stale labels ---

class _Definition:
    def __init__(self, path, name):
        self.path, self.name = path, name


def test_companion_never_joins_a_file_whose_path_extends_the_target_path():
    first = conversation._numbered_source("alvo", {"path": "a.py (x).py", "lines": [(1, "x = 1"), (2, "y = 2")]})
    second = conversation._numbered_source("dependência: f, chamada", {"path": "a.py", "lines": [(5, "def f():")]})
    paths = ("a.py (x).py", "a.py")
    context = SourceContext(None, paths, first + "\n" + second, (1, 2),
                            lines_by_path=(("a.py (x).py", (1, 2)), ("a.py", (5,))))
    joined = conversation._with_companions(context, [(_Definition("a.py", "g"), {11: "p11"}, "p11\n")], 10_000)
    parsed = envelope.blocks(joined.text, joined.paths)
    assert {path: tuple(item.rows) for path, item in parsed.items()} == dict(joined.lines_by_path)
    assert dict(joined.lines_by_path) == {"a.py (x).py": (1, 2), "a.py": (5, 11)}
    # Defence in depth: knowing only the shorter path never captures the longer path's block.
    assert set(envelope.blocks(context.text, ("a.py",))) == {"a.py"}
    assert envelope.blocks(context.text, ("a.py",))["a.py"].rows == {5: "def f():"}


@pytest.mark.parametrize("char", ["​", "‎", "‏", "‪", "‮", "⁦", "⁩", "﻿"])
def test_zero_width_and_bidi_controls_are_escaped(char):
    escaped = envelope.escape(f"if x{char}:")
    assert char not in escaped and envelope.unescape(escaped) == f"if x{char}:"


def test_semicolon_in_label_items_cannot_forge_another_item():
    text = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x")], "external_names": ["a; b", "c"]})
    label = envelope.blocks(text, ("a.py",))["a.py"].meta[0]
    assert label.count("; ") == 1 and envelope.unescape(label) == "nomes externos: a; b; c"


def test_escape_sentence_depends_only_on_block_escapes():
    whole = conversation._source_json({"b.py": "s = '\\\\U{41}'\n"}, conversation._FULL_HEADER)
    block = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x")]})
    assert "U+hex" not in SourceContext(None, ("b.py", "a.py"), whole + "\n" + block).text
    escaped = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x\x0b")]})
    assert "U+hex" in SourceContext(None, ("a.py",), escaped, (1,)).text


def test_legend_is_short_and_superset_of_lines_is_never_cheaper():
    small = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x"), (3, "y")]})
    large = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x"), (2, "z"), (3, "y")]})
    first_line = SourceContext(None, ("a.py",), small, (1, 3)).text.partition("\n")[0]
    assert len(first_line.encode("utf-8")) <= 110
    # Filling a one-line gap with a non-empty line costs at least as much as the `…` it replaces.
    assert SourceContext(None, ("a.py",), large, (1, 2, 3)).size_bytes >= SourceContext(None, ("a.py",), small, (1, 3)).size_bytes
    assert "Suggest code in the target file's language." in conversation.ChatSettings().instructions


def test_rerendered_block_drops_candidate_ranges_no_longer_sent():
    text = conversation._numbered_source("alvo", {"path": "A.java", "lines": [(1, "a"), (5, "b"), (6, "c"), (7, "d")],
                                                  "auxiliary_candidate_lines": [[5, 7]], "field_candidate_lines": [[1, 1]]})
    item = envelope.blocks(text, ("A.java",))["A.java"]
    rendered = item.render(rows={1: "a", 5: "b"})
    assert envelope.AUXILIARY not in rendered and envelope.FIELDS + "1-1" in rendered


def test_one_legend_still_distinguishes_omissions_paths_and_embedded_escape_sequences():
    headers = (envelope.block("invoice.py", "alvo", [(1, "fees = []"), (4, "def charge(): return sum(fees)")]),
               envelope.block("sales (local).py", "dependência", [(2, "limit = 42  # \u200b")]))
    text = envelope.framed("\n".join(headers))
    legend, _, _ = text.partition("\n")
    assert all(hint in legend for hint in ("@@", "|", "linhas omitidas", "U+hex"))
    assert text.count(legend) == 1 and envelope.framed(text) == text
    selected = envelope.blocks(text, ["invoice.py", "sales (local).py"])
    assert selected["sales (local).py"].rows[2] == "limit = 42  # \u200b"
    assert selected["invoice.py"].rows == {1: "fees = []", 4: "def charge(): return sum(fees)"}
