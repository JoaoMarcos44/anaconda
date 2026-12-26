"""Terminal screen of `/arquitetura`: directories, dependencies between files and import cycles.

A pipe or a file gets every line. A terminal gets the totals and the most connected files of a large project.
"""
from __future__ import annotations

from collections import Counter

from . import theme
from .i18n import word
from .terminal_views import _count, _path_label
from .theme import Item, Line, Title

_LISTED = 40  # dependencies, directories or components shown one by one
_TOP = 8
_CYCLES = 10
_MISSING = 5


def blocks(graph: dict, *, full: bool = False) -> list:
    limit = 10 ** 9 if full else _LISTED
    arrow = "→" if theme.mode().unicode else "->"
    result = [Title("Arquitetura", note=f"{_path_label(graph['scope'])} · {graph['commit'][:12]}"), Title("Diretórios", level=2)]
    folders = [item for item in graph["directories"] if full or item["direct_files"]]  # an empty level only repeats a prefix
    result += [Item(f"{_path_label(item['path'])}  ({_count(item['direct_files'], 'arquivo direto', 'arquivos diretos')})")
               for item in folders[:limit]] or [_none()]
    if len(folders) > limit:
        result.append(_more(len(folders) - limit))
    others, python = graph["other_languages"], graph["coverage"]["analyzed_python"]
    if not others["files"] and not full and not graph["coverage"]["eligible_python"]:
        return [*result, Title("Dependências", level=2),
                Line("Este escopo não tem arquivos das linguagens que o mapa cobre: Python, JavaScript, TypeScript, Go, Rust, "
                     "Java, Kotlin, C, C++, C#, PHP, Ruby, Swift e Dart.", "muted")]
    return [*result, *_dependencies(graph["edges"] + others["edges"], limit, arrow, {"Python": python, **others["files"]} if others["files"] else {}),
            *_cycles(graph, arrow, full), *_missing(others["missing"], arrow, full), *_order(graph, limit)]


def file_blocks(links: dict) -> list:
    """Who imports one file and what it imports. `/ler` opens each line shown."""
    importers, imports = links["importers"], links["imports"]
    result = [Title(_path_label(links["path"]))]
    if importers or not links["path"].endswith("/"):
        result.append(Title("Importado por", level=2, note=_count(len(importers), "arquivo", "arquivos")))
        result += [Item(_path_label(path) + (f":{lines[0]}" if lines else "")) for path, lines in importers] or [_none()]
    if not links["path"].endswith("/"):
        result += [Title("Importa", level=2, note=_count(len(imports), "arquivo", "arquivos")), *([Item(_path_label(path)) for path in imports] or [_none()])]
    return result


def folder_blocks(links: dict, lines: dict | None = None, *, full: bool = False) -> list:
    """What uses a folder, what it uses and its own files that the others import the most. `lines` has the line of each import."""
    result = [Title(_path_label(links["path"]), note=_count(links["files"], "arquivo", "arquivos"))]
    for title, found in (("Usada por", links["users"]), ("Usa de fora", links["used"]), ("Mais importados dentro dela", links["inside"])):
        rows = sorted(found.items(), key=lambda item: (-item[1], item[0]))
        shown = rows if full else rows[:_TOP]
        result.append(Title(title, level=2, note=_count(len(rows), "arquivo", "arquivos")))
        if found is links["users"]:
            result += [Item(f"{_path_label(path)}{f':{lines[path]}' if lines and path in lines else ''}  (importa {_count(number, 'arquivo', 'arquivos')})")
                       for path, number in shown]
        else:
            result += [Item(f"{_path_label(path)}  (importado por {_count(number, 'arquivo', 'arquivos')})") for path, number in shown]
        if len(rows) > len(shown):
            result.append(_more(len(rows) - len(shown)))
        elif not rows:
            result.append(_none())
    return result


def _none(feminine: bool = False) -> Line:
    return Line(word("nenhuma" if feminine else "nenhum"), "muted")


def _more(number: int) -> Line:
    return Line(f"… e mais {number}", "muted")


def _dependencies(edges: list, limit: int, arrow: str, languages: dict) -> list:
    result = [Title("Dependências" if languages else "Dependências Python", level=2)]
    if languages:
        named = ", ".join(f"{language} {number}" for language, number in sorted(languages.items(), key=lambda item: (-item[1], item[0])) if number)
        result.append(Line(f"Arquivos lidos: {named}.", "muted"))
    if len(edges) <= limit:
        return result + ([Item(f"{_path_label(edge['source'])} {arrow} {_path_label(edge['target'])}") for edge in edges] or [_none(True)])
    files = {edge[side] for edge in edges for side in ("source", "target")}
    imported, importing = Counter(edge["target"] for edge in edges), Counter(edge["source"] for edge in edges)
    result.append(Line(f"{_count(len(edges), 'ligação', 'ligações')} entre {_count(len(files), 'arquivo', 'arquivos')}. "
                       "Use /escopo PASTA e repita /arquitetura para ver uma por uma."))
    first = lambda counter: sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))[:_TOP]
    result.append(Title("Mais importados", level=2))
    result += [Item(f"{_path_label(path)}  (importado por {_count(number, 'arquivo', 'arquivos')})") for path, number in first(imported)]
    result.append(Title("Importam mais", level=2))
    result += [Item(f"{_path_label(path)}  (importa {_count(number, 'arquivo', 'arquivos')})") for path, number in first(importing)]
    return result


def _cycles(graph: dict, arrow: str, full: bool) -> list:
    """The cycles that happen while modules load, apart from the ones closed by an import inside a function."""
    result = [Title("Dependências circulares", level=2)]
    others = graph["other_languages"]
    cycles = graph["import_cycles"]["loading"] + others["cycles"]["loading"]
    deferred, groups = graph["import_cycles"]["deferred"] + others["cycles"]["deferred"], others["groups"]
    shown = cycles if full else cycles[:_CYCLES]
    for item in shown:
        path = f" {arrow} ".join(_path_label(name) for name in (*item["path"], item["path"][0]))
        larger = item["files"] > len(item["path"])
        result.append(Item(f"{path}  (em um grupo de {_count(item['files'], 'arquivo', 'arquivos')})" if larger else path))
    if len(cycles) > len(shown):
        result.append(_more(len(cycles) - len(shown)))
    if deferred:
        result.append(Line(f"{_count(deferred, 'ciclo só existe', 'ciclos só existem')} por causa de imports dentro de funções ou só de tipos, "
                           "que não impedem o carregamento.", "muted"))
    if groups:
        result.append(Line(f"{_count(groups['files'], 'arquivo', 'arquivos')} em {_count(groups['count'], 'grupo', 'grupos')} se referem uns "
                           "aos outros em linguagens que permitem isso, como Java e Rust. "
                           f"O maior grupo tem {_count(groups['largest'], 'arquivo', 'arquivos')}.", "muted"))
    return result if cycles or deferred or groups else [*result, _none(True)]


def _missing(items: list, arrow: str, full: bool) -> list:
    if not items:
        return []
    shown = items if full else items[:_MISSING]
    result = [Title("Imports sem arquivo", level=2), Line("Podem ser arquivos gerados na compilação ou caminhos errados.", "muted")]
    result += [Item(f"{_path_label(item['source'])} {arrow} {_path_label(item['import'])}") for item in shown]
    return result + ([_more(len(items) - len(shown))] if len(items) > len(shown) else [])


def _order(graph: dict, limit: int) -> list:
    order = graph["topology"]["dependency_order"] + graph["other_languages"]["dependency_order"]
    if not order and graph["other_languages"]["files"]:
        return []  # Go: an import names a folder, not a file
    result = [Title("Componentes em ordem de dependência", level=2)]
    if len(order) > limit:
        return [*result, Line(f"{_count(len(order), 'componente', 'componentes')}. Escolha uma pasta com /escopo para ver a ordem.", "muted")]
    return result + ([Item(", ".join(map(_path_label, group))) for group in order] or [_none()])
