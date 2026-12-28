"""Compare ANACONDA context with three offline baselines.

Usage: ab_contexto.py ROOT OUTPUT.json [--budget-bytes N]

Read casos.jsonl, gabarito.jsonl and the cases under casos/ID. Each case uses a temporary
single-commit repository and Conversation.ask. Capture Prompt.submit locally after fitting
the history. Check the actual prompt against the selected lines and original files, including references.

Relevant lines include every essential line. The bytes field counts the actual source text
including JSON framing for ANACONDA. bytes_linhas counts just the selected lines on every
arm. A failed selection has zero recall and records its error.
"""
import argparse
from dataclasses import dataclass, field
import importlib.util
from itertools import groupby
import json
from pathlib import Path
import re
import shutil
import statistics
import sys
import tempfile
from unittest.mock import patch

from anaconda_harness import chat_context, envelope, rsi_cases
from anaconda_harness.contained_files import regular_file
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.experiment_tokens import token_counter
from anaconda_harness.integrity import unique_object
from anaconda_harness.slicing import physical_lines


DEFAULT_BUDGET = 32_000
SCOPE = "."
GREP_WINDOW = 15
ARMS = ("anaconda", "arquivo_alvo", "todos_arquivos", "grep_janela")
OPTIONAL_MODULES = ("tiktoken", "tree_sitter", "tree_sitter_go", "tree_sitter_rust", "tree_sitter_typescript")


@dataclass(frozen=True)
class Case:
    id: str
    language: str
    files: dict[str, str]
    query: str
    target_file: str
    target_symbol: str
    defect: str
    essential: frozenset[tuple[str, int]]
    relevant: frozenset[tuple[str, int]]


@dataclass(frozen=True)
class Selection:
    lines: frozenset[tuple[str, int]] = frozenset()
    text: str = ""
    line_text: str = ""
    extras: dict = field(default_factory=dict)


def load_cases(root):
    """Use the same metadata and line checks as the RSI precheck, reading each source once."""
    root = Path(root)
    cases = []
    try:
        for _, record, oracle_line, oracle in rsi_cases.case_documents(root):
            folder = root / "casos" / record["id"]
            files = {}
            for name in record["files"]:
                with regular_file(folder / name, single_link=True) as source:
                    files[name] = source.read().decode("utf-8")
            counts = {name: len(physical_lines(text)) for name, text in files.items()}
            essential, relevant = rsi_cases.oracle_lines(oracle, counts, oracle_line)
            cases.append(Case(
                record["id"], record["language"], files, record["query"],
                record["target"]["file"], record["target"]["symbol"], oracle.get("defeito", ""),
                frozenset(essential), frozenset(relevant),
            ))
    except rsi_cases.CaseError as error:
        if error.code in {"missing_oracle", "empty_essentials"}:
            raise ValueError("Caso sem gabarito ou sem linhas essenciais.") from None
        raise
    except (OSError, UnicodeError):
        raise ValueError("Não foi possível ler um arquivo do caso.") from None
    return cases


def _file_lines(file, text):
    return {(file, number) for number in range(1, len(physical_lines(text)) + 1)}


def _lines_text(lines, files):
    output = []
    for file, group in groupby(sorted(lines), key=lambda pair: pair[0]):
        physical = physical_lines(files[file])
        output.extend(physical[number - 1] for _, number in group)
    return "\n".join(output)


def _simple_selection(lines, files, text=None):
    line_text = _lines_text(lines, files)
    return Selection(frozenset(lines), line_text if text is None else text, line_text)


def select_target_file(case):
    return _simple_selection(_file_lines(case.target_file, case.files[case.target_file]), case.files)


def select_all_files(case):
    lines = set()
    for file, text in case.files.items():
        lines |= _file_lines(file, text)
    return _simple_selection(lines, case.files)


def _needle(case):
    """Search for the exact symbol before falling back to the final component."""
    for needle in (case.target_symbol, case.target_symbol.replace("::", ".").rsplit(".", 1)[-1]):
        if any(needle in text for text in case.files.values()):
            return needle
    return case.target_symbol


def select_grep_window(case):
    needle, lines = _needle(case), set()
    for file, text in case.files.items():
        physical = physical_lines(text)
        for number, content in enumerate(physical, 1):
            if needle in content:
                start, end = max(1, number - GREP_WINDOW), min(len(physical), number + GREP_WINDOW)
                lines |= {(file, current) for current in range(start, end + 1)}
    return _simple_selection(lines, case.files)


def context_lines(context, files):
    """Map source context to file and line pairs, using explicit line ranges when available."""
    by_file = getattr(context, "lines_by_path", None)
    if by_file is None:
        by_file = tuple((path, None if not context.lines or path in context.reference_paths
                             else context.lines) for path in context.paths)
    lines = set()
    for path, numbers in by_file:
        if path not in files:
            raise ValueError(f"O contexto citou um arquivo fora do caso: {path}")
        if numbers is None:
            lines |= _file_lines(path, files[path])
        else:
            lines |= {(path, number) for number in numbers}
    return lines


_JAVA_NOTICES = (
    (envelope.AUXILIARY, "As linhas candidatas auxiliares são declarações candidatas por nome e aridade. "
                         "Verifique a compatibilidade dos tipos antes de concluir a vinculação."),
    (envelope.FIELDS, "As linhas de campo candidato mostram um campo literal candidato pelo identificador retornado."),
)


def _verified_layout(context, blocks, sections):
    """Rebuild the entire source envelope, not just the rows that earned credit."""
    notes = list(context.notes)
    if any(not note or "\n" in note or "\r" in note for note in notes):
        return False
    # A Java target carries fixed warnings immediately before its candidate
    # declarations. These are part of its renderer, outside context.notes.
    for prefix, notice in _JAVA_NOTICES:
        if any(path.casefold().endswith(".java") and any(line.startswith(prefix) for line in block.meta)
               for path, block in blocks.items()):
            notes.append(notice)
    body = "\n".join([*notes, *(sections[index] for index in sorted(sections))])
    return context.text == envelope.framed(body)


def _verified_lines(prompt, files):
    """Require the declared selection, rendered sources and submitted prompt to agree."""
    context = prompt.sources
    invalid = "O texto enviado não corresponde às linhas declaradas do caso."
    messages = (chat_context._json(message) for message in prompt.messages)
    if prompt.text != "\n".join([prompt.system, context.text, *messages]):
        raise ValueError(invalid)

    rendered = context.text.split("\n")
    try:
        blocks = envelope.blocks(context.text, context.paths)
    except (ValueError, OverflowError):
        raise ValueError(invalid) from None
    # The display parser keeps only the first block and the last value of a row.
    # Repeated evidence would otherwise change the prompt without changing its score.
    if (sum(line.startswith("@@ ") for line in rendered) != len(blocks)
            or sum("|" in line and line.partition("|")[0].isdigit() for line in rendered)
            != sum(len(block.rows) for block in blocks.values())):
        raise ValueError(invalid)
    declared = dict(context.lines_by_path)
    if (tuple(declared) != context.paths or len(declared) != len(context.lines_by_path)
            or any(type(n) is not int for rows in declared.values() if rows is not None for n in rows)):
        raise ValueError(invalid)
    seen, sent, sections = set(blocks), set(), {}
    for path, block in blocks.items():
        # Round-trip the exact block. A set of rows loses the spelling of each
        # number, the order, duplicate entries and the placement of gap markers.
        if path not in files or declared[path] != tuple(block.rows):
            raise ValueError(invalid)
        sections[block.start] = block.render()
        source = physical_lines(files[path])
        for number, text in block.rows.items():
            if not 1 <= number <= len(source) or source[number - 1] != text:
                raise ValueError(invalid)
            sent.add((path, number))

    headers = {"Fontes Git em JSON", chat_context._FULL_HEADER,
               "Referência Python integral do commit em JSON (apenas referência)"}
    for index, line in enumerate(rendered):
        if line not in headers:
            continue
        try:
            whole = json.loads(rendered[index + 1], object_pairs_hook=unique_object)
        except (ValueError, IndexError):
            raise ValueError(invalid) from None
        if not isinstance(whole, dict) or not whole:
            raise ValueError(invalid)
        end = index + 2
        # A whole-file target may carry a single unresolved-dependency
        # label in the same format as the metadata of a numbered target.
        if end < len(rendered) and rendered[end].startswith(envelope.UNRESOLVED):
            items = rendered[end][len(envelope.UNRESOLVED):].split("; ")
            if (len(whole) != 1 or tuple(whole) != context.paths[:1]
                    or any(path in context.reference_paths for path in whole)
                    or not all(re.fullmatch(r"[^();]+ \([^,();]+, [^,();]+\)", item) for item in items)):
                raise ValueError(invalid)
            end += 1
        sections[index] = "\n".join(rendered[index:end])
        for path, text in whole.items():
            if path in seen or path not in files or path not in declared or declared[path] is not None or text != files[path]:
                raise ValueError(invalid)
            seen.add(path)
            sent.update(_file_lines(path, text))
    if seen != set(declared) or not _verified_layout(context, blocks, sections):
        raise ValueError(invalid)
    return sent


def _capture_request(captures):
    def capture(prompt, settings, *, authorized=False, data_dir=None):
        # Keep the submitted wire text and messages even if the caller reuses
        # the mutable Prompt or edits a message after submit returns.
        snapshot = Prompt(prompt.system, prompt.sources, [message.copy() for message in prompt.messages])
        snapshot.text = prompt.text
        captures.append((snapshot, settings, prompt.size()))
        return "Resposta local.", None, {}

    return capture


def select_anaconda(case, budget, folder):
    """Collect context through the normal conversation path without contacting a provider."""
    folder.mkdir(parents=True, exist_ok=True)
    repo = folder / "repo"
    fixture_repository(repo, dict(case.files), f"Caso {case.id}")
    captures = []
    origin = GitScope(repo, SCOPE, folder / "perfil")
    settings = ChatSettings(budget=budget)
    instructions = settings.instructions
    with patch.object(Prompt, "submit", _capture_request(captures)):
        Conversation().ask(case.query, settings, origin, confirm=lambda _context: True)
    if len(captures) != 1:
        raise ValueError("A conversa deve enviar exatamente um pedido por caso.")
    prompt, submitted, reported = captures[0]
    size = len(prompt.text.encode("utf-8"))
    if (submitted != settings or prompt.system != instructions
            or prompt.messages != [{"role": "user", "content": case.query}]
            or type(reported) is not int or reported != size or size > budget):
        raise ValueError("O pedido enviado diverge da pergunta, das instruções ou do orçamento do caso.")
    context = prompt.sources
    if context is None:
        raise ValueError("A conversa não montou contexto de código para a pergunta.")
    lines = _verified_lines(prompt, case.files)
    extras = {"caminhos": list(context.paths), "recorte": bool(context.lines),
              "bytes_prompt": size}
    return Selection(frozenset(lines), context.text, _lines_text(lines, case.files), extras)


def _ratio(part, total):
    return len(part) / len(total) if total else 0.0


def calculate_metrics(selection, case, count_tokens):
    relevant = case.relevant | case.essential
    recall_essential = _ratio(selection.lines & case.essential, case.essential)
    return {
        "recall_essenciais": recall_essential,
        "recall_relevantes": _ratio(selection.lines & relevant, relevant),
        "precisao_relevantes": _ratio(selection.lines & relevant, selection.lines),
        "completo": recall_essential == 1,
        "linhas": len(selection.lines),
        "bytes": len(selection.text.encode("utf-8")),
        "bytes_linhas": len(selection.line_text.encode("utf-8")),
        "tokens_aprox": count_tokens(selection.text),
        **selection.extras,
    }


def _measure_arm(select, case, count_tokens):
    try:
        return calculate_metrics(select(), case, count_tokens)
    except Exception as error:  # Record a failed arm without interrupting the remaining cases.
        return {**calculate_metrics(Selection(), case, count_tokens), "erro": f"{type(error).__name__}: {error}"}


def measure_case(case, budget, count_tokens):
    with tempfile.TemporaryDirectory(prefix="ab-contexto-", ignore_cleanup_errors=True) as folder:
        selectors = {
            "anaconda": lambda: select_anaconda(case, budget, Path(folder)),
            "arquivo_alvo": lambda: select_target_file(case),
            "todos_arquivos": lambda: select_all_files(case),
            "grep_janela": lambda: select_grep_window(case),
        }
        arms = {name: _measure_arm(select, case, count_tokens) for name, select in selectors.items()}
    return {"id": case.id, "linguagem": case.language, "defeito": case.defect, "bracos": arms}


def _per_complete(total, complete):
    return round(total / complete, 1) if complete else None


def aggregate_arm(lines):
    complete = sum(line["completo"] for line in lines)
    total_bytes, total_tokens = sum(l["bytes"] for l in lines), sum(l["tokens_aprox"] for l in lines)
    return {
        "casos": len(lines),
        "falhas": sum("erro" in line for line in lines),
        "recall_essenciais_medio": statistics.fmean(l["recall_essenciais"] for l in lines),
        "recall_relevantes_medio": statistics.fmean(l["recall_relevantes"] for l in lines),
        "precisao_relevantes_media": statistics.fmean(l["precisao_relevantes"] for l in lines),
        "completos": complete,
        "fracao_completos": complete / len(lines),
        "bytes_total": total_bytes,
        "bytes_linhas_total": sum(l["bytes_linhas"] for l in lines),
        "tokens_total": total_tokens,
        "bytes_por_caso_completo": _per_complete(total_bytes, complete),
        "tokens_por_caso_completo": _per_complete(total_tokens, complete),
    }


def aggregate(results):
    def by_arm(subset):
        return {arm: aggregate_arm([r["bracos"][arm] for r in subset]) for arm in ARMS}

    languages = sorted({r["linguagem"] for r in results})
    return {"geral": by_arm(results),
            "por_linguagem": {lang: by_arm([r for r in results if r["linguagem"] == lang]) for lang in languages}}


def environment(method_tokens):
    return {
        "python": sys.version.split()[0],
        "metodo_tokens": method_tokens,
        "modulos": {name: importlib.util.find_spec(name) is not None for name in OPTIONAL_MODULES},
        "java": shutil.which("java") is not None,
    }


def _table(title, aggregates):
    lines = [f"### {title}", "",
              "| braço | casos | falhas | recall ess. | recall rel. | precisão | completos | bytes | bytes linhas | tokens | bytes/completo |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm, a in aggregates.items():
        by_complete = "-" if a["bytes_por_caso_completo"] is None else f"{a['bytes_por_caso_completo']:.0f}"
        lines.append(
            f"| {arm} | {a['casos']} | {a['falhas']} | {a['recall_essenciais_medio']:.3f} "
            f"| {a['recall_relevantes_medio']:.3f} | {a['precisao_relevantes_media']:.3f} "
            f"| {a['completos']}/{a['casos']} ({a['fracao_completos']:.0%}) | {a['bytes_total']} "
            f"| {a['bytes_linhas_total']} | {a['tokens_total']} | {by_complete} |")
    return "\n".join(lines)


def markdown_summary(result):
    context = result["ambiente"]
    missing = [name for name, exists in context["modulos"].items() if not exists and name != "tiktoken"]
    parts = [f"# A/B de contexto (orçamento {result['orcamento_bytes']} bytes; tokens: {context['metodo_tokens']})", ""]
    if missing:
        parts += [f"Aviso: módulos ausentes ({', '.join(missing)}); recortes que dependem deles degradam "
                   "para o arquivo inteiro ou falham.", ""]
    parts.append(_table("Geral", result["agregados"]["geral"]))
    for language, aggregates in result["agregados"]["por_linguagem"].items():
        parts += ["", _table(language, aggregates)]
    return "\n".join(parts)


def measure(root, budget):
    count_tokens, method = token_counter()
    results = [measure_case(case, budget, count_tokens) for case in load_cases(root)]
    return {"orcamento_bytes": budget, "ambiente": environment(method), "casos": results,
            "agregados": aggregate(results)}


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Medidor A/B offline do contexto do ANACONDA.")
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget-bytes", type=int, default=DEFAULT_BUDGET)
    options = parser.parse_args(arguments)
    result = measure(options.root, options.budget_bytes)
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Preserve accented characters on Windows terminals.
    print(markdown_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
