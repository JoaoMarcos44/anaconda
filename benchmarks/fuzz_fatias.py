"""Fuzzer do fatiador com oráculo dinâmico de dependência de dados (ferramenta de validação).

Gera funções pequenas (atribuições, laços com break/continue/else, try/except/else/finally, match com
capturas e guardas, walrus, compreensões) e as executa sob rastreamento por opcode. Cada STORE_FAST
registra a linha que definiu a variável e as linhas de que aquele valor dependeu; cada LOAD_FAST
acumula essas dependências na instrução em execução. A fatia dinâmica de dados de uma linha é a união,
sobre todas as execuções, das linhas de que os valores lidos por ela dependeram.

Verdade independente do fatiador: toda linha da fatia dinâmica de L é uma dependência real de L em
alguma execução, logo tem de estar na fatia estática de L. FN = linha dinâmica ausente da estática.
O oráculo só subestima: caminhos não executados e dependências de controle ficam de fora.
Uso: python -P fuzz_fatias.py SAIDA.json [--n 2000] [--seed 1] [--sem match,try] [--extras curto,with,del]
Os extras ficam fora do fluxo padrão para que a mesma semente gere os mesmos programas entre rodadas.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
import dis
import json
import random
import sys
import warnings

import anaconda_harness
from anaconda_harness.slicing import slice_text

VARS = ["v0", "v1", "v2", "v3"]
ATOMS = VARS + ["a", "b", "0", "1", "2"]
INPUTS = [(0, 0, []), (1, 0, [1, 2]), (2, 3, [0, 5, 2]), (-1, 2, [3]), (3, 1, [1, 0, 4, 2]), (0, 2, [2, 2])]
MAX_STEPS = 20_000
EXTRA: set[str] = set()


class CM:
    """Gerenciador de contexto dos programas gerados; swallow=True suprime exceções comuns do corpo."""

    def __init__(self, value, swallow):
        self.value, self.swallow = value, swallow

    def __enter__(self):
        return self.value

    def __exit__(self, kind, error, traceback):
        return bool(self.swallow and kind is not None and issubclass(kind, Exception))


class Limite(BaseException):
    """Interrompe execuções longas demais sem ser capturada pelos except gerados."""


def atom(r):
    return r.choice(ATOMS)


def expr(r):
    kind = r.random()
    if kind < 0.35:
        return atom(r)
    if kind < 0.75:
        return f"{atom(r)} {r.choice('+-*')} {atom(r)}"
    if kind < 0.9:
        return f"{atom(r)} // {atom(r)}"
    return f"sum([t9 * {atom(r)} for t9 in xs if t9 > {atom(r)}])"


def cond(r):
    return f"{atom(r)} {r.choice(['<', '>', '==', '!='])} {atom(r)}"


def indent(lines):
    return ["    " + line for line in lines]


def block(r, depth, loop, off, calm=False):
    lines = []
    for _ in range(r.randint(1, 3)):
        lines += statement(r, depth, loop, off, calm)
    return lines


def statement(r, depth, loop, off, calm):
    kinds = ["assign"] * 4 + ["aug"] * 2 + ["pair", "pass"]
    if not calm:
        kinds += ["raise"] + (["break", "continue"] if loop else [])
    if depth < 3:
        kinds += ["if"] * 3 + ["walrus", "for", "while", "try", "try", "match"] + ([] if calm else ["return"])
    if depth < 3:
        kinds += [k for k in ("curto", "curto", "with", "with") if k in EXTRA]
    kinds += [k for k in ("del",) if k in EXTRA]
    kind = r.choice([k for k in kinds if k not in off])
    v = r.choice(VARS)
    w = r.choice([name for name in VARS if name != v])
    if kind == "assign":
        return [f"{v} = {expr(r)}"]
    if kind == "aug":
        return [f"{v} {r.choice(['+=', '-='])} {expr(r)}"]
    if kind == "pair":
        return [f"{v}, {w} = {expr(r)}, {expr(r)}"]
    if kind == "pass":
        return ["pass"]
    if kind == "raise":
        return [f"if {cond(r)}:", "    raise ValueError"]
    if kind in ("break", "continue"):
        return [f"if {cond(r)}:", f"    {kind}"]
    if kind == "return":
        return [f"if {cond(r)}:", f"    return {expr(r)}"]
    if kind == "if":
        lines = [f"if {cond(r)}:", *indent(block(r, depth + 1, loop, off, calm))]
        if r.random() < 0.5:
            lines += ["else:", *indent(block(r, depth + 1, loop, off, calm))]
        return lines
    if kind == "walrus":
        return [f"if ({v} := {expr(r)}) > {atom(r)}:", *indent(block(r, depth + 1, loop, off, calm))]
    if kind == "for":
        lines = [f"for {v} in xs:", *indent(block(r, depth + 1, True, off, calm))]
        if r.random() < 0.3:
            lines += ["else:", *indent(block(r, depth + 1, loop, off, calm))]
        return lines
    if kind == "while":
        # O contador próprio sobe antes de qualquer continue: o laço sempre termina.
        lines = [f"w{depth} = 0", f"while w{depth} < 3:", *indent([f"w{depth} += 1", *block(r, depth + 1, True, off, calm)])]
        if r.random() < 0.3:
            lines += ["else:", *indent(block(r, depth + 1, loop, off, calm))]
        return lines
    if kind == "try":
        lines = ["try:", *indent(block(r, depth + 1, loop, off, calm))]
        heads = r.sample(["except ZeroDivisionError:", "except ValueError:", "except ValueError as e9:", "except Exception:"],
                         r.randint(0, 2))
        heads.sort(key=lambda head: head.startswith("except Exception"))
        for head in heads:
            lines += [head, *indent(block(r, depth + 1, loop, off, calm))]
        if heads and r.random() < 0.3:
            lines += ["else:", *indent(block(r, depth + 1, loop, off, calm))]
        if not heads or r.random() < 0.4:
            lines += ["finally:", *indent(block(r, depth + 1, loop, off, True))]
        return lines
    if kind == "curto":
        form = r.random()
        if form < 0.3:
            return [f"{w} = ({v} := {expr(r)}) if {cond(r)} else {atom(r)}"]
        if form < 0.5:
            head = f"while (w{depth} := w{depth} - 1) > 0 and ({v} := {expr(r)}) != {atom(r)}:"
            return [f"w{depth} = 3", head, *indent(block(r, depth + 1, True, off, calm))]
        head = f"if {cond(r)} {r.choice(['or', 'and'])} ({v} := {expr(r)}) > {atom(r)}:"
        return [head, *indent(block(r, depth + 1, loop, off, calm))]
    if kind == "with":
        head = f"with CM({expr(r)}, {r.choice(['False', 'True'])}) as {v}:"
        return [head, *indent(block(r, depth + 1, loop, off, calm))]
    if kind == "del":
        return [f"del {v}"]
    if "%" in (subject := r.choice([f"{atom(r)} % 3", f"({atom(r)}, {atom(r)})"])):
        options = ["case 0:", f"case 1 | 2 if {cond(r)}:", f"case {v} if {v} > {atom(r)}:"]
    else:
        options = [f"case ({v}, 0):", f"case (0, {v}) | ({v}, 1):", f"case ({v}, {w}) if {v} > {w}:", f"case ({v}, _):"]
    lines = [f"match {subject}:"]
    for head in r.sample(options, r.randint(1, len(options))):
        lines += indent([head, *indent(block(r, depth + 1, loop, off, calm))])
    if r.random() < 0.5:
        lines += indent(["case _:", *indent(block(r, depth + 1, loop, off, calm))])
    return lines


def program(r, off):
    body = ["v0 = a", "v1 = b", "v2 = 0", "v3 = 1", *block(r, 1, False, off), *block(r, 1, False, off),
            "return v0 + v1 + v2 + v3"]
    return "\n".join(["def f(a, b, xs):", *indent(body)]) + "\n"


def trace(func, args, case_parent, dyn, unknown):
    """Executa func(*args) acumulando em dyn[linha] as linhas de que seus valores lidos dependeram."""
    code = func.__code__
    table = {ins.offset: ins for ins in dis.get_instructions(code)}
    last: dict[str, frozenset] = {}
    iter_deps: dict[int, frozenset] = {}
    match_deps: dict[int, frozenset] = {}
    state = {"line": None, "acc": set(), "steps": 0}

    def close():
        if state["line"] is not None:
            dyn[state["line"]] |= state["acc"] | {state["line"]}
            match_deps[state["line"]] = frozenset(state["acc"])

    def tracer(frame, event, arg):
        if frame.f_code is not code:
            return None
        frame.f_trace_opcodes = True
        if event != "opcode":
            return tracer
        state["steps"] += 1
        if state["steps"] > MAX_STEPS:
            raise Limite
        ins = table.get(frame.f_lasti)
        if ins is None:
            return tracer
        line = (ins.positions.lineno if ins.positions else None) or state["line"]
        if line != state["line"]:
            close()
            state["line"], state["acc"] = line, set()
            if line in case_parent:
                # A captura recebe o valor do sujeito, avaliado na linha do match.
                state["acc"] |= match_deps.get(case_parent[line], frozenset()) | {case_parent[line]}
        acc, name = state["acc"], ins.opname
        names = ins.argval if isinstance(ins.argval, tuple) else (ins.argval,)
        if name == "GET_ITER":
            iter_deps[line] = frozenset(acc)
        elif name == "FOR_ITER":
            acc |= iter_deps.get(line, frozenset())
        elif name == "LOAD_FAST_AND_CLEAR":
            pass  # guarda o vínculo externo do alvo de uma compreensão embutida; não é leitura
        elif name == "STORE_FAST_LOAD_FAST":
            last[names[0]] = frozenset(acc | {line})
            acc |= last.get(names[1], frozenset())
        elif name.startswith("LOAD_FAST"):
            for var in names:
                acc |= last.get(var, frozenset())
        elif name.startswith("STORE_FAST"):
            for var in names:
                last[var] = frozenset(acc | {line})
        elif name == "DELETE_FAST":
            last.pop(names[0], None)
        elif "FAST" in name or "DEREF" in name:
            unknown.add(name)
        return tracer

    sys.settrace(tracer)
    try:
        func(*args)
        outcome = "ok"
    except Limite:
        outcome = "limite"
    except Exception as error:
        outcome = type(error).__name__
    finally:
        sys.settrace(None)
    close()
    return outcome


def structure(source):
    """Mapas próprios do programa: linha do case -> linha do match; linha -> caminho de blocos."""
    tree = ast.parse(source)
    case_parent, path = {}, {}

    def visit(node, trail):
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            for child in getattr(node, field, []) or []:
                label = (*trail, f"{type(node).__name__}.{field}")
                if isinstance(child, ast.match_case):
                    case_parent[child.pattern.lineno] = node.lineno
                    path[child.pattern.lineno] = (*label, "case")
                    visit(child, label)
                else:
                    path[child.lineno] = label
                    visit(child, label)

    visit(tree.body[0], ())
    return case_parent, path


def signature(path, criterion, missing):
    one, two = path.get(missing, ()), path.get(criterion, ())
    common = 0
    while common < min(len(one), len(two)) and one[common] == two[common]:
        common += 1
    shared = one[common - 1] if common else "função"
    return f"def@{'/'.join(one[common:]) or '.'} -> uso@{'/'.join(two[common:]) or '.'} (em {shared})"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output")
    parser.add_argument("--n", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--sem", default="")
    parser.add_argument("--extras", default="")
    args = parser.parse_args()
    off = set(filter(None, args.sem.split(",")))
    EXTRA.update(filter(None, args.extras.split(",")))
    r = random.Random(args.seed)
    warnings.simplefilter("ignore")
    counts = Counter()
    unknown: set[str] = set()
    signatures: dict[str, dict] = {}
    failing = []
    rejected: dict[int, list] = {}
    sizes: dict[int, dict] = {}
    for index in range(args.n):
        source = program(r, off)
        try:
            scope: dict = {"CM": CM}
            exec(compile(source, "<fuzz>", "exec", dont_inherit=True), scope)
        except SyntaxError:
            counts["skipped_syntax"] += 1
            continue
        case_parent, path = structure(source)
        dyn: dict[int, set] = defaultdict(set)
        for values in INPUTS:
            counts["run_" + trace(scope["f"], (values[0], values[1], list(values[2])), case_parent, dyn, unknown)] += 1
        counts["programs"] += 1
        pairs = []
        for line in sorted(dyn):
            try:
                static = {row["line"] for row in slice_text(source, line)["lines"]}
            except ValueError as error:
                counts["rejected: " + str(error)[:60]] += 1
                rejected.setdefault(index, []).append(line)
                continue
            counts["lines_checked"] += 1
            sizes.setdefault(index, {})[line] = len(static)
            counts["static_lines"] += len(static)
            counts["dynamic_lines"] += len(dyn[line])
            for missing in sorted(dyn[line] - static):
                pairs.append((line, missing))
        if pairs:
            counts["programs_with_fn"] += 1
            counts["fn_pairs"] += len(pairs)
            failing.append({"index": index, "pairs": pairs, "source": source})
            for line, missing in pairs:
                key = signature(path, line, missing)
                entry = signatures.setdefault(key, {"signature": key, "count": 0, "example": None})
                entry["count"] += 1
                if entry["example"] is None or len(source) < len(entry["example"]["source"]):
                    entry["example"] = {"index": index, "criterion": line, "missing": missing, "source": source}
    ranked = sorted(signatures.values(), key=lambda entry: -entry["count"])
    summary = {"module": anaconda_harness.__file__, "seed": args.seed, "n": args.n, "sem": sorted(off), "extras": sorted(EXTRA),
               **dict(sorted(counts.items())), "signatures": len(ranked), "unknown_opcodes": sorted(unknown)}
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump({"summary": summary, "signatures": ranked, "fn": failing, "rejected": rejected, "sizes": sizes},
                  handle, ensure_ascii=False)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
