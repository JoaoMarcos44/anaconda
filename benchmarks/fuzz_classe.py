"""Fuzzer com oráculo dinâmico para contract_source (revisão somente leitura do trabalho do Codex).

Gera funções `calcular` com um corpo de classe aninhado. Sem --ext, só usa a gramática que
_unbound_class_reads declara tratar (atribuição de nome/constante, del, if com nome, try/except/else,
raise, expressão solta, def com default). Com --ext, mistura construções fora dela (aumentada, soma,
anotação, for, with, try/finally), que caem no caminho de contingência.

Verdade dinâmica (independente do seletor): depois de executar o módulo, os nomes de módulo saem de
globals e vão para um mapeamento de builtins que registra cada consulta. LOAD_NAME e LOAD_GLOBAL só
chegam aos builtins quando nem a classe, nem a função, nem globals satisfazem a leitura; logo todo
nome registrado é uma leitura real do módulo em algum caminho. O oráculo só subestima.

FN = nome lido do módulo em alguma execução e ausente dos nomes externos de contract_source.
Uso: python -P fuzz_classe.py SAIDA.json [--n 4000] [--seed 1] [--ext 0.3]
"""
from __future__ import annotations

import argparse
import builtins
import itertools
import json
import random
import warnings

import anaconda_harness
from anaconda_harness.slicing import contract_source

NAMES = ["taxa", "valor", "limite"]
CONDS = ["cond_a", "cond_b"]
EXCS = ["Erro", "Falha"]
POOL = NAMES + CONDS + EXCS
HEADER = ("taxa = 5\nvalor = 7\nlimite = 9\ncond_a = {a}\ncond_b = {b}\n"
          "class Erro(Exception):\n    pass\nclass Falha(Exception):\n    pass\n\n")
SIMPLE = ["assign", "assign", "assign", "del", "expr", "def", "raise", "pass"]
COMPOUND = ["if", "if", "try", "try", "try"]
EXTENDED = ["aug", "binop", "ann", "for", "with", "finally"]


class Registro(dict):
    """Builtins que anotam cada nome consultado."""

    def __init__(self, base):
        super().__init__(base)
        self.lidos = []

    def __getitem__(self, key):
        self.lidos.append(key)
        return super().__getitem__(key)


def operand(r: random.Random) -> str:
    return r.choice(POOL) if r.random() < 0.85 else str(r.randint(0, 3))


def indent(lines: list[str]) -> list[str]:
    return ["    " + line for line in lines]


def block(r: random.Random, depth: int, ext: float, used: set[str]) -> list[str]:
    lines = []
    for _ in range(r.randint(1, 3)):
        lines += statement(r, depth, ext, used)
    return lines


def handler_head(r: random.Random) -> str:
    kind = r.random()
    exc = r.choice(EXCS * 3 + NAMES)
    if kind < 0.35:
        return f"except {exc}:"
    if kind < 0.6:
        return f"except {exc} as {r.choice(['erro', *POOL])}:"
    if kind < 0.8:
        return f"except ({exc}, {r.choice(EXCS)}):"
    return "except Exception:"


def statement(r: random.Random, depth: int, ext: float, used: set[str]) -> list[str]:
    kinds = SIMPLE + (COMPOUND if depth < 3 else [])
    kind = r.choice(EXTENDED) if r.random() < ext else r.choice(kinds)
    used.add(kind)
    if kind == "assign":
        return [f"{r.choice(POOL)} = {operand(r)}"]
    if kind == "del":
        return [f"del {r.choice(POOL)}"]
    if kind == "expr":
        return [r.choice(POOL)]
    if kind == "def":
        return [f"def metodo(p={operand(r)}): pass"]
    if kind == "pass":
        return ["pass"]
    if kind == "raise":
        exc, form = r.choice(EXCS * 4 + NAMES[:1]), r.random()
        if form < 0.5:
            return [f"raise {exc}"]
        if form < 0.8:
            return [f"raise {exc}({operand(r)})"]
        return [f"raise {exc} from {r.choice(POOL)}"]
    if kind == "if":
        lines = [f"if {r.choice(POOL)}:", *indent(block(r, depth + 1, ext, used))]
        if r.random() < 0.5:
            lines += ["else:", *indent(block(r, depth + 1, ext, used))]
        return lines
    if kind == "try":
        lines = ["try:", *indent(block(r, depth + 1, ext, used))]
        for _ in range(r.randint(1, 2)):
            lines += [handler_head(r), *indent(block(r, depth + 1, ext, used))]
        if r.random() < 0.15:
            lines += ["except:", *indent(block(r, depth + 1, ext, used))]
        if r.random() < 0.3:
            lines += ["else:", *indent(block(r, depth + 1, ext, used))]
        return lines
    if kind == "aug":
        return [f"{r.choice(NAMES)} += {operand(r)}"]
    if kind == "binop":
        return [f"{r.choice(NAMES)} = {r.choice(NAMES)} + 1"]
    if kind == "ann":
        return [f"{r.choice(NAMES)}: int = {operand(r)}"]
    if kind == "for":
        return [f"for {r.choice(NAMES)} in ({operand(r)},):", *indent(block(r, depth + 1, ext, used))]
    if kind == "with":
        return ["with open(__file__) as arquivo:", *indent(block(r, depth + 1, ext, used))]
    return ["try:", *indent(block(r, depth + 1, ext, used)), "finally:", *indent(block(r, depth + 1, ext, used))]


def program(r: random.Random, ext: float) -> tuple[str, dict]:
    used: set[str] = set()
    body = block(r, 1, ext, used)
    prelude = [f"{name} = {r.randint(1, 3)}" for name in POOL if r.random() < 0.12]
    shape = r.random()
    if shape < 0.75:
        inner = ["class Livro:", *indent(body)]
    elif shape < 0.9:
        inner = ["def interna():", *indent(["class Livro:", *indent(body), "return Livro"]), "interna()"]
    else:
        inner = ["class Estante:", *indent(["class Livro:", *indent(body)])]
    text = "\n".join(["def calcular():", *indent([*prelude, *inner, "return 0"])]) + "\n"
    return text, {"kinds": sorted(used), "prelude": bool(prelude), "shape": "direta" if shape < 0.75 else
                  "funcao_interna" if shape < 0.9 else "classe_em_classe"}


def dynamic_reads(body: str) -> tuple[set[str], set[str]]:
    reads, outcomes = set(), set()
    for a, b in itertools.product((True, False), repeat=2):
        registro = Registro(vars(builtins))
        scope = {"__builtins__": registro, "__name__": "fuzz", "__file__": __file__}
        exec(compile(HEADER.format(a=a, b=b) + body, "<fuzz>", "exec", dont_inherit=True), scope)
        moved = [name for name in scope if name in POOL]
        for name in moved:
            dict.__setitem__(registro, name, scope.pop(name))
        registro.lidos.clear()
        try:
            scope["calcular"]()
            outcomes.add("ok")
        except Exception as error:  # o corpo gerado pode levantar; as leituras anteriores continuam reais
            outcomes.add(type(error).__name__)
        reads.update(name for name in registro.lidos if name in moved)
    return reads, outcomes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output")
    parser.add_argument("--n", type=int, default=4000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--ext", type=float, default=0.0)
    args = parser.parse_args()
    r = random.Random(args.seed)
    rows, errors, skipped = [], [], 0
    warnings.simplefilter("ignore")
    for index in range(args.n):
        body, meta = program(r, args.ext)
        source = HEADER.format(a=True, b=False) + body
        try:
            compile(source, "<fuzz>", "exec", dont_inherit=True)
        except SyntaxError:
            skipped += 1
            continue
        truth, outcomes = dynamic_reads(body)
        try:
            static = set(contract_source(source, "calcular", 10 ** 6, include_module=False)[2])
        except Exception as error:
            errors.append({"index": index, "error": f"{type(error).__name__}: {error}", "source": body})
            continue
        missing = sorted(truth - static)
        rows.append({"index": index, "missing": missing, "truth": sorted(truth), "static": sorted(static),
                     "outcomes": sorted(outcomes), "source": body, **meta})
    fn = [row for row in rows if row["missing"]]
    summary = {"module": anaconda_harness.__file__, "seed": args.seed, "n": args.n, "ext": args.ext,
               "executed": len(rows), "skipped_syntax": skipped, "static_errors": len(errors),
               "with_fn": len(fn), "fn_within_grammar": sum(not set(row["kinds"]) & set(EXTENDED) for row in fn),
               "fn_indexes": [row["index"] for row in fn]}
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump({"summary": summary, "fn": sorted(fn, key=lambda row: len(row["source"])), "errors": errors[:20]},
                  handle, ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
