"""Prepare and validate a patch, then apply it after human review."""
from __future__ import annotations

from contextlib import closing, suppress
from dataclasses import dataclass, replace
import hashlib
import keyword
from pathlib import Path
import posixpath
import sys
import time
from typing import NamedTuple, TypedDict
import unicodedata

from . import lazy_re as re
from . import engineering_context, name_definitions, patch_kind, plain_names, providers, question_focus, scope_lookup, snapshot, word_ranking
from .kept_files import Kept
from .ledger import patch_attempt, patch_record, patches, transition_patch, verify_patch
from .ledger_patches import record_verification
from .ledger_store import patiently
from .locking import audit_lock
from .patch_prompt import PATCH_SCHEMA, PatchResponse, extract_response, build_request
from .patching import Limits, Validation, _git_path, _invalid_path, _protected, applied_reasons, validate_patch
from .policy import ScopePolicy, policy_for
from .privacy import display_path, privacy_flags
from .provenance import Reply, require_identity
from .review import validate_settings
from .sandbox_git import (
    UNFINISHED_CODE, UNPROVEN_CODE, Outcome, _git, apply_patch, execute_reviewed as execute, with_worktree,
)
from .snapshot import _repository_location, inventory, read_inventory, repository_root


TEST_TIMEOUT_S = 300.0
BYTES_PER_TOKEN = 4  # Rough cost estimate before submission.
RECORD_OUTPUT_LIMIT = 4000
_ID = re.compile(r"patch_[0-9a-f]{32}\Z")
_SHORT = re.compile(r"[0-9a-f]{8}\Z")
_WRITTEN_FILE = re.compile(r"(?<![\w./\\-])[\w./\\@+-]*\w\.[A-Za-z]\w{0,9}(?![\w/\\])")


class _SendOptions(TypedDict, total=False):
    effort: str
    deadline: float


@dataclass(frozen=True)
class Repair:
    patch_id: str
    diff: str
    targets: tuple[str, ...]
    modules: tuple[str, ...]
    new_tests: tuple[str, ...]
    extra_tests: tuple[str, ...]
    kind: str = patch_kind.CHANGE


@dataclass(frozen=True)
class Preparation:
    root: Path
    commit: str
    request: str
    prompt: str
    targets: tuple[str, ...]
    inventory: frozenset[str]
    policy: ScopePolicy
    tests: tuple[str, ...]
    location: Path
    mapping: tuple[str, ...]
    new_files: tuple[str, ...] = ()
    neighbors: tuple[str, ...] = ()
    suggested_tests: tuple[str, ...] = ()
    preview: bool = False
    new_project: bool = False
    repair: Repair | None = None
    withheld: tuple[str, ...] = ()  # files that stay out because they may hold a secret
    kind: str = patch_kind.CHANGE  # what the new tests have to prove
    has_python: bool = True  # the tests run with pytest, so a project without Python cannot have a patch
    findings: tuple[str, ...] = ()  # the request is about these
    out_of_reach: bool = False  # nothing in Python uses the files that the request names, so a new test has little to run

    @property
    def bytes(self) -> int:
        return len(self.prompt.encode("utf-8"))

    @property
    def estimated_tokens(self) -> int:
        return -(-self.bytes // BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Result:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    diff: str
    response: PatchResponse | None
    tests: dict | None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_id(patch_id: str) -> str:
    return patch_id[len("patch_"):len("patch_") + 8]


def option_path(path: str) -> str:
    """Translate shell separators without resolving parent segments or absolute paths."""
    path = path.replace("\\", "/")
    return "." if path == "./" else path.removeprefix("./")


def _test_targets(tests) -> tuple[str, ...]:
    for target in tests:
        if not engineering_context.valid_test_target(target):
            raise ValueError(f"Alvo de teste inválido: {target[:80]!r}. Use caminhos relativos do repositório.")
    return tuple(dict.fromkeys(tests))


def _paths(paths, name: str) -> tuple[str, ...]:
    if (not isinstance(paths, (list, tuple)) or not all(isinstance(path, str) and path for path in paths)
            or len(set(paths)) != len(paths)):
        raise ValueError(f"{name} deve conter caminhos distintos do repositório.")
    return tuple(paths)


def _same_test_path(target: str, path: str) -> bool:
    target = posixpath.normpath(target.partition("::")[0])
    return target.casefold() == path.casefold() or target.upper() == path.upper()


def _module_names(paths: tuple[str, ...], *, existing: tuple[str, ...] = (),
                  required_targets: int = 0) -> tuple[set[str], set[str]]:
    """Check names and the test slot before touching either a new or an existing repository."""
    if len(paths) + required_targets >= Limits().max_files:
        raise ValueError("Módulos novos excedem o limite do patch, que também deve incluir um teste novo.")
    folded, uppercase = {p.casefold() for p in existing}, {p.upper() for p in existing}
    for path in paths:
        parts = path.split("/")
        name = parts[-1]
        stem = name[:-3] if name.endswith(".py") else ""
        invalid_chars = any(char in '<>|?*' or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in path)
        reserved = any(re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
                       for part in parts)
        if (_invalid_path(path) or invalid_chars or reserved or len(parts) < 2
                or any(part.startswith(".") for part in parts)
                or not stem.isidentifier() or keyword.iskeyword(stem) or engineering_context.is_test_path(path)
                or name.casefold() in {"test.py", "conftest.py"} or _protected(path)):
            raise ValueError(f"Módulo novo inválido ou protegido: {path!r}. Ele deve ser um arquivo .py em uma pasta do projeto, como src/desconto.py, e não pode ser um teste.")
        key, upper = path.casefold(), path.upper()
        if key in folded or upper in uppercase:
            raise ValueError(f"Módulo novo já existe ou colide com outro caminho: {path!r}.")
        folded.add(key)
        uppercase.add(upper)
    return folded, uppercase


def initial_modules(name: str, files: tuple[str, ...], paths: tuple[str, ...]) -> tuple[str, ...]:
    _module_names(paths, existing=files, required_targets=1)
    if any(path.rpartition("/")[0] != name for path in paths):
        raise ValueError(f"Crie os módulos adicionais diretamente em {name}/.")
    return tuple(sorted(paths))


def _new_modules(root: Path, location: Path, index: snapshot.Inventory, policy: ScopePolicy,
                 paths: tuple[str, ...]) -> tuple[str, ...]:
    if not paths:
        return ()
    folded, uppercase = _module_names(paths)
    for path in paths:
        parts = path.split("/")
        if index.scope != "." and not path.startswith(index.scope + "/"):
            raise ValueError(f"Módulo novo fora do escopo autorizado: {path!r}.")
        parent = path.rpartition("/")[0]
        if not policy.includes(path) or not any(item.startswith(parent + "/") for item in index.entries):
            raise ValueError(f"Diretório do módulo novo não está autorizado: {path!r}. Use uma pasta que já tem arquivos no último commit.")
        candidate = root / path
        try:
            resolved = candidate.resolve()
            parents = (root.joinpath(*parts[:i]) for i in range(1, len(parts)))
            linked = any(parent.is_symlink() or parent.is_junction() for parent in parents)
        except (OSError, RuntimeError):
            raise ValueError(f"Não foi possível verificar o módulo novo: {path!r}.") from None
        if (not resolved.is_relative_to(location) or linked or not candidate.parent.is_dir()
                or candidate.exists() or candidate.is_symlink()):
            raise ValueError(f"Módulo novo já existe ou está fora do diretório autorizado: {path!r}.")
    # HEAD can contain deleted, filtered or differently cased paths. Retain only the requested names.
    with closing(snapshot.tree_paths(root, index.commit, include_directories=True)) as names:
        for name in names:
            if name.casefold() in folded or name.upper() in uppercase:
                raise ValueError("Módulo novo já existe ou colide com outro caminho no commit base.")
    return tuple(sorted(paths))


def _too_large(index, path: str) -> ValueError:
    return ValueError(f"{display_path(path)} passa de {index.size_limits[path] // 1024} KiB, o limite de um arquivo no patch. "
                      "Escolha um arquivo menor ou divida este antes.")


def _refuse_large(index, request: str, about: list[str]) -> None:
    """Stop when the request is about a file above the limit: any other one would not help."""
    large = [path for path in index.oversized if path in index.size_limits]
    written = [name.replace("\\", "/") for name in _WRITTEN_FILE.findall(request)]
    for path in large:
        if any(f"/{path}".endswith(f"/{name}") for name in written) and not any(f"/{known}".endswith(f"/{name}") for name in written for known in index.entries):
            raise _too_large(index, path)
    for name in question_focus.named_words(request)[:4]:
        found = {path for path, _ in name_definitions.find(index, name.replace(".", "::")).locations}
        if found and found.isdisjoint(index.entries) and found.isdisjoint(about):
            raise _too_large(index, sorted(found, key=lambda path: (engineering_context.is_test_path(path), path))[0])


def _secret_in(path: str, flags) -> ValueError:
    lines = sorted({flag["line"] for flag in flags if flag["line"]})
    place = f"{display_path(path)}:{lines[0]}" if lines else display_path(path)
    return ValueError(f"A verificação de privacidade achou um possível segredo em {place}, então o arquivo não vai para o modelo. Troque o valor por uma variável de ambiente "
                      "ou escolha outro arquivo com --alvo.")


def _without_secrets(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list]]:
    """The files that can go, and the flags of the ones that stay out."""
    flagged = {path: flags for path, source in files.items() if (flags := privacy_flags({path: source}))}
    return {path: source for path, source in files.items() if path not in flagged}, flagged


def _focused_sources(index: snapshot.Inventory, selected: tuple[str, ...]) -> tuple[dict[str, str], dict[str, str]]:
    for path in selected:
        if path in index.entries:
            continue
        if path in index.size_limits:
            raise _too_large(index, path)
        from .nearby import look_alike
        if similar := look_alike([*index.entries, *index.oversized], path):
            raise ValueError(f"Arquivo-alvo indisponível ou fora do escopo autorizado. Você quis dizer {similar}?")
        raise ValueError("Arquivo-alvo indisponível ou fora do escopo autorizado.")
    if any(_protected(path) or engineering_context.is_test_path(path) for path in selected):
        raise ValueError("Um arquivo-alvo não pode ser um teste existente ou arquivo protegido.")
    if not selected:
        return {}, {}
    size = sum(index.entries[path].size for path in selected)
    if len(selected) > snapshot.MAX_FILES or size > snapshot.MAX_TOTAL_BYTES:
        raise ValueError("Arquivos-alvo excedem o orçamento de leitura.")
    targets = read_inventory(index, list(selected)).files
    if set(targets) != set(selected):
        raise ValueError("Não foi possível ler todos os arquivos-alvo solicitados.")
    for path, source in targets.items():
        if flags := privacy_flags({path: source}):
            raise _secret_in(path, flags)
    candidates = engineering_context.dependency_paths(targets, list(index.entries), index.scope)
    neighbors: list[str] = []
    for path in candidates:
        if path not in index.entries or path in targets or path in neighbors:
            continue
        entry = index.entries[path]
        if len(selected) + len(neighbors) >= snapshot.MAX_FILES or size + entry.size > snapshot.MAX_TOTAL_BYTES:
            continue
        neighbors.append(path)
        size += entry.size
    sources = _without_secrets(read_inventory(index, neighbors).files)[0] if neighbors else {}
    return targets, engineering_context.public_signatures(sources)


def _include_documents(index: snapshot.Inventory, overall: snapshot.Inventory, location: Path,
                       policy: ScopePolicy, paths: tuple[str, ...]) -> tuple[snapshot.Inventory, snapshot.Inventory]:
    documents = tuple(path for path in paths if snapshot.is_document_path(path))
    if not documents:
        return index, overall
    if len(paths) > snapshot.MAX_FILES:
        raise ValueError("The selected files exceed the read budget.")
    entries = {}
    for path in documents:
        if index.scope != "." and path != index.scope and not path.startswith(index.scope + "/"):
            continue
        document = snapshot.inventory_document(location, path, permits=policy.includes)
        if document.commit != index.commit or document.commit != overall.commit:
            raise ValueError("The commit changed while selecting documentation. Please retry.")
        if path not in document.entries:
            raise ValueError("The selected documentation file is unavailable at HEAD or excluded by policy.")
        entries[path] = document.entries[path]
    return (replace(index, entries={**index.entries, **entries}),
            replace(overall, entries={**overall.entries, **entries}))


def failed_on_base_and_candidate(outcomes: dict) -> bool:
    """Only pytest failures or collection errors qualify, never timeouts or interrupted commands.

    When the request keeps the behavior, the new tests pass on the base, and a failure of the candidate alone is what to repair.
    """
    base = outcomes.get("testes_base")
    passed = patch_kind.keeps_behavior(outcomes.get("pedido")) and isinstance(base, dict) and base.get("codigo") == 0 and base.get("estourou_prazo") is False
    for key in ("testes",) if passed else ("testes_base", "testes"):
        run = outcomes.get(key)
        if (not isinstance(run, dict) or run.get("estourou_prazo") is not False
                or type(run.get("codigo")) is not int or run["codigo"] not in (1, 2)):
            return False
    return True


def _repair_plan(data_dir: Path, reference: str, index: snapshot.Inventory, overall: snapshot.Inventory,
                 policy: ScopePolicy, location: Path) -> tuple[Repair, snapshot.Inventory, snapshot.Inventory]:
    """Recover only a reviewed candidate that failed its tests on this exact base."""
    previous = patch_record(data_dir, resolve_id(data_dir, reference))
    outcomes = previous["desfechos"] or {}
    if (previous["estado"] != "REJEITADO" or not isinstance(outcomes.get("testes_solicitados"), list)
            or not failed_on_base_and_candidate(outcomes)):
        raise ValueError("Use --corrigir com um patch REJEITADO após falha do teste novo na base e no candidato.")
    if previous["commit_base"] != index.commit:
        raise ValueError("O HEAD mudou desde o teste da proposta. Prepare uma implementação nova.")
    diff = outcomes.get("diff")
    if not isinstance(diff, str) or _sha(diff) != previous["diff_sha256"]:
        raise ValueError("Falha de integridade no diff a corrigir.")
    try:
        paths = tuple(_diff_files(diff))
    except ValueError:
        raise ValueError("Falha de integridade no diff a corrigir.") from None
    index, overall = _include_documents(index, overall, location, policy, paths)
    validation = validate_patch(diff, overall, policy)
    if (not validation.accepted or list(validation.files) != previous["arquivos"]
            or any(index.scope != "." and not path.startswith(index.scope + "/") for path in validation.files)):
        raise ValueError("O escopo ou a política atual não permite todo o diff anterior, incluindo os testes.")
    targets = tuple(path for path in validation.files if path in overall.entries)
    new = tuple(path for path in validation.files if path not in overall.entries)
    modules = tuple(path for path in new if not _new_test(path))
    tests = tuple(path for path in new if _new_test(path))
    if not tests or not (targets or modules) or list(new) != outcomes.get("arquivos_novos"):
        raise ValueError("O patch a corrigir precisa de código de produção e testes novos identificáveis.")
    return (Repair(previous["id"], diff, targets, modules, tests, _test_targets(outcomes["testes_solicitados"]), outcomes.get("pedido") or patch_kind.CHANGE),
            index, overall)


def _about(index, paths: list[str], request: str) -> list[str]:
    """The files that a request is about: the ones it writes, then the ones with its names or, when it names no code, its words."""
    written = [name.replace("\\", "/") for name in _WRITTEN_FILE.findall(request)]
    cited = [path for path in paths if any(f"/{path}".endswith(f"/{name}") for name in written)
             or path in request and re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", request)]  # one with spaces or accents
    about = scope_lookup.ranked(index, paths, request)
    # A name counts even in a language whose definitions this search does not know.
    written = about.homes or question_focus.named_words(request) and not about.absent
    words = None if cited or written else word_ranking.ranked(index, index.entries, request)
    named = [path for path in about.files if path not in about.alike] if about.homes else about.files
    return [*cited, *([path for path, _ in words.files] if words else named)]


def prepare(repo: Path, scope: str, data_dir: Path, request: str, tests=(), *,
             include_config: bool = False, target_paths=(), new_files=(), preview: bool = False,
             repair_id: str | None = None, kind: str | None = None) -> Preparation:
    """Build a prompt from authorized targets at HEAD without sending it.

    `kind` comes from the request, unless the caller added its own text to it or always needs a test that fails first.
    """
    location = _repository_location(repo)
    root = repository_root(location)
    policy = policy_for(data_dir, root)
    if type(preview) is not bool:
        raise ValueError("preview deve ser um booleano.")
    if not policy.allow_send and not preview:
        raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
    if not policy.includes(scope):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    tests = _test_targets(tests)
    target_paths = _paths(target_paths, "Alvos")
    new_files = _paths(new_files, "Arquivos novos")
    index = inventory(location, scope, permits=policy.includes, include_config=include_config)
    overall = inventory(root, ".", permits=policy.includes, include_config=include_config)
    if overall.commit != index.commit:
        raise ValueError("O commit mudou durante a seleção. Repita o pedido.")
    repair, withheld = None, ()
    if repair_id is not None:
        if tests or target_paths or new_files:
            raise ValueError("--corrigir reutiliza os alvos e os testes. Não pode ser combinado com --alvo, --novo ou --testes.")
        repair, index, overall = _repair_plan(data_dir, repair_id, index, overall, policy, location)
        target_paths, new_files, tests = repair.targets, repair.modules, repair.extra_tests
    else:
        index, overall = _include_documents(index, overall, location, policy, target_paths)
    focused = bool(target_paths or new_files)
    if focused:
        new_files = _new_modules(root, location, index, policy, new_files)
        if any(_same_test_path(test, path) for test in tests for path in new_files):
            raise ValueError("Módulo novo de produção não pode ser alvo do pytest.")
        targets, neighbors = _focused_sources(index, target_paths)
        mapping: tuple[str, ...] = ()
        suggestions = engineering_context.suggested_tests((*target_paths, *new_files), list(index.entries))
    else:
        paths, about = sorted(index.entries), []
        if scope_lookup.exceeds_capture(index, paths):
            # One capture cannot hold the scope: the files the request is about take their place first.
            asked = plain_names.quoted_request(request, index)
            about = _about(index, paths, asked)
            _refuse_large(index, asked, about)
            # Any other file would cost tokens, and the answer cannot change a file that is not a target.
            paths = list(dict.fromkeys(about)) or paths
        targets, flagged = _without_secrets(read_inventory(index, paths).files)
        if about and about[0] in flagged:
            raise _secret_in(about[0], flagged[about[0]])  # the request is about this file: the others would not help
        withheld = tuple(sorted(flagged))
        if not targets:
            raise _secret_in(*next(iter(flagged.items()))) if flagged else ValueError("Nenhum arquivo legível no escopo autorizado.")
        neighbors, suggestions = {}, ()
        # Keep the root-wide collision inventory local; only the selected directory may reach the provider.
        mapping = tuple(sorted(path for path in overall.entries if (root / path).is_relative_to(location)))
    kind = repair.kind if repair else patch_kind.CHANGE if new_files else patch_kind.of(request, tuple(targets)) if kind is None else kind
    named = [path for path in targets if any(f"/{path}".endswith(f"/{name}") for name in _WRITTEN_FILE.findall(request.replace("\\", "/")))]
    prompt = build_request(request, targets, neighbors, "\n".join(mapping), True, new_files=new_files,
                           repair_diff=repair.diff if repair else "", kind=kind)
    return Preparation(root, index.commit, request, prompt, tuple(sorted(targets)), frozenset(overall.entries),
                       policy, tests, location, mapping, new_files, tuple(sorted(neighbors)), suggestions, preview,
                       repair=repair, withheld=withheld, kind=kind, has_python=any(path.casefold().endswith(".py") for path in overall.entries),
                       out_of_reach=patch_kind.out_of_reach(overall, named or tuple(targets)))


def send(prompt: str, provider: str, model: str, blue: bool, *, effort: str | None = None,
         deadline: float | None = None) -> Reply:
    """Use the conversation transport with tools disabled in Claude Code or the patch schema in Codex."""
    validate_settings(provider, model, blue, None)
    if effort is not None:
        from .codex_models import validate_effort
        validate_effort(provider, model, effort)
    if deadline is not None and time.monotonic() >= deadline:
        raise ValueError("O prazo de geração terminou. Nada foi enviado.")
    reply = providers.get(provider).complete(prompt, model, authorized=True, blue=blue, effort=effort, deadline=deadline,
                                             schema=PATCH_SCHEMA)
    if reply.execution["identity_status"] == "mismatch":
        require_identity(model, reply.execution)
    return reply


def _new_test(path: str) -> bool:
    name = path.rpartition("/")[2]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _scope_reasons(validation: Validation, preparation: Preparation) -> list[str]:
    reasons = []
    for path in validation.files:
        if not (preparation.root / path).is_relative_to(preparation.location):
            reasons.append(f"arquivo fora do diretório autorizado: {path}")
        if path in preparation.inventory:
            if path not in preparation.targets:
                reasons.append(f"arquivo fora dos alvos do pedido: {path}")
            if engineering_context.is_test_path(path):
                reasons.append(f"teste existente não pode ser alterado: {path}")
        elif path not in preparation.new_files and not _new_test(path):
            reasons.append(f"arquivo novo que não é teste: {path}")
    for path in preparation.new_files:
        if path not in validation.files:
            reasons.append(f"módulo novo solicitado ausente do patch: {path}")
    if preparation.new_files and not any(path not in preparation.inventory and _new_test(path)
                                         for path in validation.files):
        reasons.append("módulo novo de produção exige um arquivo de teste Python novo (RED/GREEN)")
    if preparation.new_project:
        if not set(preparation.targets).issubset(validation.files):
            reasons.append("a proposta deve implementar o módulo inicial do projeto")
        if not any(path.startswith("tests/") and path not in preparation.inventory and _new_test(path)
                   for path in validation.files):
            reasons.append("o projeto exige um teste novo em tests/ para o comportamento solicitado")
    return reasons


def _outcome(d: Outcome, command=None) -> dict:
    # Keep the field names of previously stored patch receipts.
    record = {"codigo": d.code, "saida": d.output[-RECORD_OUTPUT_LIMIT:],
              "tempo": d.elapsed, "estourou_prazo": d.timed_out}
    return record if command is None else {"comando": list(command), **record}


def _blocks_of(diff: str, paths) -> str:
    """Select the requested diff blocks using the same path convention as _diff_files."""
    target, parts, include = set(paths), [], False
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            include = _git_path(line.rstrip("\r\n")) in target
        if include:
            parts.append(line)
    return "".join(parts)


def _red_on_base(root: Path, commit: str, diff: str, new_tests: list[str], *, may_pass: bool = False) -> tuple[list[str], dict]:
    """New tests alone must fail on the baseline (exit 1) or fail collection (exit 2), unless the request keeps the behavior."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *new_tests]
    with with_worktree(root, commit) as worktree:
        applied = apply_patch(worktree, _blocks_of(diff, new_tests))
        if applied.code != 0 or applied.timed_out:
            return ["git apply dos testes novos falhou no worktree da base"], {"aplicacao_base": _outcome(applied)}
        base = execute(command, worktree, TEST_TIMEOUT_S)
    extras = {"testes_base": _outcome(base, command)}
    if base.timed_out:
        return [f"testes novos na base excederam o prazo de {TEST_TIMEOUT_S:.0f} s"], extras
    if base.code == 0:
        return ([] if may_pass else ["teste novo não falha na base (sem RED)"]), extras
    if base.code == UNFINISHED_CODE:
        return ["o processo dos testes novos na base terminou antes de o pytest concluir (sem RED)"], extras
    if base.code not in (1, 2):
        return [f"testes novos na base terminaram com código {base.code}, não com RED (1 ou 2)"], extras
    return [], extras


def _verification_targets(tests, new: list[str]) -> tuple[list[str], list[str]]:
    new_tests = [path for path in new if _new_test(path)]
    new_production = set(new) - set(new_tests)
    targets = [test for test in tests if not any(_same_test_path(test, path) for path in new_production)]
    targets.extend(path for path in new_tests if path not in targets)
    return targets, new_tests


def _only_documents(kind: str, files) -> bool:
    return kind == patch_kind.DOCUMENTS and all(map(snapshot.is_document_path, files))


def _verify_in_worktree(root: Path, commit: str, tests, diff: str,
                            new: list[str], kind: str = patch_kind.CHANGE) -> tuple[list[str], dict]:
    targets, new_tests = _verification_targets(tests, new)
    if not targets:
        if not _only_documents(kind, _diff_files(diff)):
            return ["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"], {}
        with with_worktree(root, commit) as worktree:
            applied = apply_patch(worktree, diff)
        return ["git apply --check falhou no worktree descartável"] if applied.code != 0 or applied.timed_out else [], {"aplicacao": _outcome(applied)}
    extras_base: dict = {}
    # Without a change in the code, the base commit and the candidate are the same.
    only_tests = kind == patch_kind.TESTS and set(_diff_files(diff)) <= set(new_tests)
    if new_tests and not only_tests:
        options = {"may_pass": True} if kind == patch_kind.SAME else {}
        reasons, extras_base = _red_on_base(root, commit, diff, new_tests, **options)
        if reasons:
            return reasons, extras_base
    reasons, extras = _green_on_candidate(root, commit, diff, targets, tuple(new_tests))
    return reasons, {**extras_base, **extras}


def _green_on_candidate(root: Path, commit: str, diff: str, targets: list[str],
                        new_tests: tuple[str, ...] = ()) -> tuple[list[str], dict]:
    """Every new test has to pass. A skipped test keeps the RED result unanswered."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets]
    with with_worktree(root, commit) as worktree:
        applied = apply_patch(worktree, diff)
        if applied.code != 0 or applied.timed_out:
            return ["git apply --check falhou no worktree descartável"], {"aplicacao": _outcome(applied)}
        if reasons := applied_reasons(worktree, diff):
            return reasons, {"aplicacao": _outcome(applied)}
        tests = execute(command, worktree, TEST_TIMEOUT_S, must_pass=new_tests)
    extras = {"testes": _outcome(tests, command)}
    if tests.timed_out:
        return [f"testes excederam o prazo de {TEST_TIMEOUT_S:.0f} s"], extras
    if tests.code == UNFINISHED_CODE:
        return ["o processo de teste terminou antes de o pytest concluir"], extras
    if tests.code == UNPROVEN_CODE:
        return ["teste novo pulado ou sem aprovação no candidato (sem GREEN)"], extras
    if tests.code != 0:
        return [f"testes reprovados (código {tests.code})"], extras
    return [], extras


_RANGE = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def with_crlf(diff: str, is_crlf) -> str:
    """The diff with CRLF in the lines of the files that the commit keeps with CRLF, as `is_crlf(path)` tells.

    A model reads and writes plain lines, and Git refuses a patch whose lines end in another way. It is common on Windows.
    """
    lines, crlf, old, new = diff.split("\n"), False, 0, 0
    for position, line in enumerate(lines):
        if not (old or new):
            if line.startswith("diff --git "):
                try:
                    crlf = is_crlf(_git_path(line))
                except ValueError:
                    return diff  # the validation refuses it with the reason, and the answer stays in the history
            elif match := _RANGE.match(line):
                old, new = (int(count) if count else 1 for count in match.groups())
            continue
        if line.startswith("\\"):
            continue
        old, new = max(0, old - (line[:1] != "+")), max(0, new - (line[:1] != "-"))
        # The last line of a file without a line break has none of the two characters.
        unfinished = position + 1 < len(lines) and lines[position + 1].startswith("\\")
        if crlf and not unfinished and not line.endswith("\r"):
            lines[position] = line + "\r"
    return "\n".join(lines)


def _commits_crlf(preparation: Preparation, path: str) -> bool:
    if path not in preparation.inventory:
        return False
    try:
        contents = snapshot._run(preparation.root, ["cat-file", "blob", f"{preparation.commit}:{path}"], snapshot._environment(),
                                 time.monotonic() + snapshot.TIMEOUT_SECONDS)
    except ValueError:
        return False
    return b"\r\n" in contents and contents.count(b"\n") == contents.count(b"\r\n")


def _evaluate(preparation: Preparation, text: str) -> tuple[list[str], str, PatchResponse | None, dict]:
    try:
        response = extract_response(text)
    except ValueError as exc:
        return [str(exc)], "", None, {}
    response = replace(response, patch=with_crlf(response.patch, lambda path: _commits_crlf(preparation, path)))
    if repair := preparation.repair:
        # The model replaces production code only. Reattach the exact test blocks reviewed on the first attempt.
        proposed = validate_patch(response.patch, preparation.inventory, preparation.policy, Limits())
        if not proposed.accepted:
            return list(proposed.reasons), response.patch, response, {}
        if response.testes_novos or set(proposed.files) != set(repair.targets + repair.modules):
            return (["a correção deve alterar somente os mesmos arquivos de produção e preservar os testes"],
                    response.patch, response, {})
        diff = response.patch.removesuffix("\n") + "\n" + _blocks_of(repair.diff, repair.new_tests)
        response = replace(response, patch=diff, arquivos_tocados=proposed.files + repair.new_tests,
                           testes_novos=repair.new_tests)
    validation = validate_patch(response.patch, preparation.inventory, preparation.policy, Limits())
    reasons = [*validation.reasons, *_scope_reasons(validation, preparation)]
    if reasons:
        return reasons, response.patch, response, {}
    new = [c for c in validation.files if c not in preparation.inventory]
    targets, _ = _verification_targets(preparation.tests, new)
    if not targets and not _only_documents(preparation.kind, validation.files):
        return (["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"],
                response.patch, response, {})
    return [], response.patch, response, {
        "testes_solicitados": list(preparation.tests),
        "arquivos_novos": new,
        **({"pedido": preparation.kind} if preparation.kind else {}),
    }


def implement(preparation: Preparation, *, provider: str, model: str, blue: bool, data_dir: Path,
              effort: str | None = None) -> Result:
    """Send the request and validate the diff without applying or executing provider output."""
    if preparation.preview:
        raise ValueError("Uma prévia é apenas local. Prepare o pedido novamente para enviar.")
    with audit_lock(data_dir):
        current_policy = policy_for(data_dir, preparation.root)
        if current_policy != preparation.policy:
            raise ValueError("A política mudou desde a preparação. Repita o pedido e a confirmação. Nada foi enviado.")
        if not current_policy.allow_send:
            raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
        if snapshot.repository_revision(preparation.location) != (preparation.root, preparation.commit):
            raise ValueError("HEAD changed since the preview. Review a fresh request. Nothing was sent.")
        return _implement_locked(preparation, provider, model, blue, data_dir, effort)


def _implement_locked(preparation: Preparation, provider: str, model: str, blue: bool, data_dir: Path,
                      effort: str | None) -> Result:
    with patch_attempt(data_dir, commit_base=preparation.commit, request_sha256=_sha(preparation.request),
                       files=[*preparation.targets, *preparation.new_files]) as patch_id:
        options: _SendOptions = {"effort": effort} if effort is not None else {}
        reply = send(preparation.prompt, provider, model, blue, **options)
        reasons, diff, response, extras = _evaluate(preparation, reply.text)
        state = "REJEITADO" if reasons else "VALIDADO"
        outcomes = {"diff": diff, "motivos": reasons, "uso": reply.usage, **extras}
        if preparation.repair:
            outcomes["corrige"] = preparation.repair.patch_id
        if preparation.findings:
            outcomes["achados"] = [*preparation.findings]
        if response is not None:
            outcomes["resposta"] = {"justificativa": response.justificativa, "testes_novos": list(response.testes_novos),
                                     "riscos": list(response.riscos)}
        fields = {"diff_sha256": _sha(diff)} if diff else {}
        if state == "VALIDADO":
            fields["files"] = _diff_files(diff)
        patiently(lambda: transition_patch(data_dir, patch_id, state, provider_receipt=reply.execution, outcomes=outcomes,
                                           reason="; ".join(reasons)[:2000] or None, **fields))
    return Result(patch_id, state, tuple(reasons), diff, response, extras.get("testes"))


def verify_after_review(data_dir: Path, repo: Path, patch_id: str, *, test_only: bool = False) -> tuple[list[str], dict]:
    """Run the candidate only after the user confirms review of this exact diff."""
    with audit_lock(data_dir):
        record, diff = validated_diff(data_dir, patch_id)
        root = repository_root(repo)
        if _head(root) != record["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        outcomes = record["desfechos"] or {}
        # Older records already contain results from tests run during /implementar.
        if "testes_solicitados" not in outcomes:
            return [], {}
        tests = outcomes.get("testes_solicitados")
        new = outcomes.get("arquivos_novos")
        if (not isinstance(tests, list) or not all(isinstance(c, str) for c in tests)
                or not isinstance(new, list) or not all(isinstance(c, str) for c in new)):
            raise ValueError("Falha de integridade: metadados de testes inválidos.")
        kind = outcomes.get("pedido")
        reasons, extras = _verify_in_worktree(root, record["commit_base"], tests, diff, new, *([kind] if kind else []))
        if reasons:
            updated = {**outcomes, **extras, "motivos": reasons}
            transition_patch(data_dir, patch_id, "REJEITADO", expected_state="VALIDADO",
                               outcomes=updated, reason="; ".join(reasons)[:2000])
        elif test_only and "testes" in extras:
            record_verification(data_dir, patch_id, record["selo"]["root"],
                                base=extras.get("testes_base", {}).get("codigo"), candidate=extras["testes"]["codigo"])
        return reasons, extras


def _diff_files(diff: str) -> list[str]:
    return [_git_path(line) for line in diff.splitlines() if line.startswith("diff --git ")]


def resolve_id(data_dir: Path, text: str) -> str:
    if _ID.match(text):
        return text
    if not _SHORT.match(text):
        raise ValueError("Informe o ID do patch (patch_…) ou o ID curto de 8 caracteres. Consulte /patches.")
    findings = [r["id"] for r in patches(data_dir, 1000) if short_id(r["id"]) == text]
    if not findings:
        raise ValueError("ID curto desconhecido. Consulte /patches.")
    if len(findings) > 1:
        raise ValueError(f"ID curto ambíguo ({len(findings)} patches). Use o ID completo.")
    return findings[0]


def _head(root: Path) -> str:
    result = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"])
    if result.code != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return result.output.strip()


def _closed(patch_id: str, state: str) -> str:
    """Why a patch that is not waiting for a decision cannot be tested, applied or discarded."""
    if state == "APLICADO":
        return "Este patch já foi aplicado ao projeto. Confira com git diff."
    if state == "DESCARTADO":
        return "Este patch já foi descartado. Peça outro com /implementar."
    return f"Este patch foi rejeitado e não pode ser aplicado. Veja o motivo com /patches {short_id(patch_id)}." if state == "REJEITADO" else (
        "Este patch não recebeu uma resposta do modelo. Peça outro com /implementar.")


def validated_diff(data_dir: Path, patch_id: str) -> tuple[dict, str]:
    """Recheck the record seal and diff SHA-256 for a validated patch."""
    record = patch_record(data_dir, patch_id)
    verify_patch(record)
    if record["estado"] != "VALIDADO":
        raise ValueError(_closed(patch_id, record["estado"]))
    diff = (record["desfechos"] or {}).get("diff")
    if not isinstance(diff, str) or not diff or _sha(diff) != record["diff_sha256"]:
        raise ValueError("Falha de integridade: o diff registrado diverge do sha256 validado.")
    return record, diff


def _existing_in_head(root: Path, files: list[str]) -> list[str]:
    if not files:
        return []
    result = _git(root, ["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *files])
    if result.code != 0 or result.timed_out:
        raise ValueError("Não foi possível listar os arquivos tocados em HEAD. Nada foi aplicado.")
    return [c for c in result.output.split("\0") if c]


class _Part(NamedTuple):
    options: list[str]  # of Git
    existing: list[str]
    diff: str


def _parts(root: Path, files: list[str], existing: list[str], diff: str) -> list[_Part]:
    """The diff in at most two parts: the files that need explicit autocrlf, because system Git settings are ignored, and the others.

    With CRLF in the folder and LF in the index, Git has to convert. A file that an editor wrote with LF keeps it.
    """
    converted = []
    if existing:
        result = _git(root, ["ls-files", "--eol", "-z", "--", *existing])
        if result.code != 0 or result.timed_out:
            raise ValueError("Não foi possível ler os fins de linha dos arquivos tocados. Nada foi aplicado.")
        for entry in filter(None, result.output.split("\0")):
            attributes, _, path = entry.partition("\t")
            if attributes.split()[:2] == ["i/lf", "w/crlf"]:
                converted.append(path)
    if not converted:
        return [_Part([], existing, diff)]
    options, others = ["-c", "core.autocrlf=true"], [path for path in existing if path not in converted]
    if not others:
        return [_Part(options, existing, diff)]
    new = [path for path in files if path not in existing]
    # The repository itself can ask for autocrlf, which would convert the others too.
    return [_Part(options, converted, _blocks_of(diff, [*converted, *new])), _Part(["-c", "core.autocrlf=false"], others, _blocks_of(diff, others))]


# Without the option, apply.whitespace in the repository could change or refuse content that was already reviewed.
_APPLY = ("apply", "--whitespace=nowarn")


def _check_tree(root: Path, extra: list[str], existing: list[str]) -> list[str]:
    """Return the files with local changes. Refuse the ones whose changes Git does not report."""
    if existing:
        # Git reports no change in a file with these flags, so its local edits would mix with the patch.
        flags = _git(root, ["ls-files", "-v", "-z", "--", *existing])
        if flags.code != 0 or flags.timed_out:
            raise ValueError("Não foi possível conferir alterações locais nos arquivos tocados. Nada foi aplicado.")
        if any(entry[0] == "S" or entry[0].islower() for entry in flags.output.split("\0") if entry):
            raise ValueError("Arquivos tocados pelo patch estão marcados no Git como assume-unchanged ou skip-worktree, "
                             "que ocultam alterações locais. Remova a marca com git update-index antes. "
                             "Nada foi aplicado.")
        clean = _git(root, [*extra, "diff", "--quiet", "HEAD", "--", *existing])
        if clean.code == 1:
            names = set(_git(root, [*extra, "diff", "--name-only", "-z", "HEAD", "--", *existing]).output.split("\0")) - {""}
            # With a warning of Git in the output, all of them count as changed.
            return [path for path in existing if path in names] if names and names <= set(existing) else existing
        if clean.code != 0 or clean.timed_out:
            raise ValueError("Não foi possível conferir alterações locais nos arquivos tocados. Nada foi aplicado.")
    return []


def _written_by_patch(root: Path, commit: str, diff: str, paths: list[str]) -> bool:
    """Whether these files are exactly what the patch writes: an earlier application ended before its record."""
    def contents(path: Path) -> bytes:
        return path.read_bytes().replace(b"\r\n", b"\n")

    for path in paths:  # the usual case is an edit of the person, and it does not need a copy of the project
        added = {line[1:].rstrip("\r").encode("utf-8") for line in _blocks_of(diff, [path]).split("\n") if line.startswith("+") and not line.startswith("+++ ")}
        try:
            if not added <= set(contents(root / path).split(b"\n")):
                return False
        except OSError:
            return False
    with with_worktree(root, commit) as worktree:
        applied = apply_patch(worktree, _blocks_of(diff, paths))
        return applied.code == 0 and not applied.timed_out and all(contents(root / path) == contents(worktree / path) for path in paths)


def _named(paths: list[str]) -> str:
    return ", ".join([*paths[:5], *(["…"] if len(paths) > 5 else [])])


def files_to_write(root: Path, record: dict, diff: str) -> tuple[list[str], list[str]]:
    """The files of the patch that exist and the new ones, without those that an interrupted application already wrote.

    Refuse a project whose files have other local changes.
    """
    files = list(record["arquivos"])
    existing = _existing_in_head(root, files)
    changed = [path for part in _parts(root, files, existing, diff) for path in _check_tree(root, part.options, part.existing)]
    present = [path for path in files if path not in existing and (root / path).exists()]
    if (written := [*changed, *present]) and not _written_by_patch(root, record["commit_base"], diff, written):
        if changed:
            raise ValueError(f"O patch muda arquivos com alterações locais suas: {_named(changed)}. Faça commit ou stash antes. Nada foi aplicado.")
        raise ValueError(f"O patch cria arquivos que já existem no projeto: {_named(present)}. Mova ou remova antes. Nada foi aplicado.")
    return [path for path in existing if path not in written], [path for path in files if path not in existing and path not in written]


def apply(data_dir: Path, repo: Path, patch_id: str, *, verification: dict | None = None) -> dict:
    """Apply to the working tree and record APLICADO. Leave the index and commit history unchanged."""
    with audit_lock(data_dir):
        record, diff = validated_diff(data_dir, patch_id)
        root = repository_root(repo)
        if _head(root) != record["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        existing, new = files_to_write(root, record, diff)
        files = [*existing, *new]
        parts = _parts(root, files, existing, _blocks_of(diff, files)) if files else []
        fields = {"outcomes": {**(record["desfechos"] or {}), **verification}} if verification else {}
        kept = Kept(root, existing, new)
        try:
            for check in (["--check"], []):
                for part in parts:
                    done = _git(root, [*part.options, *_APPLY, *check, "-"], part.diff.encode("utf-8"))
                    if done.code != 0 or done.timed_out:
                        raise ValueError("git apply recusou o patch na árvore de trabalho: " + done.output[-500:].strip())
            applied = transition_patch(data_dir, patch_id, "APLICADO", expected_state="VALIDADO", **fields)
            if applied is None:
                raise ValueError("O estado do patch mudou durante a aplicação; a aplicação foi desfeita.")
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                with suppress(Exception, KeyboardInterrupt):
                    if (complete := patch_record(data_dir, patch_id))["estado"] == "APLICADO":
                        return complete  # Ctrl+C came when everything was already done
            if failed := kept.put_back():
                raise ValueError(f"A aplicação parou no meio e estes arquivos não voltaram ao que eram: {', '.join(failed)}. Revise com git diff.") from exc
            raise
        return applied


def discard(data_dir: Path, patch_id: str) -> dict:
    with audit_lock(data_dir):
        record = transition_patch(data_dir, patch_id, "DESCARTADO", expected_state="VALIDADO")
        if record is None:
            state = patch_record(data_dir, patch_id)["estado"]
            raise ValueError(_closed(patch_id, state))
    return record
