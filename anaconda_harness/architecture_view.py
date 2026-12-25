"""Terminal screen of `/arquitetura`: directories, Python dependencies and import cycles.

A pipe or a file gets every line. A terminal gets the totals and the most connected files of a large project.
"""
from __future__ import annotations

from collections import Counter

from . import theme
from .terminal_views import _count, _path_label
from .theme import Item, Line, Title

_LISTED = 40  # dependencies, directories or components shown one by one
_TOP = 8
_CYCLES = 10


def blocks(graph: dict, *, full: bool = False) -> list:
    limit = 10 ** 9 if full else _LISTED
    arrow = "→" if theme.mode().unicode else "->"
    result = [Title("Arquitetura", note=f"{_path_label(graph['scope'])} · {graph['commit'][:12]}"), Title("Diretórios", level=2)]
    folders = [item for item in graph["directories"] if full or item["direct_files"]]  # an empty level only repeats a prefix
    result += [Item(f"{_path_label(item['path'])}  ({_count(item['direct_files'], 'arquivo direto', 'arquivos diretos')})")
               for item in folders[:limit]] or [_none()]
    if len(folders) > limit:
        result.append(_more(len(folders) - limit))
    if not full and not any(item.get("subtree_python", 1) for item in graph["directories"]):
        return [*result, Title("Dependências Python", level=2),
                Line("Este escopo não tem arquivos Python, e o mapa de dependências ainda cobre só essa linguagem. "
                     "Use /buscar imports:NOME para seguir os imports das outras.", "muted")]
    return [*result, *_dependencies(graph["edges"], limit, arrow), *_cycles(graph, arrow, full), *_order(graph, limit)]


def _none(feminine: bool = False) -> Line:
    return Line("nenhuma" if feminine else "nenhum", "muted")


def _more(number: int) -> Line:
    return Line(f"… e mais {number}", "muted")


def _dependencies(edges: list, limit: int, arrow: str) -> list:
    result = [Title("Dependências Python", level=2)]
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
    cycles, deferred = graph["import_cycles"]["loading"], graph["import_cycles"]["deferred"]
    shown = cycles if full else cycles[:_CYCLES]
    for item in shown:
        path = f" {arrow} ".join(_path_label(name) for name in (*item["path"], item["path"][0]))
        larger = item["files"] > len(item["path"])
        result.append(Item(f"{path}  (em um grupo de {_count(item['files'], 'arquivo', 'arquivos')})" if larger else path))
    if len(cycles) > len(shown):
        result.append(_more(len(cycles) - len(shown)))
    if deferred:
        result.append(Line(f"{_count(deferred, 'ciclo só existe', 'ciclos só existem')} por causa de imports dentro de funções, "
                           "que não impedem o carregamento.", "muted"))
    return result if cycles or deferred else [*result, _none(True)]


def _order(graph: dict, limit: int) -> list:
    order = graph["topology"]["dependency_order"]
    result = [Title("Componentes em ordem de dependência", level=2)]
    if len(order) > limit:
        return [*result, Line(f"{_count(len(order), 'componente', 'componentes')}. Escolha uma pasta com /escopo para ver a ordem.", "muted")]
    return result + ([Item(", ".join(map(_path_label, group))) for group in order] or [_none()])
